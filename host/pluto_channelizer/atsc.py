"""ATSC 1.0 (8-VSB) demodulation and reference reconstruction for passive radar.

Idea: the surveillance channel's direct path is a known digital signal. We
demodulate it to symbols, re-modulate them cleanly, and use the result as
the reference, so a separate reference antenna isn't needed.

8-VSB facts (ATSC A/53):
- Symbol rate Rs = 4.5 MHz * 684/286 = 10.762238 MS/s. Symbols are real
  8-level {-7,-5,-3,-1,1,3,5,7}, plus a DC offset of +1.25 that makes the
  pilot tone.
- Data segment = 832 symbols: 4-symbol segment sync (+5, -5, -5, +5) then
  828 data symbols. 313 segments make a field; the first is the field sync.
- The spectrum is the upper sideband of the real symbol stream, root-raised-
  cosine shaped (roll-off 0.1152). The pilot sits 309.44 kHz above the
  6 MHz channel's lower edge.

Complex-baseband model used here. With the pilot moved to 0 Hz, the signal
is the analytic (upper-sideband) version of the real pulse-shaped symbol
stream a(t):  x(t) = a(t) + j*H{a}(t). So Re{x} recovers a(t). Here
a(t) = sum_k s_k p(t - kT) with p a raised-cosine-shaped pulse of
bandwidth Rs/2.
"""

from __future__ import annotations

import numpy as np
from scipy import linalg, signal

RS = 4.5e6 * 684 / 286            # 10.762238 MS/s
SEG = 832
SYNC = np.array([5.0, -5.0, -5.0, 5.0])
LEVELS = np.array([-7.0, -5.0, -3.0, -1.0, 1.0, 3.0, 5.0, 7.0])
PILOT_DC = 1.25
ROLLOFF = 0.1152
PILOT_FROM_EDGE = 309_440.6       # Hz above the channel's lower edge


def pilot_frequency(channel: int) -> float:
    """UHF/VHF RF channel number -> pilot frequency (Hz), US channel plan."""
    lower = 470e6 + 6e6 * (channel - 14) if channel >= 14 else 174e6 + 6e6 * (channel - 7)
    return lower + PILOT_FROM_EDGE


def rrc(sps: float, span: int = 16, beta: float = ROLLOFF) -> np.ndarray:
    """Root-raised-cosine taps at sps samples per symbol (unit energy)."""
    n = int(round(span * sps))
    t = np.arange(-n, n + 1) / sps
    h = np.empty_like(t)
    for i, ti in enumerate(t):
        if abs(ti) < 1e-12:
            h[i] = 1 + beta * (4 / np.pi - 1)
        elif abs(abs(ti) - 1 / (4 * beta)) < 1e-9:
            h[i] = beta / np.sqrt(2) * ((1 + 2 / np.pi) * np.sin(np.pi / (4 * beta))
                                        + (1 - 2 / np.pi) * np.cos(np.pi / (4 * beta)))
        else:
            h[i] = (np.sin(np.pi * ti * (1 - beta)) + 4 * beta * ti * np.cos(np.pi * ti * (1 + beta))) / (
                np.pi * ti * (1 - (4 * beta * ti) ** 2))
    return h / np.sqrt(np.sum(h ** 2))


def symbol_stream(n_segments: int, rng: np.random.Generator) -> np.ndarray:
    """Real 8-VSB symbols: segment syncs + random 8-level data (no field sync, no FEC)."""
    seg = np.empty((n_segments, SEG))
    seg[:, :4] = SYNC
    seg[:, 4:] = rng.choice(LEVELS, size=(n_segments, SEG - 4))
    return seg.ravel()


OS = 4                       # oversampling of the internal symbol-rate grid


def _vsb_grid(symbols: np.ndarray) -> np.ndarray:
    """Complex baseband at OS samples/symbol, pilot at 0 Hz, upper sideband only (0..Rs/2)."""
    up = np.zeros(len(symbols) * OS)
    up[::OS] = symbols + PILOT_DC
    a = signal.fftconvolve(up, rrc(OS) * np.sqrt(OS), mode="same")
    return signal.hilbert(a)


