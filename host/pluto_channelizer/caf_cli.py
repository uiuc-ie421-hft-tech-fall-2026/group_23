"""pluto-caf: ECA + cross-ambiguity on a ref/surveillance pair of I1 recordings."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

from . import bistatic


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("ref", type=Path, help="reference recording (.sigmf-meta)")
    ap.add_argument("surv", type=Path, help="surveillance recording (.sigmf-meta)")
    ap.add_argument("--cpi", type=float, default=0.5, help="coherent processing interval, s")
    ap.add_argument("--offset", type=float, default=0.0, help="start this many seconds in")
    ap.add_argument("--max-range-km", type=float, default=120.0,
                    help="max bistatic excess range (O'Hare east-flow arrivals reach ~100 km; see pluto-geometry)")
    ap.add_argument("--max-doppler", type=float, default=400.0, help="Hz")
    ap.add_argument("--taps", type=int, default=32, help="ECA clutter taps (0 = no cancellation)")
    ap.add_argument("--batch", type=float, default=0.0,
                    help="ECA batch length, s; 0 = whole CPI (keeps slow targets, see docs C3c)")
    ap.add_argument("--plot", type=Path, help="save a range-Doppler map (needs the plot extra)")
    a = ap.parse_args(argv)

    ref, surv, fs, info = bistatic.load_pair(a.ref, a.surv)
    s0, n = int(a.offset * fs), int(a.cpi * fs)
    ref, surv = ref[s0:s0 + n], surv[s0:s0 + n]
    if info["ref_gaps"] or info["surv_gaps"]:
        print(f"warning: gaps were zero-filled: ref {info['ref_gaps']} surv {info['surv_gaps']}")
    clean = bistatic.eca(ref, surv, a.taps, batch=int(a.batch * fs) or None) if a.taps else surv
    sup = 10 * np.log10(np.mean(np.abs(surv) ** 2) / np.mean(np.abs(clean) ** 2))
    max_delay = int(a.max_range_km * 1e3 / bistatic.C * fs)
    c = bistatic.caf(ref, clean, fs, max_delay, a.max_doppler)
    hits = bistatic.detections(c)
    print(f"{len(ref) / fs:.3f} s CPI at {fs:g} S/s, ECA removed {sup:.1f} dB, "
          f"{c.power.shape[0]} delays x {c.power.shape[1]} Doppler bins")
    print(json.dumps(hits[:10], indent=1, default=float))

    if a.plot:
        import matplotlib.pyplot as plt
        lam = bistatic.C / info["frequency"] if info["frequency"] else None
        fig, ax = plt.subplots(figsize=(8, 5))
        im = ax.imshow(c.db(), origin="lower", aspect="auto", vmin=-40, vmax=0, cmap="viridis",
                       extent=[c.doppler_hz[0], c.doppler_hz[-1], 0, c.bistatic_range_m[-1] / 1e3])
        ax.set_xlabel("Doppler (Hz)" + (f"   [1 Hz = {lam:.2f} m/s bistatic]" if lam else ""))
        ax.set_ylabel("bistatic excess range (km)")
        ax.set_title(f"{a.surv.name.removesuffix('.sigmf-meta')}: CAF after ECA ({a.taps} taps)")
        fig.colorbar(im, label="dB rel. peak")
        fig.tight_layout()
        fig.savefig(a.plot, dpi=120)
        print(f"wrote {a.plot}")


if __name__ == "__main__":
    main()
