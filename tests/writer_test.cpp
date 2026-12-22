// Deterministic concurrency tests without socket scheduling or disk-speed assumptions.
#include "writer.hpp"
#include <cassert>
#include <iostream>

using namespace pluto;

int main() {
    ByteRing ring(128);
    std::vector<uint8_t> bytes(256);
    for (size_t i = 0; i < bytes.size(); ++i) bytes[i] = uint8_t(i);

    // Hold the first write in flight while the producer fills the rest of the ring.
    std::promise<void> entered, resume;
    auto gate = resume.get_future();
    ring.push(bytes.data(), 80);
    std::thread writer([&] {
        bool consumed = ring.consume(false, [&](const uint8_t *data, size_t n) {
            entered.set_value();
            gate.wait();
            assert(n == 80 && std::equal(data, data+n, bytes.data()));
        });
        assert(consumed);
    });
    entered.get_future().wait();
    ring.push(bytes.data()+80, 48);
    bool overflow = false;
    try {
        ring.push(bytes.data()+128, 4);
    } catch (const std::overflow_error &) {
        overflow = true;
    }
    assert(overflow && ring.peak == 128);
    resume.set_value();
    writer.join();

    // Trigger a wrapped read and then a wrapped write, retaining byte order.
    ring.push(bytes.data()+128, 16);
    size_t pos = 80;
    auto verify = [&](const uint8_t *data, size_t n) {
        assert(std::equal(data, data+n, bytes.data()+pos));
        pos += n;
    };
    assert(ring.consume(false, verify) && pos == 128);
    assert(!ring.consume(false, verify));
    assert(ring.consume(true, verify) && pos == 144);
    ring.push(bytes.data(), 120);
    pos = 0;
    while (ring.consume(true, verify)) {}
    assert(pos == 120);

    // Reuse the storage many times while producer and consumer run independently.
    ByteRing concurrent(4096);
    constexpr size_t count = 100000;
    std::atomic<size_t> consumed{0};
    std::thread reader([&] {
        size_t offset = 0;
        while (offset < count * 64) {
            concurrent.consume(true, [&](const uint8_t *p, size_t n) {
                for (size_t j=0; j<n; ++j) assert(p[j] == uint8_t(offset+j));
                offset += n;
            });
            consumed.store(offset);
        }
    });
    for (size_t i=0; i<count; ++i) {
        while (i*64 - consumed.load() >= 4096) std::this_thread::yield();
        concurrent.push(bytes.data() + (i%4)*64, 64);
    }
    reader.join();
    assert(consumed == count*64);
    std::cout << "Ring tests passed\n";
}
