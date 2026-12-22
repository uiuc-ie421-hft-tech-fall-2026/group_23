"""Build a clean ATSC reference from one receiver and test how well it cancels the direct path.

    uv run python scripts/atsc_reference.py <run_dir> [--rx 1] [--channel 23] [--seconds 0.5]

Needs a capture that covers the whole 6 MHz channel, e.g.
    pluto-capture --lo 527 --rate 8 --bw 7 ...   (RF 23, pilot at 524.309 MHz)

Prints pilot offset, clock offset, symbol EVM, then direct-path cancellation (ECA, two-sided
taps) of the chosen receiver using (a) the other receiver and (b) the reconstructed reference.
"""

import argparse
from pathlib import Path

import numpy as np

from pluto_channelizer import atsc, bistatic, sigmf_io


def cancel(ref, surv, taps=96, pre=16, batch=None):
    res = bistatic.eca(np.roll(ref, -pre), surv, taps=taps, batch=batch)
    return 10 * np.log10(np.mean(np.abs(surv) ** 2) / np.mean(np.abs(res) ** 2))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run", type=Path)
    ap.add_argument("--rx", type=int, default=1, help="receiver to rebuild the reference from (0 or 1)")
    ap.add_argument("--channel", type=int, default=23, help="RF channel (US plan)")
    ap.add_argument("--offset", type=float, default=1.0, help="start, seconds into the capture")
    ap.add_argument("--seconds", type=float, default=0.5)
    ap.add_argument("--eca-ms", type=float, default=20.0, help="length of the cancellation test window")
    a = ap.parse_args()

    recs = [sigmf_io.read(a.run / f"rx{i}_ch000") for i in (0, 1)]
    fs, f0 = recs[0].sample_rate, recs[0].frequency
    i0, n = int(a.offset * fs), int(a.seconds * fs)
    xs = [r.samples[i0:i0 + n].astype(np.complex128) for r in recs]
    if len(xs[0]) < n // 2:
        raise SystemExit("capture too short for --offset/--seconds")
    expect = atsc.pilot_frequency(a.channel) - f0
    if abs(expect) > fs / 2 - 0.2e6 or abs(expect + 5.38e6) > fs / 2:
        print(f"warning: RF {a.channel} doesn't fit in {f0 / 1e6:.3f} MHz +- {fs / 2e6:g} MHz")
    x = xs[a.rx]
    pil = atsc.find_pilot(x, fs, expect)
    print(f"RF {a.channel}: pilot expected at {expect / 1e3:+.1f} kHz, found {pil / 1e3:+.3f} kHz "
          f"({pil - expect:+.1f} Hz off)")
    clean, info = atsc.reconstruct(x, fs, pil)
    print(f"RX{a.rx + 1}: clock {info['clock_ppm']:+.3f} ppm, timing residual {info['timing_resid_rms']:.3f} samples, "
          f"symbol EVM {info['evm_db']:.1f} dB, coherence(clean, RX{a.rx + 1}) {info['coherence']:.4f}")
    m = int(a.eca_ms * 1e-3 * fs)
    s = slice(len(x) // 2, len(x) // 2 + m)
    other = xs[1 - a.rx]
    print(f"direct-path cancellation of RX{a.rx + 1} over {a.eca_ms:g} ms (two-sided 96 taps):")
    print(f"  ref = RX{2 - a.rx} (other antenna)     {cancel(other[s], x[s]):5.1f} dB")
    print(f"  ref = reconstructed from RX{a.rx + 1}  {cancel(clean[s], x[s]):5.1f} dB")
    print(f"  ref = reconstructed, 1 ms batches     {cancel(clean[s], x[s], batch=int(1e-3 * fs)):5.1f} dB")
    print(f"also: cancellation of RX{2 - a.rx} with the reconstruction  {cancel(clean[s], other[s]):5.1f} dB")


if __name__ == "__main__":
    main()
