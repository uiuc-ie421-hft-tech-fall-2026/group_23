"""FM broadcast: synthetic signals and reference regeneration for passive radar.

FM is constant-envelope, and its message (the MPX baseband) is much narrower than the
RF signal. So a clean copy of the transmitted signal can be rebuilt from a noisy,
multipath-corrupted receiver:

1. Optional CMA equalizer: blind FIR that restores a constant envelope, which removes
   most of the multipath (the echoes we want are 40+ dB down and barely affect it).
2. Demodulate (instantaneous frequency), low-pass to the MPX bandwidth (100 kHz keeps
   mono, 19 kHz pilot, stereo, RDS and the 67/92 kHz subcarriers).
3. Integrate back to phase, re-modulate at unit amplitude.
4. Track the slow phase against the received signal (the integration drifts) and match
   the gain.

Input is complex baseband centred on the station (e.g. pluto-narrow's 400 kS/s output).
"""

from __future__ import annotations

import numpy as np
from scipy import signal

DEVIATION = 75e3


def synth_mpx(n: int, fs: float, seed: int = 0) -> np.ndarray:
    """Stereo MPX normalised so |mpx| <~ 1: (L+R) + 19 kHz pilot + (L-R) on 38 kHz + RDS-like 57 kHz."""
    rng = np.random.default_rng(seed)
    t = np.arange(n) / fs
    b = signal.firwin(255, 15e3, fs=fs)

    def audio():
        a = signal.lfilter([1.0], [1, -0.95], rng.normal(size=n))      # pinkish
        a = signal.fftconvolve(a, b, mode="same")
        return a / (4 * np.std(a))

    L, Rr = audio(), audio()
    rds = signal.fftconvolve(np.repeat(rng.choice([-1.0, 1.0], n // 168 + 1), 168)[:n],
                             signal.firwin(255, 2.4e3, fs=fs), mode="same")
    return (0.45 * (L + Rr) + 0.1 * np.cos(2 * np.pi * 19e3 * t)
            + 0.45 * (L - Rr) * np.cos(2 * np.pi * 38e3 * t) + 0.04 * rds * np.cos(2 * np.pi * 57e3 * t))


def modulate(mpx: np.ndarray, fs: float, deviation: float = DEVIATION, phase0: float = 0.0) -> np.ndarray:
    return np.exp(1j * (phase0 + 2 * np.pi * deviation * np.cumsum(mpx) / fs))


def demodulate(x: np.ndarray, fs: float) -> np.ndarray:
    """Instantaneous frequency in Hz (same length as x; first sample repeats)."""
    d = np.angle(x[1:] * np.conj(x[:-1])) * fs / (2 * np.pi)
    return np.concatenate([d[:1], d])


def cma(x: np.ndarray, taps: int = 16, mu: float = 1e-3, train: int = 200_000, passes: int = 2) -> np.ndarray:
    """Blind constant-modulus FIR equalizer (trained on the first `train` samples, then applied)."""
    xs = x / np.sqrt(np.mean(np.abs(x) ** 2))
    w = np.zeros(taps, complex)
    w[taps // 4] = 1.0
    tr = xs[:train]
    for _ in range(passes):
        for n in range(taps, len(tr)):
            v = tr[n - taps + 1:n + 1][::-1]
            y = np.dot(w, v)
            e = y * (np.abs(y) ** 2 - 1.0)
            w -= mu * e * np.conj(v)
    y = signal.lfilter(w, [1.0], xs)
    return y, w


def _regen_once(x, fs, mpx_bw, phase_bw):
    f = demodulate(x, fs)
    f = signal.filtfilt(*signal.butter(6, mpx_bw, fs=fs), f)            # zero-phase: no added delay
    c = np.exp(1j * 2 * np.pi * np.cumsum(f) / fs)
    ntap = int(fs / phase_bw) | 1
    p = signal.fftconvolve(x * np.conj(c), np.ones(ntap) / ntap, mode="same")
    return c * p / np.maximum(np.abs(p), 1e-12)


def _delays(c, k):
    return np.roll(c, k) if k else c


def fit_channel(x, c, pre: int, post: int, n_fit: int = 200_000, ridge: float = 1e-3):
    """Ridge-LS taps h[k], k = -pre..post, with x[n] ~ sum_k h[k] c[n-k] (middle n_fit samples).

    FM leaves part of the band nearly empty, so plain LS is ill-conditioned; the ridge
    keeps the taps from spreading the direct path around.
    """
    m = len(x) // 2
    s = slice(max(m - n_fit // 2, post), min(m + n_fit // 2, len(x) - pre))
    ks = np.arange(-pre, post + 1)
    A = np.stack([_delays(c, k)[s] for k in ks], 1)
    G = A.conj().T @ A
    G += ridge * np.trace(G).real / len(ks) * np.eye(len(ks))
    h = np.linalg.solve(G, A.conj().T @ x[s])
    return ks, h


def frac_delay(c: np.ndarray, d: float) -> np.ndarray:
    """c delayed by d samples (FFT phase ramp, circular)."""
    f = np.fft.fftfreq(len(c))
    return np.fft.ifft(np.fft.fft(c) * np.exp(-2j * np.pi * f * d))


def regenerate(x: np.ndarray, fs: float, mpx_bw: float = 100e3, phase_bw: float = 200.0,
               iterations: int = 4, pre: int = 4, post: int = 40, equalize: bool = False,
               cma_taps: int = 16) -> tuple[np.ndarray, dict]:
    """Clean constant-envelope copy of the transmitted FM signal, matched to x's direct path.

    iterations: multipath subtraction passes. Each pass fits the channel x ~ h * c from the
    current copy c, subtracts every path but the strongest from x, and regenerates.
    post/pre: echo delays (samples) the fit covers; at 400 kS/s, 40 samples = 100 us = 30 km.
    """
    info = {}
    y = x
    if equalize:
        y, w = cma(x, taps=cma_taps)
        info["cma_taps"] = w
    c = _regen_once(y, fs, mpx_bw, phase_bw)
    info["passes"] = []
    for _ in range(iterations):
        ks, h = fit_channel(x, c, pre, post)
        model = sum(h[i] * _delays(c, k) for i, k in enumerate(ks))
        # direct path = the single best fractional-delay copy; everything else in the model is echo
        i = int(np.argmax(np.abs(h)))
        a0, a1, a2 = (np.abs(h[j]) if 0 <= j < len(h) else 0.0 for j in (i - 1, i, i + 1))
        den = a0 - 2 * a1 + a2
        d = ks[i] + (0.5 * (a0 - a2) / den if den < 0 else 0.0)
        cd = frac_delay(c, d)
        a = np.vdot(cd, model) / np.vdot(cd, cd)
        echo = model - a * cd
        info["passes"].append(float(10 * np.log10(np.mean(np.abs(echo) ** 2) / np.mean(np.abs(a * cd) ** 2) + 1e-30)))
        c = _regen_once(x - echo, fs, mpx_bw, phase_bw)
    env = np.abs(y)
    info["envelope_ripple_db"] = float(20 * np.log10(np.std(env) / np.mean(env) + 1e-12))
    g = np.vdot(c, x) / np.vdot(c, c)
    info["match_gain"] = complex(g)
    info["coherence"] = float(abs(np.vdot(c, x)) / (np.linalg.norm(c) * np.linalg.norm(x)))
    return g * c, info


def channel_capture(n: int, fs: float, snr_db: float = 30.0, echoes: tuple = (), seed: int = 0,
                    offset_hz: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
    """Synthetic received FM: (x, direct-path-only noiseless signal). echoes: (delay_s, doppler_hz, amp)."""
    rng = np.random.default_rng(seed + 1)
    s = modulate(synth_mpx(n, fs, seed), fs, phase0=0.7)
    t = np.arange(n) / fs
    s = s * np.exp(2j * np.pi * offset_hz * t)
    y = s.copy()
    for d, fd, a in echoes:
        k = d * fs
        idx = np.arange(n) - k
        e = np.interp(idx, np.arange(n), s.real, left=0, right=0) + 1j * np.interp(idx, np.arange(n), s.imag, left=0, right=0)
        y = y + a * e * np.exp(2j * np.pi * fd * t)
    noise = np.sqrt(10 ** (-snr_db / 10) / 2) * (rng.normal(size=n) + 1j * rng.normal(size=n))
    return y + noise, y