def _cubic(x: np.ndarray, pos: np.ndarray) -> np.ndarray:
    """4-point Lagrange interpolation of x at fractional positions pos (0 outside)."""
    i = np.floor(pos).astype(np.int64)
    f = pos - i
    out = np.zeros(len(pos), dtype=x.dtype)
    ok = (i >= 1) & (i < len(x) - 2)
    i, f = i[ok], f[ok]
    xm, x0, x1, x2 = x[i - 1], x[i], x[i + 1], x[i + 2]
    out[ok] = (-f * (f - 1) * (f - 2) / 6 * xm + (f + 1) * (f - 1) * (f - 2) / 2 * x0
               - (f + 1) * f * (f - 2) / 2 * x1 + (f + 1) * f * (f - 1) / 6 * x2)
    return out


def modulate(symbols: np.ndarray, fs: float, n_out: int, t0: float = 0.0, T: float | None = None,
             pilot_offset_hz: float = 0.0) -> np.ndarray:
    """Symbols -> complex baseband at fs. Symbol j is centred at sample t0 + j*T (T default fs/Rs).

    The pilot lands at pilot_offset_hz. The output is band-limited to the 6 MHz channel, so any fs
    above ~6 MS/s works.
    """
    T = T or fs / RS
    g = _vsb_grid(symbols)
    g = g * np.exp(2j * np.pi * (-RS / 4) * np.arange(len(g)) / (OS * RS))     # centre: 0..Rs/2 -> +-Rs/4
    pos = (np.arange(n_out) - t0) / T * OS                                    # grid index of each output sample
    y = _cubic(g, pos)
    t = np.arange(n_out) / fs
    # undo the grid's -Rs/4 centring (scaled by the actual symbol spacing) and place the pilot
    shift = RS / 4 * fs / (T * RS)
    return y * np.exp(2j * np.pi * (pilot_offset_hz + shift) * t)


