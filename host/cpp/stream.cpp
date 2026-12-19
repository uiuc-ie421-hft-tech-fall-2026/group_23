// Python sets up sockets and recording metadata. Keep packet loops outside the GIL.
#include "packet.hpp"
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include <poll.h>
#include <sys/socket.h>

#include <chrono>
#include <cmath>
#include <deque>
#include <fstream>
#include <map>
#include <string_view>
#include <system_error>
#include <thread>
#include <tuple>
#include <vector>

namespace py = pybind11;
namespace pluto {
using Clock = std::chrono::steady_clock;
using Seconds = std::chrono::duration<double>;
using Key = std::pair<Byte, uint16_t>;
using Paths = std::map<Key, std::string>;
using Fault = std::tuple<std::string, Byte, uint16_t, uint32_t>;
using Trace = std::vector<std::tuple<Byte, uint16_t, uint64_t, int64_t>>;

void check_interrupt() {
    py::gil_scoped_acquire lock;
    if (PyErr_CheckSignals() < 0) throw py::error_already_set();
}

void stamp(Trace &trace, const Header &h, Clock::time_point now, unsigned stride) {
    if (stride && h.sequence % stride == 0) {
        auto ns = std::chrono::duration_cast<std::chrono::nanoseconds>(now.time_since_epoch());
        trace.emplace_back(h.rx, h.channel, h.first, ns.count());
    }
}

void pace(Clock::time_point start, double seconds) {
    auto target = start + std::chrono::duration_cast<Clock::duration>(Seconds(seconds));
    // Sleep for long waits. A short spin avoids rounding sub-millisecond deadlines up.
    while (target - Clock::now() > std::chrono::milliseconds(250)) {
        std::this_thread::sleep_for(std::chrono::milliseconds(200));
        check_interrupt();
    }
    if (target - Clock::now() > std::chrono::microseconds(200))
        std::this_thread::sleep_until(target - std::chrono::microseconds(100));
    while (Clock::now() < target) {}
}

py::dict send_streams(int fd, uint32_t run, const Paths &paths, const std::string &format,
                      uint64_t samples, size_t block, double mbps, const Fault &fault,
                      unsigned trace_stride) {
    const int bytes = width(format);
    if (paths.empty() || !samples || !block || block > max_samples || !std::isfinite(mbps) ||
        mbps < 0 || (mbps > 0 && samples * 8.0 * bytes * paths.size() / (mbps * 1e6) > 1e9))
        throw std::invalid_argument("invalid send parameters");
    std::map<Key, std::ifstream> files;
    for (const auto &[key, path] : paths) {
        if (!path.empty()) {
            auto &file = files[key];
            file.exceptions(std::ios::badbit | std::ios::failbit);
            file.open(path, std::ios::binary);
        }
    }

    Trace trace;
    uint64_t packets = 0, payload = 0;
    double elapsed;
    {
        py::gil_scoped_release unlock;
        std::array<Byte, max_samples * 4> input{};
        for (size_t i = 0; i < input.size() / 2; ++i)
            put(input.data() + 2 * i, uint16_t(int((i * 73) % 4096) - 2048));

        Datagram packet{}, held{};
        size_t held_size = 0;
        auto start = Clock::now();
        auto transmit = [&](const Datagram &data, size_t size) {
            if (mbps > 0) pace(start, payload * 8.0 / (mbps * 1e6));
            stamp(trace, Header::read(data.data()), Clock::now(), trace_stride);
            ssize_t n;
            do {
                n = ::send(fd, data.data(), size, 0);
            } while (n < 0 && errno == EINTR);
            if (n < 0) throw std::system_error(errno, std::generic_category(), "send");
            ++packets;
            payload += size - header_size;
        };

        uint32_t seq = 0;
        for (uint64_t first = 0; first < samples; ++seq) {
            if (seq % 4096 == 0) check_interrupt();
            const size_t count = std::min<uint64_t>(block, samples - first);
            const size_t size = header_size + bytes * count;
            for (const auto &[key, path] : paths) {
                const auto [rx, channel] = key;
                if (!path.empty())
                    files.at(key).read(reinterpret_cast<char *>(input.data()), count * 4);
                Header{rx, channel, run, seq, first}.write(packet.data());
                encode(input.data(), packet.data() + header_size, count, bytes);
                const auto &[action, target_rx, target_channel, target_seq] = fault;
                const bool match = rx == target_rx && channel == target_channel;
                if (match && seq == target_seq) {
                    if (action == "drop") continue;
                    if (action == "duplicate") transmit(packet, size);
                    if (action == "reorder") {
                        held = packet;
                        held_size = size;
                        continue;
                    }
                }
                transmit(packet, size);
                if (held_size && match) {
                    transmit(held, held_size);
                    held_size = 0;
                }
            }
            first += count;
        }
        if (held_size) throw std::invalid_argument("reorder needs a following packet");
        elapsed = Seconds(Clock::now() - start).count();
    }
    py::dict result;
    result["packets"] = packets;
    result["payload_bytes"] = payload;
    result["seconds"] = elapsed;
    result["trace"] = trace;
    return result;
}

struct Buffered {
    Header header;
    size_t count;
    std::array<Byte, max_samples * 4> data;
};

struct Receiver {
    static constexpr size_t window = 32;
    std::ofstream file;
    std::map<uint64_t, Buffered> pending;
    std::deque<uint64_t> recent;
    std::vector<std::pair<uint64_t, uint64_t>> segments;
    uint64_t samples = 0, packets = 0, next = 0, highest = 0;
    uint64_t missing = 0, duplicates = 0, reordered = 0, late = 0, invalid = 0;
    uint32_t next_seq = 0;

