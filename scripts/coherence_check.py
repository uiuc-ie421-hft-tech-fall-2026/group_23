"""Why doesn't ECA cancel? Phase drift between RX1/RX2, and which ECA variant helps.

    uv run python scripts/coherence_check.py captures/first/run123 [--seconds 10]

Part 1 (whole capture): fits surv = g(t) * ref(t - lag) in 1 ms blocks and
reports how g, the complex gain between channels, behaves:
- a steady phase rotation means a frequency offset between channels (Hz);
- the main lines in g's spectrum (e.g. 120 Hz = mains-related modulation);
- the per-block coherence.
Part 2 (0.25 s): cancellation (dB removed from surv) for several ECA
variants: causal vs two-sided taps, batch length, swapped roles, and Doppler
taps for a slow drift.
"""

import argparse
from pathlib import Path

import numpy as np

from pluto_channelizer import bistatic


def best_lag(ref, surv, lags=64):
    n = len(ref)
    xc = np.fft.ifft(np.fft.fft(surv, 2 * n) * np.conj(np.fft.fft(ref, 2 * n)))
    xc = np.concatenate([xc[-lags:], xc[:lags + 1]])
    return int(np.argmax(np.abs(xc))) - lags


def cancel_db(surv, clean):
    return 10 * np.log10(np.mean(np.abs(surv) ** 2) / np.mean(np.abs(clean) ** 2))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run", type=Path)
    ap.add_argument("--seconds", type=float, default=10.0)
    ap.add_argument("--block-ms", type=float, default=1.0)
    a = ap.parse_args()
    ref, surv, fs, _ = bistatic.load_pair(a.run / "rx0_ch000", a.run / "rx1_ch000")
    n = min(len(ref), int(a.seconds * fs))
    ref, surv = ref[:n].astype(np.complex128), surv[:n].astype(np.complex128)

    lag = best_lag(ref[:int(0.5 * fs)], surv[:int(0.5 * fs)])
    r = np.roll(ref, lag)                       # align: r[t] = ref[t - lag]
    L = int(a.block_ms * 1e-3 * fs)
    nb = n // L
    R, S = r[:nb * L].reshape(nb, L), surv[:nb * L].reshape(nb, L)
    num = np.sum(S * np.conj(R), axis=1)
    g = num / np.sum(np.abs(R) ** 2, axis=1)
    coh = np.abs(num) / np.sqrt(np.sum(np.abs(R) ** 2, axis=1) * np.sum(np.abs(S) ** 2, axis=1))
    bfs = fs / L
    t = np.arange(nb) / bfs
    ph = np.unwrap(np.angle(g))
    slope, icpt = np.polyfit(t, ph, 1)
    resid = ph - (slope * t + icpt)
    print(f"{n / fs:.1f} s, lag {lag} samples, {nb} blocks of {a.block_ms:g} ms")
    print("\n1. complex gain g between channels (surv / ref):")
    print(f"   coherence per block: median {np.median(coh):.3f}  (5%..95%: {np.percentile(coh, 5):.3f}..{np.percentile(coh, 95):.3f})")
    print(f"   |g|: median {np.median(np.abs(g)):.3f}, variation {np.std(np.abs(g)) / np.mean(np.abs(g)) * 100:.1f}% rms")
    print(f"   phase: steady rotation {slope / (2 * np.pi):+.3f} Hz, residual wander {np.degrees(np.std(resid)):.1f} deg rms,"
          f" total change {np.degrees(ph[-1] - ph[0]):.0f} deg")
    G = np.abs(np.fft.fftshift(np.fft.fft((g - g.mean()) * np.hanning(nb)))) ** 2
    f = np.fft.fftshift(np.fft.fftfreq(nb, 1 / bfs))
    keep = np.abs(f) > 0.5
    top = np.argsort(G * keep)[::-1]
    lines, used = [], []
    for i in top:
        if all(abs(f[i] - u) > 2 for u in used):
            used.append(f[i])
            lines.append(f"{f[i]:+.1f} Hz ({10 * np.log10(G[i] / np.median(G[keep])):.0f} dB over median)")
        if len(lines) == 6:
            break
    print("   strongest lines in g's spectrum:", "; ".join(lines))
    for i in range(0, nb, max(1, nb // 10)):
        print(f"     t={t[i]:5.2f}s  |g|={abs(g[i]):.3f}  phase={np.degrees(ph[i]):8.1f} deg  coh={coh[i]:.3f}")

    m = int(0.25 * fs)
    r0, s0 = ref[:m], surv[:m]
    print("\n2. ECA cancellation on the first 0.25 s (dB removed; need 40+):")
    adv = 16

    def two_sided(x, y, taps, **kw):           # taps from -adv..taps-adv-1
        return bistatic.eca(np.roll(x, -adv), y, taps, **kw)

    variants = [
        ("causal 32 taps, one solve", lambda: bistatic.eca(r0, s0, 32)),
        ("causal 32 taps, 10 ms batches", lambda: bistatic.eca(r0, s0, 32, batch=int(0.01 * fs))),
        ("causal 32 taps, 1 ms batches", lambda: bistatic.eca(r0, s0, 32, batch=int(0.001 * fs))),
        ("two-sided -16..+47 taps", lambda: two_sided(r0, s0, 64)),
        ("two-sided, 10 ms batches", lambda: two_sided(r0, s0, 64, batch=int(0.01 * fs))),
        ("two-sided + Doppler taps +-3, +-6 Hz", lambda: two_sided(r0, s0, 32, doppler_bins=(-6, -3, 3, 6), fs=fs)),
        ("two-sided + Doppler taps +-120 Hz", lambda: two_sided(r0, s0, 32, doppler_bins=(-120, 120), fs=fs)),
    ]
    for name, fn in variants:
        print(f"   {name:40s} {cancel_db(s0, fn()):6.1f} dB")
    print(f"   {'swapped roles (RX2 ref), two-sided 64':40s} {cancel_db(r0, two_sided(s0, r0, 64)):6.1f} dB")
    # how much of surv is even explainable from ref, at any delay/filter, over 1 ms?
    print(f"   ceiling from coherence, 1 - |rho|^2 at median: {-10 * np.log10(max(1 - np.median(coh) ** 2, 1e-6)):.1f} dB")


if __name__ == "__main__":
    main()
