"""Regenerate a clean FM reference from one receiver and test direct-path cancellation.

    uv run python scripts/fm_reference.py <narrowed_run_dir> [--rx 1] [--seconds 1]

Input: a run narrowed to one station (pluto-narrow output, ~400 kS/s, centred on it).
Prints the multipath estimate per pass and cancellation with (a) the other antenna,
(b) the regenerated reference without and (c) with multipath subtraction.
"""

import argparse
from pathlib import Path

import numpy as np

from pluto_channelizer import bistatic, fm, sigmf_io


def cancel(ref, surv, taps=40, pre=4):
    res = bistatic.eca(np.roll(ref, -pre), surv, taps=taps)
    return 10 * np.log10(np.mean(np.abs(surv) ** 2) / np.mean(np.abs(res) ** 2))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run", type=Path)
    ap.add_argument("--rx", type=int, default=1)
    ap.add_argument("--offset", type=float, default=0.5)
    ap.add_argument("--seconds", type=float, default=1.0)
    ap.add_argument("--iterations", type=int, default=4)
    a = ap.parse_args()
    have = {i: a.run / f"rx{i}_ch000" for i in (0, 1) if (a.run / f"rx{i}_ch000.sigmf-meta").exists()}
    if a.rx not in have:
        raise SystemExit(f"no rx{a.rx}_ch000 in {a.run}")
    recs = {i: sigmf_io.read(p) for i, p in have.items()}
    fs = recs[a.rx].sample_rate
    if fs > 1.2e6:
        print(f"warning: {fs / 1e6:g} MS/s - narrow to one station first (pluto-narrow --station MHz)")
    i0, n = int(a.offset * fs), int(a.seconds * fs)
    xs = {i: r.samples[i0:i0 + n].astype(np.complex128) for i, r in recs.items()}
    x = xs[a.rx]
    env = np.abs(x)
    print(f"RX{a.rx + 1}: {len(x)} samples at {fs / 1e3:g} kS/s, envelope ripple {20 * np.log10(np.std(env) / np.mean(env)):.1f} dB "
          f"(multipath + noise; ~-30 dB or lower is a clean signal)")
    c0, _ = fm.regenerate(x, fs, iterations=0)
    c, info = fm.regenerate(x, fs, iterations=a.iterations)
    print(f"echo/direct estimate per pass: {[round(p, 1) for p in info['passes']]} dB")
    s = slice(len(x) // 4, len(x) // 4 + min(len(x) // 2, int(0.25 * fs)))
    print("direct-path cancellation (ECA, 40 taps):")
    if 1 - a.rx in xs:
        print(f"  ref = RX{2 - a.rx} (other antenna)                 {cancel(xs[1 - a.rx][s], x[s]):5.1f} dB")
    print(f"  ref = regenerated, no multipath subtraction   {cancel(c0[s], x[s]):5.1f} dB")
    print(f"  ref = regenerated, {a.iterations} passes                  {cancel(c[s], x[s]):5.1f} dB")


if __name__ == "__main__":
    main()
