"""Why does 8-VSB demodulation fail on a real capture? Compact diagnostics.

    uv run python scripts/atsc_debug.py <run_dir> [--rx 1] [--channel 23] [--offset 1.0] [--seconds 0.2]
"""

import argparse
from pathlib import Path

import numpy as np
from scipy import signal

from pluto_channelizer import atsc, sigmf_io


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run", type=Path)
    ap.add_argument("--rx", type=int, default=1)
    ap.add_argument("--channel", type=int, default=23)
    ap.add_argument("--offset", type=float, default=1.0)
    ap.add_argument("--seconds", type=float, default=0.2)
    a = ap.parse_args()
    r = sigmf_io.read(a.run / f"rx{a.rx}_ch000")
    fs, f0 = r.sample_rate, r.frequency
    x = r.samples[int(a.offset * fs):int((a.offset + a.seconds) * fs)].astype(np.complex128)
    pil = atsc.find_pilot(x, fs, atsc.pilot_frequency(a.channel) - f0)

    # 1. spectrum, 0.5 MHz rows, relative to the strongest row
    f, p = signal.welch(x, fs, nperseg=4096, return_onesided=False)
    f, p = np.fft.fftshift(f), np.fft.fftshift(p)
    edges = np.arange(-fs / 2, fs / 2 + 1, 0.5e6)
    rows = [10 * np.log10(np.mean(p[(f >= lo) & (f < hi)])) for lo, hi in zip(edges[:-1], edges[1:])]
    top = max(rows)
    lo_edge = pil - atsc.PILOT_FROM_EDGE
    print("1. spectrum (dB rel. max), MHz from centre; | marks RF %d edges" % a.channel)
    print("   " + " ".join(f"{(lo + 0.25e6) / 1e6:+.1f}{'|' if abs(lo - lo_edge) < 0.25e6 or abs(lo - lo_edge - 6e6) < 0.25e6 else ':'}{v - top:4.0f}"
                       for lo, v in zip(edges[:-1], rows)))

    # 2. real-part matched-filter stream and sync correlation
    xc = atsc.channel_filter(x, fs, pil)
    k = int(np.ceil(2.5 * atsc.RS / fs))
    slow = atsc.slow_phase(xc, fs, pil)
    dphi = np.unwrap(np.angle(slow))
    print(f"2. pilot {pil:+.1f} Hz; residual pilot phase drift over {a.seconds:g} s: {np.degrees(dphi[-1] - dphi[0]):+.1f} deg, "
          f"wander {np.degrees(np.std(dphi - np.polyval(np.polyfit(np.arange(len(dphi)), dphi, 1), np.arange(len(dphi))))):.1f} deg rms")
    above = np.mean(p[(f > pil + 0.2e6) & (f < pil + 1.5e6)])
    below = np.mean(p[(f < pil - 0.05e6) & (f > max(pil - 1.0e6, -fs / 2))])
    print(f"   power just above the pilot vs just below: {10 * np.log10(above / below):+.1f} dB (8-VSB: data is above)")
    for label in ("as captured",):
        y, pp = xc, pil
        s2 = atsc.slow_phase(y, fs, pp)
        aa = atsc._baseband_real(y, fs, pp, s2, k)
        sps = fs * k / atsc.RS
        corr, c0 = atsc._sync_corr(aa, sps)
        per = atsc.SEG * sps
        L = int(per)
        nseg = int(len(corr) // per) - 1
        fold = np.zeros(L)
        for i in range(nseg):
            st = int(round(i * per))
            fold += corr[st:st + L]
        pk = int(np.argmax(fold))
        contrast = (fold[pk] - np.median(fold)) / (np.std(fold) + 1e-12)
        print(f"   {label}: sync fold over {nseg} segments: peak {contrast:.1f} sigma above the rest at {pk} (of {L})")
    # 3. timing per chunk
    aa = atsc._baseband_real(xc, fs, pil, slow, k)
    sps = fs * k / atsc.RS
    t0, T, res = atsc.symbol_timing(aa, sps)
    print(f"3. timing fit: T/sps-1 = {(T / sps - 1) * 1e6:+.2f} ppm, residuals per chunk (samples at x{k}):")
    print("   " + " ".join(f"{v:+.1f}" for v in res[:40]))
    # 4. soft symbol histogram
    soft, dec, info = atsc.demodulate(x, fs, pil)
    h, e = np.histogram(soft, bins=32, range=(-10, 10))
    print(f"4. EVM {info['evm_db']:.1f} dB; soft symbols -10..+10 (8-VSB should peak at -7,-5,...,+7):")
    print("   " + " ".join(f"{c * 100 // max(h.max(), 1):d}" for c in h))
    w = info["eq"]
    post = len(w) - 33
    e_ = np.abs(w) ** 2
    big = np.argsort(e_)[::-1][:6]
    print("   biggest equalizer taps (symbols rel. main, dB): " + ", ".join(f"{i - post:+d}:{10 * np.log10(e_[i] / e_.max()):.0f}" for i in big))


if __name__ == "__main__":
    main()
