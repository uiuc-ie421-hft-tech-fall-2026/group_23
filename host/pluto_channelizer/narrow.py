"""pluto-narrow: cut one FM station out of a wideband I1 recording at 400 kS/s.

Mixes the station to baseband, low-passes to +-120 kHz, and resamples by the
exact rational factor, writing a new I1 recording that pluto-caf can use
directly. Phase stays continuous across the file because the mixer is
driven by the absolute sample index. Gaps (zero-filled) pass through and
are kept as `pluto:gap` annotations at the scaled positions. The output is a
new raw (JSON v2) run directory, `<input dir>_<station/100 kHz>`, e.g. `run123_915/`.
"""

from __future__ import annotations

import argparse
from fractions import Fraction
from pathlib import Path

import numpy as np
from scipy import signal

from . import runcfg, sigmf_io


def narrow(x: np.ndarray, fs: float, offset_hz: float, start_index: int = 0, out_rate: int = 400_000,
           cutoff_hz: float = 120e3) -> tuple[np.ndarray, Fraction]:
    n = start_index + np.arange(len(x))
    y = x * np.exp(-2j * np.pi * offset_hz / fs * n)
    ratio = Fraction(out_rate) / Fraction(fs).limit_denominator(1_000_000)
    ratio = ratio.limit_denominator(1000)
    h = signal.firwin(255, cutoff_hz, fs=fs, window=("kaiser", 8.0))
    y = signal.fftconvolve(y, h, mode="same")
    y = signal.resample_poly(y, ratio.numerator, ratio.denominator)
    return y.astype(np.complex64), ratio


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("inputs", nargs="+", type=Path, help="wideband streams, e.g. captures/run123/rx0_ch000.sigmf-meta")
    ap.add_argument("--station", type=float, required=True, help="station frequency, MHz")
    ap.add_argument("--rate", type=int, default=400_000)
    ap.add_argument("--out", type=Path, help="output run directory (default: <input dir>_<station>, e.g. run123_915)")
    a = ap.parse_args(argv)
    f_st = int(round(a.station * 1e6))
    for p in a.inputs:
        rec = sigmf_io.read(p)
        g = dict(rec.meta["global"])
        lo = rec.frequency
        if lo is None:
            raise SystemExit(f"{p}: no core:frequency, can't place the station")
        y, ratio = narrow(rec.samples, g["core:sample_rate"], f_st - lo, rec.start_index, a.rate)
        scale = y.real.std() + y.imag.std()
        g.update({"core:sample_rate": a.rate, "pluto:narrowed_from": {
            "file": f"{p.parent.name}/{p.name}", "lo_hz": lo, "station_hz": f_st,
            "input_rate": g["core:sample_rate"], "ratio": f"{ratio.numerator}/{ratio.denominator}"}})
        g["pluto:channel_id"] = 0
        # The result is its own raw (JSON v2) run: one stream per RX centred on the station.
        outdir = a.out or p.parent.with_name(f"{p.parent.name}_{f_st // 100_000}")
        run = runcfg.raw_run(g.get("pluto:run_id") or 0, f_st, a.rate,
                             receivers=(rec.run or {}).get("receivers"))
        sigmf_io.write_run(outdir, run)
        base = outdir / sigmf_io.stream_name(g.get("pluto:rx_id", 0), None)
        start = int(round(rec.start_index * ratio))
        with sigmf_io.Writer(base, g, f_st) as w:
            w.write(y, start)   # values stay in ADC counts; filtering keeps them in range
            for gi, cnt in rec.gaps:
                w.annotate(int((gi - rec.start_index) * ratio), max(1, int(cnt * ratio)), gap=True)
        print(f"{base}.sigmf-meta  ({len(y)} samples at {a.rate}, rms {scale:.1f})")


if __name__ == "__main__":
    main()
