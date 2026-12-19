#pragma once

#include <algorithm>
#include <array>
#include <cstdint>
#include <stdexcept>
#include <string>

namespace pluto {
using Byte = std::uint8_t;
constexpr size_t header_size = 20;
constexpr size_t max_samples = 256;
constexpr size_t max_bytes = header_size + 4 * max_samples;
using Datagram = std::array<Byte, max_bytes>;

inline int width(const std::string &format) {
    if (format == "ci16_le") return 4;
    if (format == "ci12_packed_le") return 3;
    if (format == "ci8") return 2;
    throw std::invalid_argument("unknown encoding");
}

template <typename T>
void put(Byte *out, T v) {
    for (size_t i = 0; i < sizeof(T); ++i) out[i] = Byte(v >> (8 * i));
}

template <typename T>
T get(const Byte *in) {
    T v = 0;
    for (size_t i = 0; i < sizeof(T); ++i) v |= T(in[i]) << (8 * i);
    return v;
}

struct Header {
    Byte rx;
    uint16_t channel;
    uint32_t run, sequence;
    uint64_t first;

    void write(Byte *p) const {
        p[0] = 1;
        p[1] = rx;
        put(p + 2, channel);
        put(p + 4, run);
        put(p + 8, sequence);
        put(p + 12, first);
    }

    static Header read(const Byte *p) {
        return {p[1], get<uint16_t>(p + 2), get<uint32_t>(p + 4),
                get<uint32_t>(p + 8), get<uint64_t>(p + 12)};
    }
};

inline int sign_extend(unsigned v, unsigned bits) {
    const int sign = 1 << (bits - 1);
    return (int(v) ^ sign) - sign;
}

// Disk always holds unscaled ci16_le. Narrow wire formats accept signed ADC counts.
inline void encode(const Byte *src, Byte *dst, size_t count, int bytes) {
    if (bytes == 4) {
        std::copy_n(src, count * 4, dst);
        return;
    }
    for (size_t n = 0; n < count; ++n, src += 4, dst += bytes) {
        const int i = sign_extend(get<uint16_t>(src), 16);
        const int q = sign_extend(get<uint16_t>(src + 2), 16);
        if (i < -2048 || i > 2047 || q < -2048 || q > 2047)
            throw std::range_error("narrow encodings require signed 12-bit ADC counts");
        if (bytes == 3) {
            dst[0] = Byte(i);
            dst[1] = Byte(((unsigned(i) >> 8) & 15) | (unsigned(q) << 4));
            dst[2] = Byte(unsigned(q) >> 4);
        } else {
            // Keep the top eight bits, including sign, of each 12-bit count.
            dst[0] = Byte(unsigned(i) >> 4);
            dst[1] = Byte(unsigned(q) >> 4);
        }
    }
}

inline void decode(const Byte *src, Byte *dst, size_t count, int bytes) {
    if (bytes == 4) {
        std::copy_n(src, count * 4, dst);
        return;
    }
    for (size_t n = 0; n < count; ++n, src += bytes, dst += 4) {
        int i, q;
        if (bytes == 3) {
            i = sign_extend(src[0] | ((src[1] & 15) << 8), 12);
            q = sign_extend((src[1] >> 4) | (src[2] << 4), 12);
        } else {
            i = sign_extend(src[0], 8) * 16;
            q = sign_extend(src[1], 8) * 16;
        }
        put(dst, uint16_t(i));
        put(dst + 2, uint16_t(q));
    }
}
}  // namespace pluto
