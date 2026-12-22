"""C3c: does ECA + CAF survive realistic direct-path levels?

Builds a surveillance channel with the direct path near full scale, static
clutter (zero-Doppler reflectors at short delays), receiver noise and a
target echo DPI dB below the direct path, quantizes both channels to 12 bits,
then runs ECA + CAF and reports the target's peak-to-floor ratio and whether
CA-CFAR finds it at the right cell.

The geometry study (pluto-geometry) puts DPI/echo at 48-126 dB and final
approach Doppler within +-50 Hz, crossing 0 Hz, so both axes are swept.
"""

from __future__ import annotations

import argparse
import itertools
from dataclasses import dataclass

import numpy as np

from . import bistatic, synth

FS = 400_000


@dataclass
class Case:
    dpi_db: float                 # direct path power / target echo power
    doppler_hz: float
    delay_us: float
    batch_s: float | None = 0.05  # ECA batch; None = one solve over the CPI
    taps: int = 32
    cpi_s: float = 0.5
    direct_dbfs: float = -6.0     # direct path level in the surveillance ADC
    noise_dbfs: float = -75.0     # receiver noise in the ADC (just above 12-bit quantization)
    clutter: int = 12             # number of static reflectors within the tap window
    bits: int | None = 12
    seed: int = 0


def clutter_set(n: int, max_delay_s: float, seed: int) -> tuple[synth.Echo, ...]:
    rng = np.random.default_rng(seed + 1000)
    return tuple(synth.Echo(float(d), 0.0, float(l)) for d, l in
                 zip(rng.uniform(2.5e-6, max_delay_s, n), rng.uniform(-50, -20, n)))


def run(c: Case) -> dict:
    n = int(c.cpi_s * FS)
    st = [synth.Station.noise_like(99_100_000, level_dbfs=c.direct_dbfs, seed=c.seed)]
    ref_rx = synth.Receiver(0, noise_dbfs=c.noise_dbfs)
    clutter = clutter_set(c.clutter, 0.8 * c.taps / FS, c.seed)
    surv_rx = synth.Receiver(1, echo=synth.Echo(c.delay_us * 1e-6, c.doppler_hz, -c.dpi_db),
                             noise_dbfs=c.noise_dbfs, clutter=clutter)
    ref = synth.Scene(st, ref_rx, FS, 99.1e6, c.seed).next(n)
    surv = synth.Scene(st, surv_rx, FS, 99.1e6, c.seed).next(n)
    if c.bits:
        q = lambda x: (lambda iq: (iq[:, 0] + 1j * iq[:, 1]).astype(np.complex128))(synth.quantize(x, c.bits))
        ref, surv = q(ref), q(surv)
    clean = bistatic.eca(ref, surv, c.taps, batch=int(c.batch_s * FS) if c.batch_s else None)
    cancel_db = 10 * np.log10(np.mean(abs(surv) ** 2) / np.mean(abs(clean) ** 2))
    max_delay = max(int(c.delay_us * 1e-6 * FS) + 20, 60)
    caf = bistatic.caf(ref, clean, FS, max_delay, 100.0)
    k = int(round(c.delay_us * 1e-6 * FS))
    j = int(np.argmin(abs(caf.doppler_hz - c.doppler_hz)))
    win = caf.power[max(k - 1, 0):k + 2, max(j - 1, 0):j + 2]
    floor = np.median(caf.power)
    hits = bistatic.detections(caf)
    found = any(abs(h["delay_us"] - c.delay_us) <= 1.5 / FS * 1e6 and abs(h["doppler_hz"] - c.doppler_hz) <= 4
                for h in hits)
    return {"target_db": float(10 * np.log10(win.max() / floor)), "detected": found,
            "strongest_is_target": bool(hits) and abs(hits[0]["delay_us"] - c.delay_us) <= 1.5 / FS * 1e6,
            "cancellation_db": float(cancel_db), "n_hits": len(hits),
            "expected_snr_db": float(-c.dpi_db + c.direct_dbfs - c.noise_dbfs
                                     + 10 * np.log10(150e3 * c.cpi_s))}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dpi", type=float, nargs="+", default=[60, 80, 100])
    ap.add_argument("--doppler", type=float, nargs="+", default=[0.5, 2, 5, 40])
    ap.add_argument("--delay-us", type=float, nargs="+", default=[40.0, 120.0],
                    help="40 us is inside the 32-tap (80 us) clutter window, 120 us outside")
    ap.add_argument("--batch", type=float, nargs="+", default=[0.05, 0.0], help="s; 0 = whole CPI")
    a = ap.parse_args(argv)
    print(f"{'DPI dB':>6} {'fd Hz':>6} {'delay us':>8} {'batch':>6} | {'target dB':>9} {'expect':>6} "
          f"{'found':>5} {'top':>4} {'cancel dB':>9} {'hits':>4}")
    for dpi, fd, d, b in itertools.product(a.dpi, a.doppler, a.delay_us, a.batch):
        r = run(Case(dpi, fd, d, b or None))
        print(f"{dpi:6.0f} {fd:6.1f} {d:8.1f} {('CPI' if not b else f'{b:g}s'):>6} | {r['target_db']:9.1f} "
              f"{r['expected_snr_db']:6.1f} {str(r['detected']):>5} {str(r['strongest_is_target']):>4} "
              f"{r['cancellation_db']:9.1f} {r['n_hits']:4d}", flush=True)


if __name__ == "__main__":
    main()
