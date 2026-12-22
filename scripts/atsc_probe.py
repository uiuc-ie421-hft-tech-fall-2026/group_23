"""Sound the ATSC channel with the field syncs: multipath, its change over time, and the clock.

    uv run python scripts/atsc_probe.py <run_dir> [--rx 1] [--channel 23] [--seconds 0.5]

Matched-filters the capture against the 578 known field-sync symbols (every 24.2 ms). This needs
no symbol timing, so it works even when demodulation fails. Prints, per field: the peak's time
error against a straight-line clock fit and the strongest echoes (delay, level, phase). Echoes
whose level or phase changes from field to field are what the tracking equalizer has to follow.
"""

import argparse
from pathlib import Path

import numpy as np

from pluto_channelizer import atsc, sigmf_io


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run", type=Path)
    ap.add_argument("--rx", type=int, default=1)
    ap.add_argument("--channel", type=int, default=23)
    ap.add_argument("--offset", type=float, default=0.5)
    ap.add_argument("--seconds", type=float, default=0.5)
    ap.add_argument("--save", type=Path, help="write positions/peaks/CIRs to this .npz")
    ap.add_argument("--fit", action="store_true", help="also: best linear-equalizer EVM on the field syncs vs size")
    a = ap.parse_args()
    rec = sigmf_io.read(a.run / f"rx{a.rx}_ch000")
    fs, f0 = rec.sample_rate, rec.frequency
    x = rec.samples[int(a.offset * fs):int((a.offset + a.seconds) * fs)].astype(np.complex128)
    expect = atsc.pilot_frequency(a.channel) - f0
    pil = atsc.find_pilot(x, fs, expect)
    p = atsc.field_sync_probe(x, fs, pil)
    print(f"pilot {pil / 1e3:+.3f} kHz; {p['fields']} field syncs, peak/median {p.get('contrast', 0):.1f} "
          f"(synthetic at 20 dB SNR ~15, no field syncs ~3; data sidelobes sit near -14 dB)")
    if p["fields"] < 3:
        return
    print(f"clock {p['clock_ppm']:+.3f} ppm vs nominal; field timing residual rms "
          f"{np.sqrt(np.mean(p['timing_resid'] ** 2)):.2f} samples")
    print("field  t(ms)  timing err  |peak| dB  echoes: delay us / dB / phase deg")
    ref = np.abs(p["peaks"]).max()
    for i in range(len(p["cir"])):
        taps = atsc.cir_taps(p["cir"][i], p["cir_lag_us"], fs)
        t = " ".join(f"{d:+6.2f}/{l:5.1f}/{ph:+4.0f}" for d, l, ph in taps[1:6])
        print(f"{i:5d} {p['positions'][i] / fs * 1e3:6.1f} {p['timing_resid'][i]:+9.2f}   "
              f"{20 * np.log10(abs(p['peaks'][i]) / ref):7.1f}   {t}")
    if a.fit:
        print("pooled LS equalizer on the field syncs (DFE fed the known symbols); holdout = alternate fields:")
        for nf, centre, nb, ef, eh in atsc.field_sync_fit(x, fs, pil):
            print(f"  FFE {nf:3d} taps at T/2 (decision delay {centre / 2:5.1f} sym), DFE {nb:3d}: "
                  f"EVM {ef:6.1f} dB fit, {eh:6.1f} dB holdout")
        print("  (8-VSB needs about -20 dB here for reliable decisions; flat & poor = noise-limited)")
    if a.save:
        np.savez(a.save, **{k: v for k, v in p.items() if isinstance(v, np.ndarray)}, fs=fs)


if __name__ == "__main__":
    main()
