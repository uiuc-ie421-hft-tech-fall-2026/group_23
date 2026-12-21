#pragma once

#include <algorithm>
#include <array>
#include <cstdint>
#include <stdexcept>
#include <string>

namespace pluto {
using Byte = std::uint8_t;
constexpr Byte wire_version = 2;
constexpr Byte upstream_loss = 0x01;
constexpr size_t header_size = 24;
constexpr size_t ipv4_udp_overhead = 20 + 8;
constexpr size_t max_datagram = 65535 - ipv4_udp_overhead;

struct Encoding {
    Byte id;
    int bytes;
    size_t group;
};

inline Encoding encoding(const std::string &format) {
    if (format == "ci16_le") return {0, 4, 1};
    if (format == "ci8") return {1, 2, 1};
    if (format == "ci12_packed_le") return {2, 3, 4};
    throw std::invalid_argument("unknown encoding");
}

inline size_t max_samples(Encoding fmt, size_t mtu) {
    if (mtu > 65535 || mtu <= ipv4_udp_overhead + header_size)
        throw std::invalid_argument("invalid IPv4 MTU");
    const size_t n = (mtu - ipv4_udp_overhead - header_size) / fmt.bytes;
    return n - n % fmt.group;
}

inline void check_version(Byte version) {
    // Both choices use the 24-byte layout. Version 1 is Adi's draft.
    if (version != 1 && version != wire_version)
        throw std::invalid_argument("unsupported I3 wire version");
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
    Byte version, format, rx, flags;
    uint16_t channel, count;
    uint32_t run, sequence;
    uint64_t first;

    void write(Byte *p) const {
        p[0] = version;
        p[1] = format;
        p[2] = rx;
        p[3] = flags;
        put(p + 4, channel);
        put(p + 6, count);
        put(p + 8, run);
        put(p + 12, sequence);
        put(p + 16, first);
    }

    static Header read(const Byte *p) {
        return {p[0], p[1], p[2], p[3], get<uint16_t>(p + 4), get<uint16_t>(p + 6),
                get<uint32_t>(p + 8), get<uint32_t>(p + 12), get<uint64_t>(p + 16)};
    }
};

inline int sign_extend(unsigned v, unsigned bits) {
    const int sign = 1 << (bits - 1);
    return (int(v) ^ sign) - sign;
}

// Match the reference sender's clip(floor(x / 16 + 0.5), -128, 127).
// Bias before integer division so negative values round the same way.
inline Byte quantize_ci8(int value) {
    return Byte(std::min(127, (value + 2048 + 8) / 16 - 128));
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
            dst[0] = quantize_ci8(i);
            dst[1] = quantize_ci8(q);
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
