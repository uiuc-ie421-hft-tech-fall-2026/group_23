// Python sets up sockets and recording metadata. Keep packet loops outside the GIL.
#include "packet.hpp"
#include "writer.hpp"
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

void check_interrupt() {
    py::gil_scoped_acquire lock;
    if (PyErr_CheckSignals() < 0) throw py::error_already_set();
}

// Timestamps also become Python tuples after the run. Bound each side independently.
constexpr size_t trace_limit = 1u << 20;

size_t trace_slots(uint64_t samples, size_t block, size_t streams, unsigned stride) {
    if (!stride || !samples || !block || !streams) return 0;
    // Sequence zero is timed on each stream and again after each uint32_t wrap.
    // Round up without adding to a potentially full-width sample count.
    const uint64_t packets = 1 + (samples - 1) / block;
    constexpr uint64_t cycle = uint64_t{1} << 32;
    const uint64_t tail = packets % cycle;
    const uint64_t per_stream = (packets / cycle) * (1 + (cycle - 1) / stride)
                              + (tail ? 1 + (tail - 1) / stride : 0);
    if (per_stream > trace_limit / streams)
        throw std::invalid_argument("trace exceeds 1048576 timestamps per side, "
                                    "increase --trace-stride or shorten the trial");
    return size_t(per_stream) * streams;
}

struct Trace {
    std::vector<std::tuple<Byte, uint16_t, uint64_t, int64_t>> stamps;
    const size_t reserved;
    const unsigned stride;
    uint64_t omitted = 0;

    Trace(uint64_t samples, size_t block, size_t streams, unsigned stride)
        : reserved(trace_slots(samples, block, streams, stride)), stride(stride) {
        stamps.reserve(reserved);
    }

    void stamp(const Header &h, Clock::time_point now) {
        if (!stride || h.sequence % stride) return;
        // An open-ended stream, duplicates or smaller packets can exceed the estimate.
        // Keep receiving IQ even when the timestamp budget has been exhausted.
        if (stamps.size() == trace_limit) {
            ++omitted;
            return;
        }
        auto ns = std::chrono::duration_cast<std::chrono::nanoseconds>(now.time_since_epoch());
        stamps.emplace_back(h.rx, h.channel, h.first, ns.count());
    }

