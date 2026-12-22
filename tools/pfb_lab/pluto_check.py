#!/usr/bin/env python3
"""Check the +4 / -4 PFB asymmetry using only the original Pluto samples.

Usage: python3 pluto_check.py /path/to/pluto-rx-directory
Read-only. Requires Python 3 and the rx.json + rx.ci16 from pluto_rx.py.
All power units are relative to one squared ADC count. No receiver access.
"""
import argparse
import array
import cmath
import json
import math
from pathlib import Path
import statistics
import sys

SIZE = 8192
STRIDE = SIZE // 128  # 64 FFT lines per nominal PFB channel spacing
FRAME_COUNT = 8       # independent 65,536-sample time slices
WINDOW = [0.5 - 0.5 * math.cos(2 * math.pi * n / SIZE) for n in range(SIZE)]
NORM = 1 / (SIZE * sum(w*w for w in WINDOW))
REVERSE = [int(format(n, "013b")[::-1], 2) for n in range(SIZE)]
STAGES = [[cmath.exp(-1j*math.pi*k/half) for k in range(half)]
          for half in (1 << s for s in range(13))]


def spectrum(values, start):
    # Forward radix-2 FFT of one Hann-windowed block, with no dependence
    # on any PFB code, coefficients, precomputed records or hardware.
    a = [complex(values[start + 2*n], values[start + 2*n + 1]) * WINDOW[n]
         for n in REVERSE]
    for roots in STAGES:
        half = len(roots)
        for base in range(0, SIZE, half*2):
            for k, w in enumerate(roots):
                j = base + k
                u, v = a[j], a[j+half] * w
                a[j], a[j+half] = u + v, u - v
    return a


def band(power, channel):
    # Integrate one nominal channel spacing. Half-weight the shared boundaries.
    lo = channel * STRIDE - STRIDE//2
    hi = lo + STRIDE
    return (power[lo] + power[hi]) / 2 + sum(power[i] for i in range(lo+1, hi))


def ratio(a, b):
    if a <= 0 or b <= 0:
        return "undefined (zero power)"
    return f"{10*math.log10(a/b):+.3f} dB"


def analyze(folder):
    meta = json.loads((folder / "rx.json").read_text(encoding="utf-8"))
    if not isinstance(meta, dict) or (
        meta.get("scan_format") != "le:S12/16>>0" or
        meta.get("format") != "headerless interleaved little-endian int16 I,Q" or
        meta.get("channels") != ["voltage0", "voltage1"]
    ):
        raise ValueError("Expected pluto_rx.py metadata for RX I/Q")
    fs = meta.get("sample_rate_hz")
    n = meta.get("complex_samples")
    path = folder / "rx.ci16"
    if type(fs) is not int or fs <= 0 or type(n) is not int or n <= 0:
        raise ValueError("Invalid sample rate or length")
    if n * 4 != path.stat().st_size or n * 4 != meta.get("bytes"):
        raise ValueError("Capture length differs from rx.json")
    if n % (FRAME_COUNT*SIZE) or n > 16*1024*1024:
        raise ValueError("Use a whole number of 65,536-sample slices, up to 64 MiB")
    iq = array.array("h")
    with path.open("rb") as f:
        iq.fromfile(f, 2*n)
    if sys.byteorder != "little":
        iq.byteswap()
    if min(iq) < -2048 or max(iq) > 2047:
        raise ValueError("Unexpected values outside the signed 12-bit range")
    mu = complex(sum(iq[::2]), sum(iq[1::2])) / n
    print(f"Original I/Q   {n:,} samples at {fs:,} S/s, {n/fs:.6f} s")
    print(f"Record mean    I {mu.real:+.5f}, Q {mu.imag:+.5f} ADC counts")
    print(f"Independent Hann FFT   {SIZE:,} points, {fs/SIZE:.3f} Hz spacing", flush=True)
    frames, persist, residual = n//SIZE, [], 0.0
    power = [0.0]*SIZE
    pos = neg = 0.0
    for frame in range(frames):
        fft = spectrum(iq, 2*SIZE*frame)
        p = [abs(z)**2 * NORM for z in fft]
        for i, v in enumerate(p):
            power[i] += v/frames
        pos += band(p, 4)
        neg += band(p, -4)
        if (frame+1) % FRAME_COUNT == 0:
            persist.append((pos, neg))
            pos = neg = 0.0
        # Removing the global complex mean changes only the three nonzero
        # lines of the periodic Hann window's transform (DC and +/- 1).
        for i, factor in ((0, 0.5), (-1, -0.25), (1, -0.25)):
            p[i] = abs(fft[i] - mu*SIZE*factor)**2 * NORM
        residual += band(p, 0)/frames
    center = band(power, 0)
    positive = band(power, 4)
    negative = band(power, -4)
    print(f"Center power   {center:.6g} counts^2, {residual:.6g} after mean removal")
    offset = fs * 4 / 128
    print(f"At +/-{offset/1000:g} kHz   {positive:.6g} vs {negative:.6g} counts^2")
    print("Positive / negative band power  ", ratio(positive, negative))
    print(f"Positive side stronger in {sum(a>b for a,b in persist)} of {len(persist)} slices "
          f"({1000*FRAME_COUNT*SIZE/fs:.3f} ms each)")
    lines = range(4*STRIDE-STRIDE//2, 4*STRIDE+STRIDE//2)
    peak = max(lines, key=power.__getitem__)
    median = statistics.median(power[i] for i in lines)
    if power[peak] > 0:
        print(f"Strongest FFT line in the positive band   +{peak*fs/SIZE:.2f} Hz from LO")
        print("Line / median FFT power in that band    ", ratio(power[peak], median))
    print("This check uses equal-width bands. The PFB has different filter weights and rounding.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="folder containing rx.ci16 and rx.json")
    try:
        analyze(parser.parse_args().folder)
    except (OSError, ValueError, EOFError) as e:
        sys.exit(f"Check stopped. {e}")
