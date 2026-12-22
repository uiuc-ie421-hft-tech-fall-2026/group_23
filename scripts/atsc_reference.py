"""Build a clean ATSC reference from one receiver and test how well it cancels the direct path.

    uv run python scripts/atsc_reference.py <run_dir> [--rx 1] [--channel 23] [--seconds 0.5]

Needs a capture that covers the whole 6 MHz channel, e.g.
    pluto-radar-capture --lo 527 --rate 8 --bw 7 ...   (RF 23, pilot at 524.309 MHz)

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
    ap.add_argument("--method", choices=["adaptive", "block"], default="adaptive",
                    help="adaptive: field-sync trained, tracking FFE/DFE (C++); block: one static LS equalizer")
    a = ap.parse_args()

    have = {i: a.run / f"rx{i}_ch000" for i in (0, 1) if (a.run / f"rx{i}_ch000.sigmf-meta").exists()}
    if a.rx not in have:
        raise SystemExit(f"no rx{a.rx}_ch000 in {a.run} (have {sorted(have)})")
    recs = {i: sigmf_io.read(p) for i, p in have.items()}
    fs, f0 = recs[a.rx].sample_rate, recs[a.rx].frequency
    i0, n = int(a.offset * fs), int(a.seconds * fs)
    xs = {i: r.samples[i0:i0 + n].astype(np.complex128) for i, r in recs.items()}
    if len(xs[a.rx]) < n // 2:
        raise SystemExit("capture too short for --offset/--seconds")
    for i, r in recs.items():
        bad = [an for an in r.meta.get("annotations", []) if an.get("pluto:overflow_suspected")
               and an["core:sample_start"] < i0 + n and an["core:sample_start"] + an.get("core:sample_count", 0) > i0]
        if bad:
            print(f"warning: rx{i} has {len(bad)} suspected overflow(s) in this window; timing fit assumes no gaps")
    expect = atsc.pilot_frequency(a.channel) - f0
    lo_edge = expect - atsc.PILOT_FROM_EDGE
    if lo_edge < -fs / 2 or lo_edge + 6e6 > fs / 2:
        print(f"warning: RF {a.channel} ({lo_edge / 1e6:+.2f}..{(lo_edge + 6e6) / 1e6:+.2f} MHz) doesn't fit in "
              f"+-{fs / 2e6:g} MHz around {f0 / 1e6:.3f} MHz")
    x = xs[a.rx]
    prom, mirror = atsc.tone_prominence(x, fs, expect), atsc.tone_prominence(x, fs, -expect)
    print(f"pilot tone: {prom:.1f} dB over nearby at {expect / 1e3:+.1f} kHz, {mirror:.1f} dB at the mirror image")
    if mirror > prom + 10:
        print("spectrum looks inverted (pilot at the mirror image): conjugating I/Q")
        xs = {i: np.conj(v) for i, v in xs.items()}
        x = xs[a.rx]
    elif prom < 18:                              # noise alone reaches ~10 dB over a +-5 kHz search
        print("warning: no clear 8-VSB pilot. Is this channel ATSC 3.0? Try scripts/tv_standard.py")
    pil = atsc.find_pilot(x, fs, expect)
    print(f"RF {a.channel}: pilot expected at {expect / 1e3:+.1f} kHz, found {pil / 1e3:+.3f} kHz "
          f"({pil - expect:+.1f} Hz off)")
    m = int(a.eca_ms * 1e-3 * fs)
    s = slice(len(x) // 2, len(x) // 2 + m)
    if a.method == "adaptive":
        clean, info = atsc.reconstruct_adaptive(x, fs, pil)
        print(f"symbol timing from {info['timing_from']}"
              + (f"; field-sync line breaks {info['gap_after_s']:.3f} s into the window (dropped samples?), "
                 "only the part before is used" if info.get("gap_after_s") else ""))
        print(f"field syncs: {info['fields']} found, first at segment {info['field_sync_segment']} "
              f"(contrast {info['field_sync_contrast']:.1f}; < 6 means not really found); taps from {info['taps_from']}")
        print(f"decided {100 * info['decided_fraction']:.0f}% of segments ({100 * info['reverse_fraction']:.0f}% of those "
              f"from the time-reversed pass); the rest are left out of the reference")
        db = lambda m: 10 * np.log10(np.asarray(m) / 21.0)
        print(f"field-sync LS fit EVM: {np.median(db(info['train_mse'])):.1f} dB in-sample, "
              f"{np.median(db(info['cross_mse'])) if len(info['cross_mse']) else float('nan'):.1f} dB on the next field "
              f"(close together = static channel; worse than ~-18 means too noisy to decide)")
        fm = info["seg_mse_forward"][np.isfinite(info["seg_mse_forward"])]
        if len(fm):
            print(f"per-segment decision MSE, forward pass: 10/50/90% = {np.percentile(fm, 10):.3f} / "
                  f"{np.percentile(fm, 50):.3f} / {np.percentile(fm, 90):.3f} (locked < 0.2, lost ~0.33)")
        ok = np.flatnonzero(info["decided"])
        if len(ok):                                       # test window: the middle of the decided symbols
            st = int(info["t0"] + ok[len(ok) // 2] * info["T"])
            st = min(st, len(x) - m)
            s = slice(st, st + m)
    else:
        clean, info = atsc.reconstruct(x, fs, pil)
    if not np.all(np.isfinite(clean)) or not np.any(clean[s]):
        print(f"reconstruction is {'not finite' if not np.all(np.isfinite(clean)) else 'empty in the test window'}: "
              f"nothing to cancel with (EVM {info['evm_db']:.1f} dB)")
        return
    print(f"RX{a.rx + 1}: clock {info['clock_ppm']:+.3f} ppm, timing residual {info['timing_resid_rms']:.3f} samples, "
          f"symbol EVM {info['evm_db']:.1f} dB (lost lock reads about -18), coherence(clean, RX{a.rx + 1}) {info['coherence']:.4f}")
    # neighbouring channels in view aren't part of the reference, so measure in-channel only
    xc = atsc.channel_filter(x, fs, pil)
    print(f"direct-path cancellation of RX{a.rx + 1} (RF {a.channel} only) over {a.eca_ms:g} ms, two-sided 96 taps:")
    if 1 - a.rx in xs:
        other = atsc.channel_filter(xs[1 - a.rx], fs, pil)
        print(f"  ref = RX{2 - a.rx} (other antenna)     {cancel(other[s], xc[s]):5.1f} dB")
    print(f"  ref = reconstructed from RX{a.rx + 1}  {cancel(clean[s], xc[s]):5.1f} dB")
    print(f"  ref = reconstructed, 1 ms batches     {cancel(clean[s], xc[s], batch=int(1e-3 * fs)):5.1f} dB")
    if 1 - a.rx in xs:
        print(f"also: cancellation of RX{2 - a.rx} with the reconstruction  {cancel(clean[s], other[s]):5.1f} dB")


if __name__ == "__main__":
    main()
