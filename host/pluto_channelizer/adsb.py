"""ADS-B (Mode S extended squitter, 1090 MHz) decoding for ground truth.

Aircraft broadcast their position, altitude, velocity and callsign at 1090 MHz. Decoding
them from a Pluto capture gives positions to check radar detections against.

Signal: pulse-position modulation at 1 Mbit/s. An 8 us preamble (pulses at 0, 1, 3.5 and
4.5 us) is followed by 112 bits (DF17/18), each a 0.5 us pulse in the first ('1') or
second ('0') half of its microsecond. The last 24 bits are a CRC parity over the rest.

Capture: pluto-radar-capture --lo 1090 --rate 6 --bw 6 --rx 1|2. Any rate is resampled to 4 MS/s,
but the 0.5 us pulses need bandwidth: on synthetic data 6 MS/s decodes 97% of messages at
10 dB SNR, 4 MS/s 51%, and 2 MS/s none (a 1 MHz filter erases the alternating preamble).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction

import numpy as np
from scipy import signal

GEN = 0x1FFF409                 # CRC-24 generator polynomial
CHIP = 0.5e-6
PREAMBLE_HI = (0, 2, 7, 9)
PREAMBLE_LO = (1, 3, 4, 5, 6, 8, 10, 11, 12, 13, 14, 15)
NZ = 15
CHARS = "#ABCDEFGHIJKLMNOPQRSTUVWXYZ##### ###############0123456789######"


# ---------------------------------------------------------------- bits and CRC

def crc24(bits_int: int, nbits: int) -> int:
    """Remainder of the first nbits-24 bits (with 24 zero bits appended) ... applied to a full
    message it is 0 when the parity is right."""
    d = bits_int
    for i in range(nbits - 24):
        if (d >> (nbits - 1 - i)) & 1:
            d ^= GEN << (nbits - 25 - i)
    return d & 0xFFFFFF


def with_parity(msg88: int) -> int:
    return (msg88 << 24) | crc24(msg88 << 24, 112)


def field_(v: int, nbits: int, start: int, length: int) -> int:
    """Bits [start, start+length) of an nbits-wide integer, MSB = bit 0."""
    return (v >> (nbits - start - length)) & ((1 << length) - 1)


# ---------------------------------------------------------------- CPR position

def nl(lat: float) -> int:
    if abs(lat) >= 87.0:
        return 1 if abs(lat) > 87.0 else 2
    a = 1 - (1 - np.cos(np.pi / (2 * NZ))) / np.cos(np.radians(lat)) ** 2
    return int(np.floor(2 * np.pi / np.arccos(a)))


def cpr_encode(lat: float, lon: float, odd: int) -> tuple[int, int]:
    dlat = 360.0 / (4 * NZ - odd)
    yz = int(np.floor(2 ** 17 * ((lat % dlat) / dlat) + 0.5))
    rlat = dlat * (yz / 2 ** 17 + np.floor(lat / dlat))
    dlon = 360.0 / max(nl(rlat) - odd, 1)
    xz = int(np.floor(2 ** 17 * ((lon % dlon) / dlon) + 0.5))
    return yz & 0x1FFFF, xz & 0x1FFFF


def cpr_local(lat_cpr: int, lon_cpr: int, odd: int, ref_lat: float, ref_lon: float) -> tuple[float, float]:
    """Position from one message and a reference within ~180 NM."""
    yc, xc = lat_cpr / 2 ** 17, lon_cpr / 2 ** 17
    dlat = 360.0 / (4 * NZ - odd)
    j = np.floor(ref_lat / dlat) + np.floor(0.5 + (ref_lat % dlat) / dlat - yc)
    lat = dlat * (j + yc)
    dlon = 360.0 / max(nl(lat) - odd, 1)
    m = np.floor(ref_lon / dlon) + np.floor(0.5 + (ref_lon % dlon) / dlon - xc)
    return float(lat), float(dlon * (m + xc))


def cpr_global(even: tuple[int, int], odd: tuple[int, int], latest_odd: bool) -> tuple[float, float] | None:
    """Unambiguous position from an even/odd pair (sent within ~10 s of each other)."""
    y0, x0 = even[0] / 2 ** 17, even[1] / 2 ** 17
    y1, x1 = odd[0] / 2 ** 17, odd[1] / 2 ** 17
    j = np.floor(59 * y0 - 60 * y1 + 0.5)
    lat0 = 360.0 / 60 * ((j % 60) + y0)
    lat1 = 360.0 / 59 * ((j % 59) + y1)
    lat0 -= 360 * (lat0 >= 270)
    lat1 -= 360 * (lat1 >= 270)
    if nl(lat0) != nl(lat1):
        return None
    lat = lat1 if latest_odd else lat0
    n = nl(lat)
    ni = max(n - (1 if latest_odd else 0), 1)
    m = np.floor(x0 * (n - 1) - x1 * n + 0.5)
    lon = 360.0 / ni * ((m % ni) + (x1 if latest_odd else x0))
    lon -= 360 * (lon >= 180)
    return float(lat), float(lon)


# ---------------------------------------------------------------- message fields

def decode_altitude(alt12: int) -> float | None:
    if alt12 == 0:
        return None
    if alt12 & 0x10:                                   # Q bit: 25 ft steps
        n = ((alt12 & 0xFE0) >> 1) | (alt12 & 0x0F)
        return n * 25.0 - 1000.0
    return None                                        # Gillham (100 ft) code: rare, not handled


def encode_altitude(ft: float) -> int:
    n = int(round((ft + 1000) / 25))
    return ((n & 0x7F0) << 1) | 0x10 | (n & 0x0F)


@dataclass
class Message:
    t: float                    # seconds from capture start
    sample: int
    df: int
    icao: int
    tc: int
    level_db: float
    fields: dict = field(default_factory=dict)


def parse(bits: int, t: float = 0.0, sample: int = 0, level_db: float = 0.0) -> Message | None:
    df = field_(bits, 112, 0, 5)
    if df not in (17, 18) or crc24(bits, 112) != 0:
        return None
    icao = field_(bits, 112, 8, 24)
    me = field_(bits, 112, 32, 56)
    tc = field_(me, 56, 0, 5)
    f = {}
    if 1 <= tc <= 4:
        f["callsign"] = "".join(CHARS[field_(me, 56, 8 + 6 * i, 6)] for i in range(8)).strip("#").strip()
    elif 9 <= tc <= 18:
        f["alt_ft"] = decode_altitude(field_(me, 56, 8, 12))
        f["odd"] = field_(me, 56, 21, 1)
        f["lat_cpr"] = field_(me, 56, 22, 17)
        f["lon_cpr"] = field_(me, 56, 39, 17)
    elif tc == 19:
        st = field_(me, 56, 5, 3)
        if st in (1, 2):
            k = 4 if st == 2 else 1
            sew, vew = field_(me, 56, 13, 1), field_(me, 56, 14, 10)
            sns, vns = field_(me, 56, 24, 1), field_(me, 56, 25, 10)
            svr, vr = field_(me, 56, 36, 1), field_(me, 56, 37, 9)
            if vew and vns:
                f["v_east_kt"] = (-1 if sew else 1) * (vew - 1) * k
                f["v_north_kt"] = (-1 if sns else 1) * (vns - 1) * k
            if vr:
                f["vrate_fpm"] = (-1 if svr else 1) * (vr - 1) * 64
    return Message(t, sample, df, icao, tc, level_db, f)


# ---------------------------------------------------------------- encoder (tests, synthetic captures)

def encode_position(icao: int, lat: float, lon: float, alt_ft: float, odd: int, tc: int = 11) -> int:
    y, x = cpr_encode(lat, lon, odd)
    me = (tc << 51) | (encode_altitude(alt_ft) << 36) | (odd << 34) | (y << 17) | x
    return with_parity((17 << 83) | (5 << 80) | (icao << 56) | me)


def encode_velocity(icao: int, v_east_kt: float, v_north_kt: float, vrate_fpm: float) -> int:
    vew, vns = int(round(abs(v_east_kt))) + 1, int(round(abs(v_north_kt))) + 1
    vr = int(round(abs(vrate_fpm) / 64)) + 1
    me = ((19 << 51) | (1 << 48) | (int(v_east_kt < 0) << 42) | (vew << 32) | (int(v_north_kt < 0) << 31)
          | (vns << 21) | (int(vrate_fpm < 0) << 19) | (vr << 10))
    return with_parity((17 << 83) | (5 << 80) | (icao << 56) | me)


def encode_callsign(icao: int, callsign: str) -> int:
    cs = callsign.upper().ljust(8)[:8]
    me = 4 << 51
    for i, ch in enumerate(cs):
        me |= CHARS.index(ch) << (42 - 6 * i)
    return with_parity((17 << 83) | (5 << 80) | (icao << 56) | me)


def chips(bits: int) -> np.ndarray:
    pre = np.zeros(16)
    pre[list(PREAMBLE_HI)] = 1
    b = np.array([(bits >> (111 - i)) & 1 for i in range(112)])
    return np.concatenate([pre, np.stack([b, 1 - b], 1).ravel()])


def modulate(msgs: list[tuple[float, int, float]], n: int, fs: float, noise: float = 1.0,
             freq_hz: float = 12e3, seed: int = 0) -> np.ndarray:
    """Complex capture with messages (start_s, bits, amplitude) over complex noise of rms `noise`."""
    rng = np.random.default_rng(seed)
    x = noise / np.sqrt(2) * (rng.normal(size=n) + 1j * rng.normal(size=n))
    up = 24e6
    for t0, bits, amp in msgs:
        c = np.repeat(chips(bits), int(up * CHIP))
        y = signal.resample_poly(c, *_ratio(fs, up)) * amp
        i0 = int(round(t0 * fs))
        m = min(len(y), n - i0)
        ph = rng.uniform(0, 2 * np.pi)
        tt = (i0 + np.arange(m)) / fs
        x[i0:i0 + m] += y[:m] * np.exp(1j * (ph + 2 * np.pi * freq_hz * tt))
    return x


# ---------------------------------------------------------------- demodulator

def _ratio(target: float, fs: float) -> tuple[int, int]:
    r = Fraction(target / fs).limit_denominator(1000)
    return r.numerator, r.denominator


def demodulate(x: np.ndarray, fs: float, min_snr_db: float = 6.0) -> list[Message]:
    """All CRC-valid DF17/18 messages in a complex capture."""
    work = 4e6
    mag = np.abs(x).astype(np.float64)
    if fs != work:
        mag = np.maximum(signal.resample_poly(mag, *_ratio(work, fs)), 0)
    k = 2                                                      # samples per chip at 4 MS/s
    S = np.convolve(mag, np.ones(k), mode="full")[k - 1:]       # S[n] = energy of the chip starting at n
    S = np.concatenate([S, np.zeros(240 * k)])
    n = len(mag)
    hi = sum(S[j * k:j * k + n] for j in PREAMBLE_HI) / 4
    lo = sum(S[j * k:j * k + n] for j in PREAMBLE_LO) / 12
    floor = np.median(S[:n]) + 1e-12
    cand = np.flatnonzero((hi > 2.0 * lo) & (hi > floor * 10 ** (min_snr_db / 20)))
    out, last = [], -10 ** 9
    for c in cand:
        if c < last + 240 * k:                                 # inside an already decoded message
            continue
        if c + 1 < n and hi[c + 1] > hi[c] and (hi[c + 1] > 2 * lo[c + 1]):
            continue                                           # a better-aligned start follows
        best = None
        for s0 in (c, c - 1, c + 1):
            if s0 < 0:
                continue
            idx = s0 + (16 + 2 * np.arange(112)) * k
            a, b = S[idx], S[idx + k]
            bits = int("".join("1" if v else "0" for v in (a > b)), 2)
            m = parse(bits, t=s0 / work, sample=int(s0 * fs / work),
                      level_db=float(20 * np.log10(hi[s0] / floor)))
            if m is not None:
                best = m
                break
        if best is not None:
            out.append(best)
            last = c
    return out


# ---------------------------------------------------------------- tracks

@dataclass
class Aircraft:
    icao: int
    callsign: str = ""
    points: list = field(default_factory=list)       # (t, lat, lon, alt_ft)
    velocity: list = field(default_factory=list)     # (t, v_east_kt, v_north_kt, vrate_fpm)
    messages: int = 0
    _even: tuple | None = None
    _odd: tuple | None = None


def tracks(msgs: list[Message], ref_lat: float, ref_lon: float) -> dict[int, Aircraft]:
    """Group messages per aircraft and resolve positions (global pairs when possible, else local)."""
    acs: dict[int, Aircraft] = {}
    for m in sorted(msgs, key=lambda m: m.t):
        a = acs.setdefault(m.icao, Aircraft(m.icao))
        a.messages += 1
        f = m.fields
        if "callsign" in f:
            a.callsign = f["callsign"]
        if "v_east_kt" in f:
            a.velocity.append((m.t, f["v_east_kt"], f["v_north_kt"], f.get("vrate_fpm", 0)))
        if "lat_cpr" in f and f.get("alt_ft") is not None:
            cur = (f["lat_cpr"], f["lon_cpr"], m.t)
            if f["odd"]:
                a._odd = cur
            else:
                a._even = cur
            pos = None
            if a._even and a._odd and abs(a._even[2] - a._odd[2]) < 10:
                pos = cpr_global(a._even[:2], a._odd[:2], latest_odd=bool(f["odd"]))
                if pos and a.points:                            # sanity: no jumps over ~1 km per second
                    t0, la0, lo0, _ = a.points[-1]
                    if _dist_km(la0, lo0, *pos) > 1.0 + 0.4 * (m.t - t0):
                        pos = None
            if pos is None:
                pos = cpr_local(f["lat_cpr"], f["lon_cpr"], f["odd"], *(a.points[-1][1:3] if a.points else (ref_lat, ref_lon)))
            a.points.append((m.t, pos[0], pos[1], f["alt_ft"]))
    return acs


def _dist_km(la1, lo1, la2, lo2):
    dy = (la2 - la1) * 111.2
    dx = (lo2 - lo1) * 111.2 * np.cos(np.radians((la1 + la2) / 2))
    return float(np.hypot(dx, dy))
