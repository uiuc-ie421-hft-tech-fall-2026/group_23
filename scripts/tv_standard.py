"""Is a TV channel ATSC 1.0 (8-VSB, which atsc.py can rebuild) or ATSC 3.0 (OFDM)?

    uv run python scripts/tv_standard.py <run_dir> [--channel 23]

Works on any raw run, including the 2.4 MS/s first capture: it looks at time structure
(8-VSB segment sync every 77.3 us vs OFDM cyclic prefix), not at the whole spectrum. If the
pilot (309 kHz above the channel's lower edge) is in view it is checked too, along with
its mirror image (a sign of inverted I/Q).
"""

import argparse
from pathlib import Path

import numpy as np

from pluto_channelizer import atsc, sigmf_io


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run", type=Path)
    ap.add_argument("--channel", type=int, default=23)
    ap.add_argument("--offset", type=float, default=0.5, help="seconds into the capture")
    a = ap.parse_args()
    for p in sorted(a.run.glob("rx*_ch000.sigmf-meta")):
        r = sigmf_io.read(p.with_suffix(""))
        fs, f0 = r.sample_rate, r.frequency
        i0 = int(a.offset * fs)
        x = r.samples[i0:i0 + int(2 * fs)].astype(np.complex128)
        pil = atsc.pilot_frequency(a.channel) - f0
        lo_edge, hi_edge = pil - atsc.PILOT_FROM_EDGE, pil - atsc.PILOT_FROM_EDGE + 6e6
        view = (max(lo_edge, -fs / 2), min(hi_edge, fs / 2))
        print(f"{p.stem}: {f0 / 1e6:.3f} MHz +- {fs / 2e6:g}; RF {a.channel} spans {lo_edge / 1e6:+.2f}..{hi_edge / 1e6:+.2f} MHz,"
              f" {max(0, view[1] - view[0]) / 1e6:.2f} MHz of it in view")
        if view[1] <= view[0]:
            continue
        # keep only the in-view part of the channel
        from scipy import signal
        mid, half = (view[0] + view[1]) / 2, (view[1] - view[0]) / 2 * 0.95
        h = signal.firwin(255, half, fs=fs) * np.exp(2j * np.pi * mid * np.arange(255) / fs)
        y = signal.fftconvolve(x, h, mode="same")
        tones = ()
        if abs(pil) < fs / 2 - 60e3:
            tones = (atsc.find_pilot(y, fs, pil, search_hz=20e3),)
        sig = atsc.standard_signature(y, fs, tones_hz=tones)
        print(f"  8-VSB segment-sync lags (77 us x 1..6):  " + ", ".join(f"{v:.1f}x" for v in sig["vsb_ratios"])
              + f"  -> score {sig['vsb_score']:.1f} (noise ~1)")
        print(f"  OFDM cyclic-prefix lags (8K/16K/32K):    " + ", ".join(f"{v:.1f}x" for v in sig["ofdm_ratios"].values()))
        if abs(pil) < fs / 2 - 20e3:
            print(f"  pilot near {pil / 1e3:+.1f} kHz: {atsc.tone_prominence(x, fs, pil):.1f} dB over nearby"
                  + (f" (found at {tones[0] / 1e3:+.3f} kHz)" if tones else "") + ";"
                  f" mirror at {-pil / 1e3:+.1f} kHz: {atsc.tone_prominence(x, fs, -pil):.1f} dB")
        else:
            print("  pilot not in view")
        print(f"  verdict: {sig['verdict']}")


if __name__ == "__main__":
    main()