    void commit(const Header &h, const Byte *data, size_t count, int bytes) {
        // Unsigned subtraction handles the transition from 0xffffffff to zero.
        const uint32_t gap = h.sequence - next_seq;
        if (h.first < next || gap > h.first - next) {
            ++invalid;
            return;
        }
        if (file.is_open()) {
            if (segments.empty() || h.first != next)
                segments.emplace_back(samples, h.first);
            std::array<Byte, max_samples * 4> raw;
            decode(data, raw.data(), count, bytes);
            file.write(reinterpret_cast<const char *>(raw.data()), count * 4);
        }
        if (recent.size() == window) recent.pop_front();
        recent.push_back(h.first);
        missing += gap;
        next_seq = h.sequence + 1;
        next = h.first + count;
        samples += count;
        ++packets;
    }

    void flush(int bytes, bool finish) {
        while (!pending.empty()) {
            auto it = pending.begin();
            if (!finish && it->first > next && pending.size() <= window) break;
            auto &p = it->second;
            commit(p.header, p.data.data(), p.count, bytes);
            pending.erase(it);
        }
    }

    void accept(Header h, const Byte *data, size_t count, int bytes) {
        if (h.first < next) {
            if (std::find(recent.begin(), recent.end(), h.first) != recent.end()) ++duplicates;
            else ++late;
            return;
        }
        if (h.first == next) {
            if (h.first < highest) ++reordered;
            commit(h, data, count, bytes);
        } else {
            // Only allocate a packet copy on gaps or reordering.
            auto [it, inserted] = pending.try_emplace(h.first);
            if (!inserted) {
                ++duplicates;
                return;
            }
            if (h.first < highest) ++reordered;
            auto &p = it->second;
            p.header = h;
            p.count = count;
            std::copy_n(data, count * bytes, p.data.begin());
        }
        highest = std::max(highest, h.first);
        flush(bytes, false);
    }

