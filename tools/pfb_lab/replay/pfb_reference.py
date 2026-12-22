"""Standard-library equivalent of the 128-channel RTL fixed-point reference.

The coefficient tables are the same hex words used to build pfb_device.sv.
Each job starts with zero history. DIF emits bit-reversed frequency order.
"""
import struct

N = 128
HOP = 64
TAPS = 16
FIRST_FULL = N * TAPS // HOP - 1
ORDER = [int(f"{i:07b}"[::-1], 2) for i in range(N)]
RECORD = struct.Struct("<hhIQ")
WINDOW = struct.Struct("<4096h")


def unpack_rom(content, rows, columns):
    lines = content.splitlines()
    if len(lines) != rows:
        raise ValueError("Wrong ROM size")
    result = []
    for line in lines:
        word = int(line, 16)
        if word >> (columns * 18):
            raise ValueError("Wrong ROM width")
        result.append([(((word >> (j * 18)) & 0x3ffff) ^ 0x20000) - 0x20000
                       for j in range(columns)])
    return result


def read_tables(archive):
    taps = unpack_rom(archive.read("pfb_taps.mem"), N, TAPS)
    twiddles = unpack_rom(archive.read("pfb_twiddles.mem"), N // 2, 2)
    # Oldest to newest samples against the fully reversed prototype.
    branches = [row[::-1] for row in taps[::-1]]
    butterflies = []
    span = N
    while span > 1:
        half = span // 2
        for base in range(0, N, span):
            for j in range(half):
                wr, wi = twiddles[j * (N // span)]
                butterflies.append((base + j, base + j + half, wr, wi))
        span //= 2
    return branches, butterflies


def frames(raw, tables):
    """Yield one list of I/Q pairs per complete hop, in wire order."""
    taps, butterflies = tables
    if len(raw) % (HOP * 4):
        raise ValueError("Incomplete hop")
    padded = bytes((N * TAPS - HOP) * 4) + raw
    for frame in range(len(raw) // (4 * HOP)):
        window = WINDOW.unpack_from(padded, frame * HOP * 4)
        r, q = [0] * N, [0] * N
        rotation = 0 if frame % 2 else HOP
        for branch, weights in enumerate(taps):
            ri = qi = 0
            index = 2 * branch
            for coeff in weights:
                ri += window[index] * coeff
                qi += window[index + 1] * coeff
                index += 2 * N
            k = branch ^ rotation
            r[k] = (ri + 512) >> 10
            q[k] = (qi + 512) >> 10
        for a, b, wr, wi in butterflies:
            dr = (r[a] - r[b] + 1) >> 1
            di = (q[a] - q[b] + 1) >> 1
            r[a] = (r[a] + r[b] + 1) >> 1
            q[a] = (q[a] + q[b] + 1) >> 1
            r[b] = (dr * wr - di * wi + 32768) >> 16
            q[b] = (dr * wi + di * wr + 32768) >> 16
        yield [(max(-32768, min(32767, (i + 32) >> 6)),
                max(-32768, min(32767, (j + 32) >> 6))) for i, j in zip(r, q)]


def check_tones(archive, tables):
    """Compare the bundled two-tone job against the original Python model."""
    job = archive.read("tones.job")
    mask = int.from_bytes(job[:16], "little")
    actual = b"".join(RECORD.pack(i, q, k, n)
                      for n, row in enumerate(frames(job[16:], tables))
                      for k, (i, q) in zip(ORDER, row) if (mask >> k) & 1)
    if len(actual) != 128 * RECORD.size or actual != archive.read("golden.records"):
        raise ValueError("CPU self-test failed on the known two-tone input")
