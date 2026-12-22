"""Per-RX power spectrum as a text table: signal level vs noise floor on each input.

    uv run python scripts/spectrum.py captures/x/run123 [--bins 40]

Use a capture wider than the signal (e.g. --rate 10 at a TV channel edge)
so both occupied and empty spectrum are in view.
"""

import argparse
from pathlib import Path

import numpy as np

from pluto_channelizer import sigmf_io


def psd(x, nfft=4096):
    n = len(x) // nfft * nfft
    w = np.hanning(nfft)
    seg = x[:n].reshape(-1, nfft) * w
    p = np.mean(np.abs(np.fft.fft(seg, axis=1)) ** 2, axis=0) / np.sum(w ** 2)
    return np.fft.fftshift(p) / (2 * 2048.0 ** 2)          # relative to 12-bit full scale


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run", type=Path)
    ap.add_argument("--bins", type=int, default=40)
    a = ap.parse_args()
    recs = [sigmf_io.read(a.run / f"rx{i}_ch000") for i in (0, 1)]
    fs, f0 = recs[0].sample_rate, recs[0].frequency
    ps = [psd(r.samples.astype(np.complex128)) for r in recs]
    nfft = len(ps[0])
    f = (np.arange(nfft) - nfft // 2) * fs / nfft
    edges = np.linspace(-0.45 * fs, 0.45 * fs, a.bins + 1)
    print(f"centre {f0 / 1e6:.3f} MHz, {fs / 1e6:g} MS/s; dBFS per FFT bin, mean over each row's band")
    print(f"{'MHz':>9}  {'RX1':>7} {'RX2':>7}  RX2-RX1")
    rows = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (f >= lo) & (f < hi)
        v = [10 * np.log10(np.mean(p[m])) for p in ps]
        rows.append(v)
        print(f"{(f0 + (lo + hi) / 2) / 1e6:9.3f}  {v[0]:7.1f} {v[1]:7.1f}  {v[1] - v[0]:+6.1f}")
    r = np.array(rows)
    for i, name in enumerate(("RX1", "RX2")):
        lo10, hi10 = np.percentile(r[:, i], 10), np.percentile(r[:, i], 90)
        print(f"{name}: floor ~{lo10:.1f}, strongest ~{hi10:.1f} -> occupied-to-floor ~{hi10 - lo10:.1f} dB")


if __name__ == "__main__":
    main()