    py::dict report(uint64_t expected) const {
        py::dict r;
        r["packets"] = packets;
        r["samples"] = samples;
        r["missing_packets"] = missing;
        r["missing_samples"] = (expected ? expected : next) - samples;
        r["duplicates"] = duplicates;
        r["reordered"] = reordered;
        r["late"] = late;
        r["invalid"] = invalid;
        r["segments"] = segments;
        return r;
    }
};

py::dict receive(int fd, uint32_t run, const Paths &paths, const std::string &format,
                 int initial_ms, int idle_ms, uint64_t expected, unsigned trace_stride,
                 bool drain) {
    const int bytes = width(format);
    if (paths.empty() || initial_ms < 1 || idle_ms < 1)
        throw std::invalid_argument("streams and finite positive timeouts required");
    std::map<Key, Receiver> streams;
    for (const auto &[key, path] : paths) {
        auto &stream = streams[key];
        if (!path.empty()) {
            stream.file.exceptions(std::ios::badbit | std::ios::failbit);
            stream.file.open(path, std::ios::binary);
        }
    }

    uint64_t malformed = 0, foreign = 0, datagrams = 0;
    Clock::time_point first, last;
    Trace trace;
    {
        py::gil_scoped_release unlock;
        // One extra byte detects an oversized datagram even if recv truncates it.
        std::array<Byte, max_bytes + 1> data;
        pollfd socket{fd, POLLIN, 0};
        auto deadline = Clock::now() + std::chrono::milliseconds(initial_ms);
        bool waiting = true;
        unsigned iterations = 0;
        while (true) {
            auto left = deadline - Clock::now();
            if (left <= Clock::duration::zero()) break;
            if (++iterations % 4096 == 0) check_interrupt();
            if (waiting) {
                const auto timeout = std::chrono::ceil<std::chrono::milliseconds>(left).count();
                int ready = ::poll(&socket, 1, std::min(250, int(timeout)));
                if (ready < 0 && errno != EINTR)
                    throw std::system_error(errno, std::generic_category(), "poll");
                if (ready <= 0) {
                    check_interrupt();
                    continue;
                }
            }
            ssize_t n = ::recv(fd, data.data(), data.size(), MSG_DONTWAIT);
            if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
                waiting = true;
                continue;
            }
            if (n < 0 && errno == EINTR) continue;
            if (n < 0) throw std::system_error(errno, std::generic_category(), "recv");
            waiting = !drain;
            auto now = Clock::now();
            if (size_t(n) <= header_size || data[0] != 1 ||
                (n - header_size) % bytes || (n - header_size) / bytes > max_samples) {
                ++malformed;
                continue;
            }
            const size_t count = (n - header_size) / bytes;
            const auto h = Header::read(data.data());
            auto it = streams.find({h.rx, h.channel});
            if (h.run != run || it == streams.end()) {
                ++foreign;
                continue;
            }
            if (h.first > UINT64_MAX - count || (expected && h.first + count > expected)) {
                ++malformed;
                continue;
            }
            if (!datagrams++) first = now;
            last = now;
            deadline = now + std::chrono::milliseconds(idle_ms);
            stamp(trace, h, now, trace_stride);
            it->second.accept(h, data.data() + header_size, count, bytes);
        }
        for (auto &[key, stream] : streams) {
            stream.flush(bytes, true);
            if (stream.file.is_open()) stream.file.close();
        }
    }
    py::dict results, counters;
    for (const auto &[key, stream] : streams)
        counters[py::cast(key)] = stream.report(expected);
    results["streams"] = counters;
    results["malformed"] = malformed;
    results["foreign"] = foreign;
    results["datagrams"] = datagrams;
    results["seconds"] = Seconds(last - first).count();
    results["trace"] = trace;
    return results;
}

// Expose the same codec to tests and offline benchmarks without opening a socket.
py::bytes transcode(py::bytes input, const std::string &format, bool unpack) {
    const auto view = std::string_view(input);
    const int bytes = width(format);
    const size_t stride = unpack ? bytes : 4;
    if (view.size() % stride) throw std::invalid_argument("partial IQ pair");
    const size_t count = view.size() / stride;
    std::string result(count * (unpack ? 4 : bytes), '\0');
    auto fn = unpack ? decode : encode;
    fn(reinterpret_cast<const Byte *>(view.data()), reinterpret_cast<Byte *>(result.data()),
       count, bytes);
    return py::bytes(result);
}
}  // namespace pluto

PYBIND11_MODULE(_stream, module) {
    module.def("send", &pluto::send_streams);
    module.def("receive", &pluto::receive);
    module.def("transcode", &pluto::transcode);
}
