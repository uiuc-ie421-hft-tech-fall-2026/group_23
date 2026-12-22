"""Text summary of a ref/surv capture, for when you can't see the plot.

Prints:
1. how alike the two channels are (direct-path correlation and lag);
2. the CAF detections after ECA, as a table;
3. the reference's own ambiguity (ref against itself, no ECA). Any peak
   there comes from the waveform's structure (pilot, syncs), not from a
   reflection.

    uv run python scripts/caf_summary.py captures/first/run123 [--cpi 0.5] [--offset 0]

With --regen fm|atsc the reference is rebuilt from the surveillance channel (one antenna is
enough; see fm.py / atsc.py) instead of read from rx0. FM input should be narrowed to one
station first (pluto-narrow); ATSC needs the whole channel in view (--channel N).
"""

import argparse
from pathlib import Path

import numpy as np

from pluto_channelizer import atsc, bistatic, fm, sigmf_io


def table(hits, n=12):
    print(f"   {'delay us':>9} {'range km':>9} {'Doppler Hz':>11} {'dB':>7}")
    for h in hits[:n]:
        print(f"   {h['delay_us']:9.2f} {h['bistatic_range_km']:9.2f} {h['doppler_hz']:11.2f} {h['power_db']:7.1f}")
    if not hits:
        print("   (none)")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run", type=Path, help="run directory with rx0_ch000 (ref) and rx1_ch000 (surv)")
    ap.add_argument("--cpi", type=float, default=0.5)
    ap.add_argument("--offset", type=float, default=0.0)
    ap.add_argument("--taps", type=int, default=32)
    ap.add_argument("--max-range-km", type=float, default=60.0)
    ap.add_argument("--max-doppler", type=float, default=400.0)
    ap.add_argument("--regen", choices=["fm", "atsc"], help="rebuild the reference from the surveillance channel")
    ap.add_argument("--surv-rx", type=int, default=1)
    ap.add_argument("--channel", type=int, default=23, help="RF channel for --regen atsc")
    a = ap.parse_args()

    if a.regen:
        r = sigmf_io.read(a.run / f"rx{a.surv_rx}_ch000")
        fs, info = r.sample_rate, {"frequency": r.frequency}
        s0, n = int(a.offset * fs), int(a.cpi * fs)
        surv = r.samples[s0:s0 + n].astype(np.complex128)
        if a.regen == "fm":
            ref, ri = fm.regenerate(surv, fs)
            print(f"regenerated FM reference: echo/direct per pass {[round(p, 1) for p in ri['passes']]} dB")
        else:
            pil = atsc.find_pilot(surv, fs, atsc.pilot_frequency(a.channel) - r.frequency)
            ref, ri = atsc.reconstruct(surv, fs, pil)
            surv = atsc.channel_filter(surv, fs, pil)
            print(f"reconstructed ATSC reference: EVM {ri['evm_db']:.1f} dB, clock {ri['clock_ppm']:+.2f} ppm")
        # the rebuilt copy is aligned to the direct path; give ECA a few taps before it
        a.taps = max(a.taps, 8)
    else:
        ref, surv, fs, info = bistatic.load_pair(a.run / "rx0_ch000", a.run / "rx1_ch000")
        s0, n = int(a.offset * fs), int(a.cpi * fs)
        ref, surv = ref[s0:s0 + n], surv[s0:s0 + n]
    print(f"{n / fs:.2f} s at {fs / 1e6:g} MS/s, centre {info['frequency'] / 1e6 if info['frequency'] else '?'} MHz")

    # 1. direct path between channels
    lags = 64
    X = np.fft.fft(surv, 2 * n)
    Y = np.fft.fft(ref, 2 * n)
    xc = np.fft.ifft(X * np.conj(Y))
    xc = np.concatenate([xc[-lags:], xc[:lags + 1]]) / (np.linalg.norm(ref) * np.linalg.norm(surv))
    k = int(np.argmax(np.abs(xc)))
    print(f"\n1. ref/surv correlation peak |rho| = {abs(xc[k]):.3f} at lag {k - lags} samples "
          f"({(k - lags) / fs * 1e6:.2f} us), phase {np.degrees(np.angle(xc[k])):.0f} deg")
    print("   (near 1 at lag ~0: both antennas see the same direct signal, channels coherent)")

    max_delay = int(a.max_range_km * 1e3 / bistatic.C * fs)
    pre = 4 if a.regen else 0
    clean = bistatic.eca(np.roll(ref, -pre), surv, a.taps + pre)
    sup = 10 * np.log10(np.mean(np.abs(surv) ** 2) / np.mean(np.abs(clean) ** 2))
    c = bistatic.caf(ref, clean, fs, max_delay, a.max_doppler)
    print(f"\n2. after ECA ({a.taps} taps, removed {sup:.1f} dB): CAF detections, strongest first")
    table(bistatic.detections(c))
    moving = [h for h in bistatic.detections(c) if abs(h["doppler_hz"]) > 3 * fs / n]
    print(f"   moving (|Doppler| > {3 * fs / n:.0f} Hz): {len(moving)}")
    table(moving, 8)

    s = bistatic.caf(ref, ref, fs, max_delay, a.max_doppler)
    hs = [h for h in bistatic.detections(s) if h["delay_us"] > 2e6 / fs]
    print("\n3. reference self-ambiguity (waveform structure), excluding zero delay")
    table(hs, 8)


if __name__ == "__main__":
    main()