    void report(py::dict &result) const {
        result["trace"] = stamps;
        result["trace_reserved"] = reserved;
        result["trace_omitted"] = omitted;
    }
};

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
                      unsigned trace_stride, Byte version, size_t mtu) {
    check_version(version);
    const auto fmt = encoding(format);
    const int bytes = fmt.bytes;
    if (block > max_samples(fmt, mtu)) throw std::invalid_argument("packet exceeds IPv4 MTU");
    if (block % fmt.group || samples % fmt.group)
        throw std::invalid_argument("packed ci12 requires block and total IQ counts divisible by 4");
    if (paths.empty() || !samples || !block || !std::isfinite(mbps) ||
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

    Trace trace(samples, block, paths.size(), trace_stride);
    uint64_t packets = 0, payload = 0;
    double elapsed;
    {
        py::gil_scoped_release unlock;
        std::vector<Byte> input(block * 4);
        for (size_t i = 0; i < input.size() / 2; ++i)
            put(input.data() + 2 * i, uint16_t(int((i * 73) % 4096) - 2048));

        std::vector<Byte> packet(header_size + bytes * block), held;
        size_t held_size = 0;
        auto start = Clock::now();
        auto transmit = [&](const std::vector<Byte> &data, size_t size) {
            if (mbps > 0) pace(start, payload * 8.0 / (mbps * 1e6));
            trace.stamp(Header::read(data.data()), Clock::now());
            ssize_t n;
            do {
                n = ::send(fd, data.data(), size, 0);
            } while (n < 0 && errno == EINTR);
            if (n < 0) throw std::system_error(errno, std::generic_category(), "send");
            ++packets;
            payload += size - header_size;
        };

        const auto &[action, target_rx, target_channel, target_seq] = fault;
        uint64_t index = 0;
        for (uint64_t first = 0; first < samples; ++index) {
            if (index % 4096 == 0) check_interrupt();
            const size_t count = std::min<uint64_t>(block, samples - first);
            const size_t size = header_size + bytes * count;
            for (const auto &[key, path] : paths) {
                const auto [rx, channel] = key;
                if (!path.empty())
                    files.at(key).read(reinterpret_cast<char *>(input.data()), count * 4);
                const bool match = rx == target_rx && channel == target_channel;
                // Loss before packetization consumes sample time but no UDP sequence number.
                const bool upstream = match && action == "upstream-loss";
                if (match && index == target_seq && (upstream || action == "drop")) continue;
                const bool after_loss = upstream && index > target_seq;
                const Byte flags = after_loss && index - 1 == target_seq ? upstream_loss : 0;
                Header{version, fmt.id, rx, flags, channel, uint16_t(count), run,
                       uint32_t(index - after_loss), first}.write(packet.data());
                encode(input.data(), packet.data() + header_size, count, bytes);
                if (match && index == target_seq) {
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
    trace.report(result);
    return result;
}

struct Buffered {
    Header header;
    std::vector<Byte> data;
};

struct Receiver {
    static constexpr size_t window = 32;
    Recorder *recorder = nullptr;
    size_t output = 0;
    std::map<uint64_t, Buffered> pending;
    std::deque<uint64_t> recent;
    std::vector<Byte> raw;
    std::vector<std::pair<uint64_t, uint64_t>> segments;
    uint64_t samples = 0, packets = 0, next = 0, highest = 0;
    uint64_t missing = 0, duplicates = 0, reordered = 0, late = 0, invalid = 0, upstream = 0;
    uint32_t next_seq = 0;

    void commit(const Header &h, const Byte *data, int bytes) {
        // Unsigned subtraction handles the transition from 0xffffffff to zero.
        const uint32_t gap = h.sequence - next_seq;
        if (h.first < next || gap > h.first - next) {
            ++invalid;
            return;
        }
        if (recorder) {
            if (segments.empty() || h.first != next)
                segments.emplace_back(samples, h.first);
            if (bytes != 4) {
                raw.resize(h.count * 4);
                decode(data, raw.data(), h.count, bytes);
                data = raw.data();
            }
            recorder->append(output, data, h.count * 4);
        }
        if (h.flags & upstream_loss) ++upstream;
        if (recent.size() == window) recent.pop_front();
        recent.push_back(h.first);
        missing += gap;
        next_seq = h.sequence + 1;
        next = h.first + h.count;
        samples += h.count;
        ++packets;
    }

    void flush(int bytes, bool finish) {
        while (!pending.empty()) {
            auto it = pending.begin();
            auto &p = it->second;
            const bool known_gap = (p.header.flags & upstream_loss) && p.header.sequence == next_seq;
            if (!finish && !known_gap && it->first > next && pending.size() <= window) break;
            commit(p.header, p.data.data(), bytes);
            pending.erase(it);
        }
    }

    void accept(Header h, const Byte *data, int bytes) {
        if (h.first < next) {
            if (std::find(recent.begin(), recent.end(), h.first) != recent.end()) ++duplicates;
            else ++late;
            return;
        }
        if (h.first == next) {
            if (h.first < highest) ++reordered;
            commit(h, data, bytes);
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
            p.data.assign(data, data + h.count * bytes);
        }
        highest = std::max(highest, h.first);
        flush(bytes, false);
    }

    py::dict report(uint64_t expected) const {
        py::dict r;
        r["packets"] = packets;
        r["samples"] = samples;
        r["missing_packets"] = missing;
        r["upstream_loss_flags"] = upstream;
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
                 bool drain, Byte version, size_t block, size_t ring_mib,
                 const std::vector<int> &writer_cpus, py::object ready_callback) {
    check_version(version);
    const auto fmt = encoding(format);
    const int bytes = fmt.bytes;
    if (paths.empty() || initial_ms < 1 || idle_ms < 1)
        throw std::invalid_argument("streams and finite positive timeouts required");
    Trace trace(expected, block, paths.size(), trace_stride);
    if (ring_mib > 256 || (!ring_mib && !writer_cpus.empty()))
        throw std::invalid_argument("invalid writer options");
    const size_t capacity = (ring_mib * 1024 * 1024 / paths.size()) & ~size_t{3};
    if (ring_mib && capacity < 4) throw std::invalid_argument("ring too small for stream count");
    Recorder recorder;
    std::map<Key, Receiver> streams;
    for (const auto &[key, path] : paths) {
        auto &stream = streams[key];
        if (!path.empty()) {
            stream.output = recorder.add(path, capacity);
            stream.recorder = &recorder;
        } else if (ring_mib) {
            throw std::invalid_argument("async writer requires recording paths");
        }
    }
    if (ring_mib) recorder.start(writer_cpus);
    if (!ready_callback.is_none()) ready_callback();

    uint64_t malformed = 0, foreign = 0, datagrams = 0;
    uint64_t format_mismatches = 0, version_mismatches = 0;
    Clock::time_point first, last;
    Clock::duration max_pause{};
    {
        py::gil_scoped_release unlock;
        // One extra byte detects an oversized datagram even if recv truncates it.
        std::array<Byte, max_datagram + 1> data;
        pollfd socket{fd, POLLIN, 0};
        auto deadline = Clock::now() + std::chrono::milliseconds(initial_ms);
        bool waiting = true;
        unsigned iterations = 0;
        while (true) {
            auto left = deadline - Clock::now();
            if (left <= Clock::duration::zero()) break;
            if (++iterations % 4096 == 0) {
                recorder.check();
                check_interrupt();
            }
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
            if (size_t(n) < header_size || size_t(n) > max_datagram) {
                ++malformed;
                continue;
            }
            const auto h = Header::read(data.data());
            if (h.version != version) {
                ++version_mismatches;
                ++malformed;
                continue;
            }
            // The run pins a single encoding, including on the very first packet.
            if (h.format != fmt.id) {
                ++format_mismatches;
                ++malformed;
                continue;
            }
            if (!h.count || h.count % fmt.group || (h.flags & ~upstream_loss) ||
                size_t(n) != header_size + h.count * bytes) {
                ++malformed;
                continue;
            }
            auto it = streams.find({h.rx, h.channel});
            if (h.run != run || it == streams.end()) {
                ++foreign;
                continue;
            }
            if (h.first > UINT64_MAX - h.count || (expected && h.first + h.count > expected)) {
                ++malformed;
                continue;
            }
            if (!datagrams++) first = now;
            else max_pause = std::max(max_pause, now - last);
            last = now;
            deadline = now + std::chrono::milliseconds(idle_ms);
            trace.stamp(h, now);
            it->second.accept(h, data.data() + header_size, bytes);
        }
        for (auto &[key, stream] : streams) stream.flush(bytes, true);
        recorder.finish();
    }
    py::dict results, counters;
    size_t peak = 0;
    for (const auto &[key, stream] : streams) {
        auto report = stream.report(expected);
        if (stream.recorder) {
            size_t used = recorder.peak(stream.output);
            report["ring_peak_bytes"] = used;
            peak = std::max(peak, used);
        }
        counters[py::cast(key)] = report;
    }
    results["ring_bytes_per_stream"] = capacity;
    results["ring_peak_bytes"] = peak;
    results["max_rx_pause_ms"] = Seconds(max_pause).count() * 1000;
    results["write_calls"] = recorder.stats.calls;
    results["write_stalls"] = recorder.stats.stalls;
    results["max_write_ms"] = recorder.stats.max_ms;
    results["written_bytes"] = recorder.stats.bytes;
    results["writer_cpu_s"] = recorder.stats.cpu_s;
    results["streams"] = counters;
    results["malformed"] = malformed;
    results["format_mismatches"] = format_mismatches;
    results["version_mismatches"] = version_mismatches;
    results["foreign"] = foreign;
    results["datagrams"] = datagrams;
    results["seconds"] = Seconds(last - first).count();
    trace.report(results);
    return results;
}

// Expose the same codec to tests and offline benchmarks without opening a socket.
py::bytes transcode(py::bytes input, const std::string &format, bool unpack) {
    const auto view = std::string_view(input);
    const int bytes = encoding(format).bytes;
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
    module.attr("WIRE_VERSION") = pluto::wire_version;
    module.attr("HEADER_SIZE") = pluto::header_size;
    module.def("trace_slots", &pluto::trace_slots);
    module.def("max_samples", [](const std::string &format, size_t mtu) {
        return pluto::max_samples(pluto::encoding(format), mtu);
    });
    module.def("send", &pluto::send_streams);
    module.def("receive", &pluto::receive, py::arg("fd"), py::arg("run"), py::arg("paths"),
               py::arg("format"), py::arg("initial_ms"), py::arg("idle_ms"), py::arg("expected"),
               py::arg("trace_stride"), py::arg("drain"), py::arg("version"), py::arg("block") = 0,
               py::arg("ring_mib") = 0, py::arg("writer_cpus") = std::vector<int>{},
               py::arg("ready_callback") = py::none());
    module.def("transcode", &pluto::transcode);
}