def channel_capture(n_segments: int, fs: float, pilot_offset_hz: float, seed: int = 0, snr_db: float = 30.0,
                    echoes: tuple[tuple[float, float, float], ...] = (), phase: float = 0.3,
                    t0: float = 3.37, clock_ppm: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
    """Synthetic capture: (x, symbols). echoes: (delay_s, doppler_hz, amplitude)."""
    rng = np.random.default_rng(seed)
    sym = symbol_stream(n_segments, rng)
    T = fs / RS * (1 + clock_ppm * 1e-6)
    n = int(len(sym) * T)
    y = modulate(sym, fs, n, t0, T, pilot_offset_hz) * np.exp(1j * phase)
    t = np.arange(n) / fs
    x = y.copy()
    for d, fd, amp in echoes:
        x += amp * modulate(sym, fs, n, t0 + d * fs, T, pilot_offset_hz) * np.exp(1j * phase) * np.exp(2j * np.pi * fd * t)
    p = np.mean(np.abs(y) ** 2)
    x += np.sqrt(p / 10 ** (snr_db / 10) / 2) * (rng.normal(size=n) + 1j * rng.normal(size=n))
    return x, sym


# ---------------------------------------------------------------- receiver

def find_pilot(x: np.ndarray, fs: float, expect_hz: float, search_hz: float = 50e3) -> float:
    """Pilot frequency offset in the capture (Hz), searched within +-search_hz of expect_hz."""
    n = 1 << int(np.floor(np.log2(min(len(x), int(fs)))))
    X = np.abs(np.fft.fft(x[:n] * np.hanning(n))) ** 2
    f = np.fft.fftfreq(n, 1 / fs)
    m = np.abs(f - expect_hz) < search_hz
    i = np.flatnonzero(m)[np.argmax(X[m])]
    a, b, c = (np.log(X[(i + k) % n] + 1e-30) for k in (-1, 0, 1))
    return float(f[i] + 0.5 * (a - c) / (a - 2 * b + c) * fs / n)


def slow_phase(x: np.ndarray, fs: float, pilot_hz: float, track_bw: float = 100.0) -> np.ndarray:
    """Unit phasor of the pilot's residual phase, after removing the tone at pilot_hz."""
    t = np.arange(len(x)) / fs
    y = x * np.exp(-2j * np.pi * pilot_hz * t)
    ntap = int(fs / track_bw) | 1
    p = signal.fftconvolve(y, np.ones(ntap) / ntap, mode="same")
    return p / np.maximum(np.abs(p), 1e-12)


def _baseband_real(x: np.ndarray, fs: float, pilot_hz: float, slow: np.ndarray, k: int) -> np.ndarray:
    """Upsample by k (so the 6 MHz channel fits once the pilot is at 0), mix the pilot to 0 Hz,
    take Re{} (the real VSB symbol stream) and matched-filter."""
    xk = signal.resample_poly(x, k, 1)
    n = np.arange(len(xk))
    sk = np.interp(n / k, np.arange(len(slow)), slow.real) + 1j * np.interp(n / k, np.arange(len(slow)), slow.imag)
    y = xk * np.exp(-2j * np.pi * pilot_hz * n / (fs * k)) * np.conj(sk)
    return signal.fftconvolve(y.real, rrc(fs * k / RS), mode="same")


def _sync_corr(a: np.ndarray, sps: float) -> tuple[np.ndarray, float]:
    """Correlation of a with the matched-filtered segment-sync pulse; corr[i] peaks where a sync's
    first symbol sits at sample i + c0. Returns (corr, c0)."""
    tpl_sym = np.zeros(40)
    tpl_sym[18:22] = SYNC
    tpl = signal.fftconvolve(np.real(_vsb_grid(tpl_sym)), rrc(OS) * np.sqrt(OS), mode="same")
    tpl = signal.resample(tpl, int(round(len(tpl) * sps / OS)))
    corr = signal.fftconvolve(a, tpl[::-1], mode="full")[len(tpl) - 1:]
    return corr, 18 * sps


def _fold_peak(corr: np.ndarray, start: float, per: float, nseg: int, guess: float | None, win: float) -> float | None:
    """Sum corr over nseg periods (fractional period, linear interp) and return the peak offset."""
    L = int(np.ceil(per)) + 8
    off = np.arange(L, dtype=float)
    acc = np.zeros(L)
    idx = np.arange(len(corr))
    for k in range(nseg):
        p = start + k * per + off
        if p[-1] >= len(corr) - 1:
            break
        acc += np.interp(p, idx, corr)
    if guess is not None:                               # restrict to the tracked window
        m = np.abs(((off - guess + per / 2) % per) - per / 2) <= win
        acc = np.where(m, acc, -np.inf)
    else:
        acc = acc[:int(np.ceil(per))]
    i = int(np.argmax(acc))
    if 0 < i < len(acc) - 1 and np.isfinite(acc[i - 1]) and np.isfinite(acc[i + 1]):
        y0, y1, y2 = acc[i - 1], acc[i], acc[i + 1]
        den = y0 - 2 * y1 + y2
        return i + (0.5 * (y0 - y2) / den if den < 0 else 0.0)
    return float(i)


def symbol_timing(a: np.ndarray, sps: float, chunk: int = 32) -> tuple[float, float, np.ndarray]:
    """Segment-sync timing: fold the sync correlation over chunks of `chunk` segments, track the
    peak from chunk to chunk, fit position = t0 + j*T. Returns (t0, T, residuals) in samples of a."""
    corr, c0 = _sync_corr(a, sps)
    per = SEG * sps
    nseg = int(len(a) // per) - 1
    pk0 = _fold_peak(corr, 0.0, per, min(nseg, chunk), None, 0)
    ks, pos = [], []
    guess = pk0
    for c in range(0, nseg - chunk // 2, chunk):
        n = min(chunk, nseg - c)
        st = c * per
        pk = _fold_peak(corr, st, per, n, guess, 3.0)
        if pk is None:
            continue
        # the fold sums segments c..c+n-1, so the peak is the average position: centre of the chunk
        ks.append(c + (n - 1) / 2)
        pos.append(st + pk + (n - 1) / 2 * per)
        guess = pk
    ks, pos = np.array(ks), np.array(pos)
    A = np.stack([np.ones(len(ks)), ks * SEG], 1)
    coef, *_ = np.linalg.lstsq(A, pos, rcond=None)
    r = pos - A @ coef
    return float(coef[0] + c0), float(coef[1]), r


def _fir_matrix(s: np.ndarray, pre: int, post: int) -> np.ndarray:
    """Row n = s[n-post .. n+pre] (taps reach pre symbols ahead and post symbols behind)."""
    sp = np.concatenate([np.zeros(post), s, np.zeros(pre)])
    return np.lib.stride_tricks.sliding_window_view(sp, pre + post + 1)


def demodulate(x: np.ndarray, fs: float, pilot_hz: float, pre: int = 32, post: int = 320, iters: int = 4,
               max_rows: int = 300_000):
    """Capture -> (equalized soft symbols, decisions, info).

    info['t0'], info['T']: symbol j (j = 0 is the first segment sync found) is centred at
    capture sample t0 + j*T.
    """
    k = int(np.ceil(2.5 * RS / fs))
    x = channel_filter(x, fs, pilot_hz)                         # neighbours below the pilot would fold in at Re{}
    slow = slow_phase(x, fs, pilot_hz)
    a = _baseband_real(x, fs, pilot_hz, slow, k)
    sps = fs * k / RS
    t0k, Tk, r = symbol_timing(a, sps)
    nsym = int((len(a) - t0k - 4 * sps) // Tk)
    j = np.arange(nsym)
    s = _cubic(a, t0k + j * Tk)
    iseg = j % SEG
    sync = iseg < 4
    ref = SYNC[iseg[sync]] + PILOT_DC
    g = np.dot(s[sync], ref) / np.dot(ref, ref)
    s = s / g - PILOT_DC
    M = _fir_matrix(s, pre, post)
    ntaps = pre + post + 1
    target = np.where(sync, SYNC[np.minimum(iseg, 3)], 0.0)
    rows = sync.copy()
    w = np.zeros(ntaps)
    w[post] = 1.0
    N = len(s)
    rac = signal.fftconvolve(s, s[::-1])[N - 1:N - 1 + ntaps]     # autocorrelation, lags 0..ntaps-1
    rac[0] *= 1.0001                                               # tiny diagonal load
    for it in range(iters + 1):
        z = M @ w
        dec = LEVELS[np.argmin(np.abs(z[:, None] - LEVELS[None, :]), axis=1)]
        dec[sync] = SYNC[iseg[sync]]
        if it == iters:
            break
        if it == 0:                                               # train on the known segment syncs
            w, *_ = np.linalg.lstsq(M[rows], target[rows], rcond=None)
        else:                                                     # decision-directed Wiener solution
            cc = signal.fftconvolve(s, dec[::-1])
            p = cc[N - 1 - post:N + pre]
            w = linalg.solve_toeplitz(rac, p)
    evm = float(10 * np.log10(np.mean((z - dec) ** 2) / np.mean(LEVELS ** 2)))
    return z, dec, {"t0": t0k / k, "T": Tk / k, "gain": g, "slow_phase": slow, "k": k, "eq": w,
                    "timing_resid_rms": float(np.sqrt(np.mean(r ** 2)) / k),
                    "clock_ppm": float((Tk / sps - 1) * 1e6), "evm_db": evm, "chunks": int(len(r))}


def reconstruct(x: np.ndarray, fs: float, pilot_hz: float, phase_bw: float = 100.0, **kw) -> tuple[np.ndarray, dict]:
    """Clean re-modulated copy of the transmitted signal, aligned and scaled to x's direct path."""
    _, dec, info = demodulate(x, fs, pilot_hz, **kw)
    c = modulate(dec, fs, len(x), info["t0"], info["T"], pilot_hz)
    # decision-directed phase: track x against the clean copy using the whole signal's power
    # (the pilot alone carries ~7% of it, so its phase estimate is the noisier one)
    ntap = int(fs / phase_bw) | 1
    p = signal.fftconvolve(x * np.conj(c), np.ones(ntap) / ntap, mode="same")
    c = c * p / np.maximum(np.abs(p), 1e-12)
    gain = np.vdot(c, x) / np.vdot(c, c)
    info["match_gain"] = complex(gain)
    info["coherence"] = float(abs(np.vdot(c, x)) / (np.linalg.norm(c) * np.linalg.norm(x)))
    return gain * c, info


# ---------------------------------------------------------------- what is on the channel?

OFDM_FS = 6.912e6                       # ATSC 3.0 baseband sample rate for 6 MHz channels (bsr index 2)
OFDM_FFT = (8192, 16384, 32768)


def channel_filter(x: np.ndarray, fs: float, pilot_hz: float, numtaps: int = 255) -> np.ndarray:
    """Keep only the 6 MHz channel whose pilot is at pilot_hz (removes neighbouring channels)."""
    centre = pilot_hz - PILOT_FROM_EDGE + 3e6
    h = signal.firwin(numtaps, 2.95e6, fs=fs) * np.exp(2j * np.pi * centre * np.arange(numtaps) / fs)
    return signal.fftconvolve(x, h, mode="same")


def tone_prominence(x: np.ndarray, fs: float, f_hz: float, span_hz: float = 50e3, nfft: int = 1 << 20,
                    search_hz: float = 5e3) -> float:
    """dB of the strongest FFT bin within +-search_hz of f_hz over the median bin within +-span_hz.

    search_hz covers board clock error plus the station's own offset (a few kHz at UHF)."""
    n = min(nfft, len(x))
    X = np.abs(np.fft.fft(x[:n] * np.hanning(n))) ** 2
    f = np.fft.fftfreq(n, 1 / fs)
    near = np.abs(f - f_hz) < search_hz
    around = np.abs(f - f_hz) < span_hz
    if not near.any():
        return float("nan")
    return float(10 * np.log10(X[near].max() / np.median(X[around])))


def _lag_corr(x: np.ndarray, lag: float) -> float:
    """max |normalised autocorrelation| over the integer lags next to a fractional lag."""
    p = np.mean(np.abs(x) ** 2)
    best = 0.0
    for L in range(int(np.floor(lag)) - 1, int(np.ceil(lag)) + 2):
        if 0 < L < len(x):
            best = max(best, abs(np.mean(x[L:] * np.conj(x[:-L]))) / p)
    return best


def notch_tone(x: np.ndarray, fs: float, f_hz: float, width_hz: float = 2e3) -> np.ndarray:
    """Remove a narrow tone (e.g. the 8-VSB pilot) around f_hz."""
    t = np.arange(len(x)) / fs
    y = x * np.exp(-2j * np.pi * f_hz * t)
    ntap = int(fs / width_hz) | 1
    y = y - signal.fftconvolve(y, np.ones(ntap) / ntap, mode="same")
    return y * np.exp(2j * np.pi * f_hz * t)


def standard_signature(x: np.ndarray, fs: float, max_samples: int = 4_000_000, tones_hz: tuple = ()) -> dict:
    """Evidence for ATSC 1.0 vs 3.0, from time structure (works on a partial-band capture).

    8-VSB: segment syncs repeat every 832 symbols (77.3 us) -> autocorrelation peaks at
    multiples of it (vsb_score: mean ratio over the first six).
    ATSC 3.0 OFDM: the cyclic prefix copies the symbol tail -> peak at the FFT length
    (8K/16K/32K at 6.912 MHz = 1.19/2.37/4.74 ms). Ratios are over the median at
    unrelated lags (~1 = nothing).
    """
    x = x[:max_samples] - np.mean(x[:max_samples])
    for f in tones_hz:                                # a steady tone correlates at every lag; drop it
        x = notch_tone(x, fs, f)
    vsb_lags = [m * SEG * fs / RS for m in range(1, 7)]
    ofdm_lags = [n / OFDM_FS * fs for n in OFDM_FFT]
    rng = np.random.default_rng(0)
    base_lags = rng.uniform(50, max(ofdm_lags) * 1.1, 60)
    base_lags = [L for L in base_lags if min(abs(L - v) for v in vsb_lags + ofdm_lags) > 10]
    base = float(np.median([_lag_corr(x, L) for L in base_lags]))
    vsb = [_lag_corr(x, L) / base for L in vsb_lags]
    ofdm = {n: _lag_corr(x, L) / base for n, L in zip(OFDM_FFT, ofdm_lags)}
    vsb_score = float(np.mean(vsb))                   # ~1.1 for noise; every sync repeat adds evidence
    ofdm_score = float(max(ofdm.values()))
    return {"vsb_score": vsb_score, "vsb_ratios": [float(v) for v in vsb],
            "ofdm_ratios": {int(k): float(v) for k, v in ofdm.items()}, "ofdm_score": ofdm_score, "baseline": base,
            "verdict": ("ATSC 3.0 (OFDM)" if ofdm_score > 6 and ofdm_score > 2 * vsb_score
                        else "ATSC 1.0 (8-VSB)" if vsb_score > 2.5 else "unclear")}
