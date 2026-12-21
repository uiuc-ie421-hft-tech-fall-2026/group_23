#pragma once

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <future>
#include <memory>
#include <string>
#include <stdexcept>
#include <system_error>
#include <thread>
#include <vector>
#include <time.h>
#ifdef __linux__
#include <pthread.h>
#include <sched.h>
#endif

namespace pluto {

// One producer and one consumer per file. A release publishes complete IQ
// pairs. The producer cannot reuse their storage until write() returns.
class ByteRing {
    static_assert(std::atomic<uint64_t>::is_always_lock_free);
    std::vector<uint8_t> data;
    alignas(64) std::atomic<uint64_t> head{0};
    alignas(64) std::atomic<uint64_t> tail{0};

public:
    size_t peak = 0;  // producer only, read after join
    explicit ByteRing(size_t capacity = 0) : data(capacity) {}
    size_t capacity() const { return data.size(); }

    void push(const uint8_t *src, size_t size) {
        auto end = head.load(std::memory_order_relaxed);
        size_t used = end - tail.load(std::memory_order_acquire);
        if (size > capacity() - used)
            throw std::overflow_error("recording ring full (" + std::to_string(used) +
                " of " + std::to_string(capacity()) + " bytes occupied, need " +
                std::to_string(size) + " more). Increase --ring-mib or reduce the input rate");
        size_t offset = end % capacity();
        size_t first = std::min(size, capacity() - offset);
        std::memcpy(data.data() + offset, src, first);
        if (size > first) std::memcpy(data.data(), src + first, size - first);
        peak = std::max(peak, used + size);
        head.store(end + size, std::memory_order_release);
    }

    // Bound work per visit so a busy stream cannot starve its neighbors.
    template<class Write>
    bool consume(bool finishing, Write write) {
        auto start = tail.load(std::memory_order_relaxed);
        size_t ready = head.load(std::memory_order_acquire) - start;
        if (!ready || (!finishing && ready < std::min<size_t>(65536, capacity() / 4)))
            return false;
        size_t offset = start % capacity();
        size_t size = std::min<size_t>({ready, capacity() - offset, 256 * 1024});
        write(data.data() + offset, size);
        tail.store(start + size, std::memory_order_release);
        return true;
    }
};

struct WriteStats {
    uint64_t calls = 0, stalls = 0, bytes = 0;
    double max_ms = 0, cpu_s = 0;
};

class Recorder {
    using Timer = std::chrono::steady_clock;
    struct Output {
        std::ofstream file;
        ByteRing ring;
        explicit Output(size_t capacity) : ring(capacity) {}
    };
    std::vector<std::unique_ptr<Output>> outputs;
    std::thread worker;
    std::atomic<bool> done{false}, failed{false};
    std::exception_ptr error;

    static double cpu_seconds() {
        timespec ts{};
        clock_gettime(CLOCK_THREAD_CPUTIME_ID, &ts);
        return ts.tv_sec + ts.tv_nsec * 1e-9;
    }

    static void pin(const std::vector<int> &cpus) {
        if (cpus.empty()) return;
#ifdef __linux__
        cpu_set_t mask;
        CPU_ZERO(&mask);
        for (int cpu : cpus) {
            if (cpu < 0 || cpu >= CPU_SETSIZE) throw std::invalid_argument("invalid writer CPU");
            CPU_SET(cpu, &mask);
        }
        int status = pthread_setaffinity_np(pthread_self(), sizeof(mask), &mask);
        if (status) throw std::system_error(status, std::generic_category(), "writer affinity");
#else
        throw std::invalid_argument("writer CPU pinning requires Linux");
#endif
    }

    void write(Output &out, const uint8_t *data, size_t size) {
        auto before = Timer::now();
        out.file.write(reinterpret_cast<const char *>(data), size);
        double ms = std::chrono::duration<double, std::milli>(Timer::now() - before).count();
        stats.max_ms = std::max(stats.max_ms, ms);
        stats.stalls += ms >= 1;
        ++stats.calls;
        stats.bytes += size;
    }

    void drain() {
        while (true) {
            // Observe stop before scanning, so the final scan sees every publication.
            bool finishing = done.load(std::memory_order_acquire);
            bool worked = false;
            for (auto &out : outputs) {
                worked |= out->ring.consume(finishing, [&](const uint8_t *ptr, size_t size) {
                    write(*out, ptr, size);
                });
            }
            if (!worked) {
                if (finishing) return;
                std::this_thread::sleep_for(std::chrono::microseconds(100));
            }
        }
    }

    void stop() {
        if (worker.joinable()) {
            done.store(true, std::memory_order_release);
            worker.join();
        }
    }

public:
    WriteStats stats;  // owner reads only after finish()
    size_t add(const std::string &path, size_t capacity) {
        auto out = std::make_unique<Output>(capacity);
        out->file.exceptions(std::ios::badbit | std::ios::failbit);
        out->file.open(path, std::ios::binary);
        outputs.push_back(std::move(out));
        return outputs.size() - 1;
    }

    void start(const std::vector<int> &cpus) {
        std::promise<void> ready;
        auto started = ready.get_future();
        worker = std::thread([this, cpus, ready = std::move(ready)]() mutable {
            try {
                pin(cpus);
            } catch (...) {
                ready.set_exception(std::current_exception());
                return;
            }
            ready.set_value();
            try {
                double start = cpu_seconds();
                drain();
                stats.cpu_s = cpu_seconds() - start;
            } catch (...) {
                error = std::current_exception();
                failed.store(true, std::memory_order_release);
            }
        });
        started.get();
    }

    void append(size_t id, const uint8_t *data, size_t size) {
        auto &out = *outputs[id];
        if (!out.ring.capacity()) return write(out, data, size);
        check();
        out.ring.push(data, size);
    }

    void check() const {
        if (failed.load(std::memory_order_acquire)) std::rethrow_exception(error);
    }

    size_t peak(size_t id) const { return outputs[id]->ring.peak; }

    void finish() {
        stop();
        check();
        for (auto &out : outputs) out->file.close();
    }

    ~Recorder() { stop(); }  // also join on interrupts, overflow or socket errors
};
}  // namespace pluto
