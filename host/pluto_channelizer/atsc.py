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


def _lfsr(nbits: int, taps: tuple, init: list, n: int) -> np.ndarray:
    """Fibonacci LFSR, output = last stage. taps: polynomial exponents below the leading one."""
    st, out = list(init), []
    for _ in range(n):
        out.append(st[-1])
        fb = 0
        for t in taps:
            fb ^= st[nbits - 1 - t]
        st = [fb] + st[:-1]
    return np.array(out)


# A/53 field sync sequences, 1 -> +5, 0 -> -5. PN511: x^9+x^7+x^6+x^4+x^3+x+1, preload 010000000
# (starts 00000001 01111111 11001010 10101110, as in GNU Radio's table). PN63: x^6+x+1, preload 100111.
PN511 = 10.0 * _lfsr(9, (7, 6, 4, 3, 1, 0), [0, 1, 0, 0, 0, 0, 0, 0, 0], 511) - 5.0
PN63 = 10.0 * _lfsr(6, (1, 0), [1, 0, 0, 1, 1, 1], 63) - 5.0
FIELD = 313                                     # segments per field (1 field sync + 312 data)
FS_KNOWN = 4 + 511 + 63 * 3                     # known symbols at the start of a field sync segment


def field_sync_segment(even: bool, rng: np.random.Generator | None = None) -> np.ndarray:
    """One field sync segment. The middle PN63 is inverted in every other field. Symbols after
    the known 704 (VSB mode, reserved, precode) are filled with random +-5 here."""
    rng = rng or np.random.default_rng(0)
    tail = rng.choice([-5.0, 5.0], SEG - FS_KNOWN)
    return np.concatenate([SYNC, PN511, PN63, -PN63 if even else PN63, PN63, tail])


def symbol_stream(n_segments: int, rng: np.random.Generator, field_sync: bool = True,
                  first_field_sync: int = 37) -> np.ndarray:
    """Real 8-VSB symbols: segment syncs, random 8-level data and (optionally) a field sync every
    313 segments starting at segment first_field_sync (no FEC)."""
    seg = np.empty((n_segments, SEG))
    seg[:, :4] = SYNC
    seg[:, 4:] = rng.choice(LEVELS, size=(n_segments, SEG - 4))
    if field_sync:
        for f, i in enumerate(range(first_field_sync, n_segments, FIELD)):
            seg[i] = field_sync_segment(f % 2 == 1, rng)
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


# ---------------------------------------------------------------- adaptive receiver (time-varying multipath)

def _front_end(x: np.ndarray, fs: float, pilot_hz: float):
    """Channel filter, pilot to 0 Hz at k x fs, slow phase removed, RRC matched filter (complex)."""
    k = int(np.ceil(2.5 * RS / fs))
    x = channel_filter(x, fs, pilot_hz)
    slow = slow_phase(x, fs, pilot_hz)
    xk = signal.resample_poly(x, k, 1)
    n = np.arange(len(xk))
    sk = np.interp(n / k, np.arange(len(slow)), slow.real) + 1j * np.interp(n / k, np.arange(len(slow)), slow.imag)
    y = xk * np.exp(-2j * np.pi * pilot_hz * n / (fs * k)) * np.conj(sk)
    y = signal.fftconvolve(y, rrc(fs * k / RS), mode="same")
    return y, k, slow


def find_field_syncs(sr: np.ndarray) -> tuple[int, np.ndarray, float]:
    """Segment index of the first field sync, per-segment |PN511 correlation|, and its contrast.

    sr: symbol-rate complex stream with symbol 0 = a segment sync start."""
    nseg = len(sr) // SEG
    segs = sr[:nseg * SEG].reshape(nseg, SEG)
    c = np.abs(segs[:, 4:515] @ PN511) / (np.linalg.norm(PN511) * np.sqrt(np.mean(np.abs(sr) ** 2)) * np.sqrt(511))
    score = np.array([c[r::FIELD].mean() for r in range(min(FIELD, nseg))])
    r = int(np.argmax(score))
    others = np.delete(score, r)
    contrast = float((score[r] - others.mean()) / (others.std() + 1e-12))
    return r, c, contrast


def _windows(u: np.ndarray, j: np.ndarray, nf: int, centre: int) -> np.ndarray:
    idx = 2 * j[:, None] - centre + np.arange(nf)[None, :]
    ok = (idx >= 0) & (idx < len(u))
    return np.where(ok, u[np.clip(idx, 0, len(u) - 1)], 0)


def _ls_taps(u, known_val, j_rows, nf, centre, nb, nbi, ridge=1e-2):
    """Least-squares FFE (complex, T/2) + first nbi DFE taps from rows whose target and nbi past
    symbols are known."""
    V = _windows(u, j_rows, nf, centre)
    Dp = np.stack([known_val[j_rows - m] for m in range(1, nbi + 1)], 1)
    X = np.concatenate([V.real, -V.imag, -Dp], 1)
    G = X.T @ X
    G += ridge * np.trace(G) / len(G) * np.eye(len(G))
    sol = np.linalg.solve(G, X.T @ known_val[j_rows])
    wf = sol[:nf] + 1j * sol[nf:2 * nf]
    wb = np.zeros(nb)
    wb[:nbi] = sol[2 * nf:]
    return wf, wb


def _rows_mse(u, known_val, j_rows, wf, wb, nf, centre):
    V = _windows(u, j_rows, nf, centre)
    nb = len(wb)
    Dp = np.stack([known_val[j_rows - m] for m in range(1, nb + 1)], 1)
    z = (V @ wf).real - Dp @ wb
    return float(np.mean((known_val[j_rows] - z) ** 2))


def demodulate_adaptive(x: np.ndarray, fs: float, pilot_hz: float, nf: int = 128, centre: int = 100,
                        nb: int = 192, nbi: int = 128, mu_f: float = 1e-5, mu_b: float = 2e-6,
                        known_boost: float = 4.0, guard: float = 0.9, max_mse: float = 0.2,
                        genie: np.ndarray | None = None):
    """Like demodulate(), for time-varying multipath. Per field (24.2 ms): least-squares solve of a
    T/2-spaced complex FFE (nf taps, main at `centre`) + DFE (first nbi of nb taps) on the field
    sync's 704 known symbols; keep it or the LMS taps carried over from the previous field,
    whichever fits the field sync better; then per-symbol LMS (C++) to the next field sync.
    Symbols before the first field sync are not decided (info['first_symbol'])."""
    import ctypes
    from . import native

    y, k, slow = _front_end(x, fs, pilot_hz)
    sps = fs * k / RS
    ft = field_timing(x, fs, pilot_hz)
    if ft is not None:          # symbol grid from the field syncs (robust to strong near-equal echoes)
        t0k, Tk, r = ft["t0"] * k, ft["T"] * k, ft["resid"] * k
        nsym = min(int((len(y) - t0k - 4 * sps) // Tk), ft["fields"] * FIELD * SEG)
    else:                       # fall back to segment-sync folding
        t0k, Tk, r = symbol_timing(y.real, sps)
        nsym = int((len(y) - t0k - 4 * sps) // Tk)
    ntap = int(fs * k / 200) | 1
    y = y - signal.fftconvolve(y, np.ones(ntap) / ntap, mode="same")      # the pilot (slow DC)
    u = _cubic(y, t0k + np.arange(2 * nsym) * Tk / 2)
    u = u / np.sqrt(np.mean(np.abs(u) ** 2) / 21.0)
    f0, corr, contrast = find_field_syncs(u[0::2])
    if ft is not None:
        f0 = 0
    j = np.arange(nsym)
    iseg = j % SEG
    known = (iseg < 4).astype(np.uint8)
    kval = np.where(iseg < 4, SYNC[np.minimum(iseg, 3)], 0.0)
    fields = list(range(f0, nsym // SEG, FIELD))
    for fseg in fields:                                                   # field sync symbols, with the middle PN63's sign
        b = fseg * SEG
        sr = u[2 * b:2 * (b + SEG):2]
        c1, c2 = np.dot(sr[515:578], PN63), np.dot(sr[578:641], PN63)
        sgn = 1.0 if np.real(c2 * np.conj(c1)) >= 0 else -1.0
        kval[b:b + FS_KNOWN] = np.concatenate([SYNC, PN511, PN63, sgn * PN63, PN63])
        known[b:b + FS_KNOWN] = 1
    if genie is not None:                                                 # test only: every symbol known
        m = min(nsym, len(genie))
        kval[:m], known[:m] = genie[:m], 1
    starts = [fs_ * SEG for fs_ in fields]
    kw = dict(nf=nf, centre=centre, nb=nb, nbi=nbi, mu_f=mu_f, mu_b=mu_b, known_boost=known_boost, guard=guard)
    z_f, d_f, src_f = _equalize_pass(u, known, kval, starts, nsym, **kw)
    # diagnostics: LS fit on each field sync, and those taps on the next field's sync
    train, cross = [], []
    prev = None
    for b in starts:
        rows = np.arange(b + nbi, b + FS_KNOWN)
        wf_, wb_ = _ls_taps(u, kval, rows, nf, centre, nb, nbi)
        rows_full = np.arange(b + nb, b + FS_KNOWN)
        train.append(_rows_mse(u, kval, rows_full, wf_, wb_, nf, centre))
        if prev is not None:
            cross.append(_rows_mse(u, kval, rows_full, *prev, nf, centre))
        prev = (wf_, wb_)
    # time-reversed pass: symbol j <-> nsym-1-j, so each field sync trains the data before it
    ur = np.concatenate([u[2 * (nsym - 1)::-1], [0]])
    starts_r = sorted(nsym - s_ - FS_KNOWN for s_ in starts)
    z_r, d_r, src_r = _equalize_pass(ur, np.ascontiguousarray(known[:nsym][::-1]), np.ascontiguousarray(kval[:nsym][::-1]),
                                     starts_r, nsym, **kw)
    z_r, d_r = z_r[::-1], d_r[::-1]
    # per segment, keep the direction whose decisions fit better (smoothed over 3 segments)
    nseg = nsym // SEG
    def seg_mse(z_, d_, lo):
        m = ((z_[:nseg * SEG] - d_[:nseg * SEG]) ** 2).reshape(nseg, SEG).mean(1)
        m = np.convolve(m, np.ones(3) / 3, mode="same")
        m[~lo] = np.inf
        return m
    segs = np.arange(nseg) * SEG
    ok_f = segs >= (starts[0] if starts else nsym)
    ok_r = segs + SEG <= (nsym - starts_r[0] if starts_r else 0)
    mf, mr = seg_mse(z_f, d_f, ok_f), seg_mse(z_r, d_r, ok_r)
    use_r = np.repeat(mr < mf, SEG)
    use_r = np.concatenate([use_r, np.zeros(nsym - len(use_r), bool)])
    z, d = np.where(use_r, z_r, z_f), np.where(use_r, d_r, d_f)
    decided = np.repeat(np.minimum(mf, mr) < max_mse, SEG)       # unreliable segments: not reconstructed
    decided = np.concatenate([decided, np.zeros(nsym - len(decided), bool)])
    first = int(np.argmax(decided)) if decided.any() else nsym
    last = int(len(decided) - np.argmax(decided[::-1])) if decided.any() else nsym
    evm = float(10 * np.log10(np.mean((z[decided] - d[decided]) ** 2) / np.mean(LEVELS ** 2))) if decided.any() else 0.0
    return z, d, {"t0": t0k / k, "T": Tk / k, "k": k, "slow_phase": slow, "first_symbol": first, "last_symbol": last,
                  "timing_resid_rms": float(np.sqrt(np.mean(r ** 2)) / k), "clock_ppm": float((Tk / sps - 1) * 1e6),
                  "evm_db": evm, "timing_from": "field syncs" if ft is not None else "segment syncs",
                  "gap_after_s": None if ft is None else ft["gap_after_s"], "field_sync_segment": f0, "field_sync_contrast": contrast, "fields": len(fields),
                  "taps_from": src_f, "reverse_fraction": float(np.mean(use_r[decided])) if decided.any() else 0.0,
                  "decided": decided, "decided_fraction": float(decided.mean()),
                  "seg_mse_forward": mf, "seg_mse_reverse": mr,
                  "train_mse": np.array(train), "cross_mse": np.array(cross)}


def _equalize_pass(u, known, kval, starts, nsym, nf, centre, nb, nbi, mu_f, mu_b, known_boost, guard):
    """One direction: at each training block start (704 known symbols), LS taps vs carried-over
    LMS taps (whichever fits the block better), then LMS (C++) up to the next block."""
    import ctypes
    from . import native

    z, d = np.zeros(nsym), np.zeros(nsym)
    lib = native.load("vsb_eq")
    f = lib.vsb_equalize
    f.restype = ctypes.c_int64
    P, I64, I32, D = ctypes.POINTER(ctypes.c_double), ctypes.c_int64, ctypes.c_int32, ctypes.c_double
    f.argtypes = [P, I64, I64, I64, ctypes.POINTER(ctypes.c_uint8), P, I32, I32, I32, D, D, I64, I32, D,
                  P, P, P, P, P, P, I64, D, D]
    uu = np.ascontiguousarray(np.stack([u.real, u.imag], 1).ravel())
    known = np.ascontiguousarray(known, dtype=np.uint8)
    kval = np.ascontiguousarray(kval, dtype=float)
    kptr, vptr = native.ptr(known, ctypes.c_uint8), native.ptr(kval)
    wf_cur, wb_cur, chosen = None, None, []
    for n, b in enumerate(starts):
        rows = np.arange(b + nbi, b + FS_KNOWN)
        wf_ls, wb_ls = _ls_taps(u, kval, rows, nf, centre, nb, nbi)
        use_ls = True
        if wf_cur is not None:
            rows_full = np.arange(b + nb, b + FS_KNOWN)
            use_ls = _rows_mse(u, kval, rows_full, wf_ls, wb_ls, nf, centre) <= _rows_mse(u, kval, rows_full, wf_cur, wb_cur, nf, centre)
        wf0, wb0 = (wf_ls, wb_ls) if use_ls else (wf_cur, wb_cur)
        chosen.append("LS" if use_ls else "LMS")
        end = starts[n + 1] if n + 1 < len(starts) else nsym
        wfi = np.ascontiguousarray(np.stack([wf0.real, wf0.imag], 1).ravel())
        wbi = np.ascontiguousarray(wb0.astype(float))
        wfo, wbo = np.zeros(2 * nf), np.zeros(nb)
        f(native.ptr(uu), len(u), end, 0, kptr, vptr, nf, centre, nb, mu_f, mu_b, 0, 1, 1e9,
          native.ptr(z), native.ptr(d), native.ptr(wfo), native.ptr(wbo), native.ptr(wfi), native.ptr(wbi), b, known_boost, guard)
        wf_cur, wb_cur = wfo[0::2] + 1j * wfo[1::2], wbo.copy()
    return z, d, chosen


def reconstruct_adaptive(x: np.ndarray, fs: float, pilot_hz: float, phase_bw: float = 100.0, **kw):
    """reconstruct() with the adaptive equalizer's decisions."""
    _, dec, info = demodulate_adaptive(x, fs, pilot_hz, **kw)
    c = modulate(np.where(info["decided"], dec, 0.0), fs, len(x), info["t0"], info["T"], pilot_hz)
    c[:int(info["t0"] + info["first_symbol"] * info["T"])] = 0          # undecided ends
    c[int(info["t0"] + info["last_symbol"] * info["T"]):] = 0
    ntap = int(fs / phase_bw) | 1
    p = signal.fftconvolve(x * np.conj(c), np.ones(ntap) / ntap, mode="same")
    c = c * p / np.maximum(np.abs(p), 1e-12)
    gain = np.vdot(c, x) / np.vdot(c, c)
    info["coherence"] = float(abs(np.vdot(c, x)) / (np.linalg.norm(c) * np.linalg.norm(x)))
    return gain * c, info


# ---------------------------------------------------------------- field sync probe (channel sounding)

def field_sync_probe(x: np.ndarray, fs: float, pilot_hz: float, span_us: tuple[float, float] = (-20.0, 60.0)) -> dict:
    """Matched-filter the received signal against the field sync's known 578 symbols (segment sync,
    PN511, first PN63; same in every field). Doesn't depend on symbol timing, so it works when
    demodulation doesn't. Returns per-field peak positions (samples, sub-sample), complex peaks,
    peak-to-median contrast, a linear clock fit, and the channel impulse response around each
    peak (normalised to the strongest tap), which is a direct look at the multipath."""
    xc = channel_filter(x, fs, pilot_hz)
    pad = 32
    known = np.concatenate([np.zeros(pad), SYNC, PN511, PN63, np.zeros(pad)])
    T = fs / RS
    nt = int(len(known) * T) + 1
    tmpl = modulate(known, fs, nt, 0.0, T, pilot_hz)
    lead = pad * T                                       # template sample where the segment sync starts
    r = signal.fftconvolve(xc, np.conj(tmpl[::-1]), mode="valid")       # r[i]: template starting at i
    mag = np.abs(r)
    P = FIELD * SEG * T
    nfield = int(len(r) // P)
    if nfield < 1:
        return {"fields": 0}
    fold = np.zeros(int(P) + 1)
    for f in range(nfield):
        a = int(round(f * P))
        seg_ = mag[a:a + int(P)]
        fold[:len(seg_)] = np.maximum(fold[:len(seg_)], seg_)
    c0 = int(np.argmax(fold))
    pos, peaks, cirs = [], [], []
    lo, hi = int(span_us[0] * 1e-6 * fs), int(span_us[1] * 1e-6 * fs)
    w = int(3 * T) + 2
    for f in range(-1, nfield + 1):
        e = c0 + f * P
        a, b = int(e) - 4 * w, int(e) + 4 * w
        if a < 0 or b >= len(r):
            continue
        i = a + int(np.argmax(mag[a:b]))
        if 1 <= i < len(r) - 1:                         # parabolic sub-sample peak
            y0, y1, y2 = mag[i - 1], mag[i], mag[i + 1]
            den = y0 - 2 * y1 + y2
            frac = 0.5 * (y0 - y2) / den if den else 0.0
        else:
            frac = 0.0
        pos.append(i + frac + lead)
        peaks.append(r[i])
        if i + lo >= 0 and i + hi < len(r):
            cirs.append(r[i + lo:i + hi] / r[i])
    pos = np.array(pos)
    med = float(np.median(mag))
    contrast = float(np.median(np.abs(peaks)) / med) if med else 0.0
    out = {"fields": len(pos), "positions": pos, "peaks": np.array(peaks), "contrast": contrast,
           "cir": np.array(cirs), "cir_lag_us": np.arange(lo, hi) / fs * 1e6}
    if len(pos) >= 3:
        k = np.arange(len(pos))
        fit = np.polyfit(k, pos, 1)
        out["clock_ppm"] = float((fit[0] / P - 1) * 1e6)
        out["timing_resid"] = pos - np.polyval(fit, k)
    return out


def cir_taps(cir: np.ndarray, lag_us: np.ndarray, fs: float, n: int = 6, floor_db: float = -25.0):
    """Strongest local maxima of |cir| as (delay_us, level_db, phase_deg), main tap first."""
    m = np.abs(cir)
    pk = signal.find_peaks(m, distance=max(2, int(fs / RS)))[0]
    pk = pk[np.argsort(-m[pk])][:n]
    return [(float(lag_us[i]), float(20 * np.log10(m[i] + 1e-12)), float(np.degrees(np.angle(cir[i]))))
            for i in pk if 20 * np.log10(m[i] + 1e-12) > floor_db]


def field_timing(x: np.ndarray, fs: float, pilot_hz: float, tol: float = 3.0, min_fields: int = 2):
    """Symbol grid from field-sync peaks: the longest run of fields whose peaks lie on a straight
    line (within tol samples). A break in the line means dropped samples (or the strongest path
    switching); only the run is used. Returns t0 (sample of the run's first field sync, segment
    sync symbol 0), T (samples per symbol), per-field residuals, number of fields, and where the
    run ends (seconds) if something follows it; None if too few field syncs were found."""
    p = field_sync_probe(x, fs, pilot_hz)
    if p.get("fields", 0) < min_fields or p["contrast"] < 5:
        return None
    pos = p["positions"]
    P = FIELD * SEG * fs / RS
    idx = np.round((pos - pos[0]) / P).astype(int)
    best = (0, 0)
    for i in range(len(pos)):                     # longest run consistent with a clock within 50 ppm
        j = i + 1
        while j < len(pos):
            sl = slice(i, j + 1)
            if j - i >= 2:
                fit = np.polyfit(idx[sl], pos[sl], 1)
                ok = np.all(np.abs(pos[sl] - np.polyval(fit, idx[sl])) < tol) and abs(fit[0] / P - 1) < 50e-6
            else:
                ok = abs((pos[j] - pos[i]) / ((idx[j] - idx[i]) * P) - 1) < 50e-6 if idx[j] > idx[i] else False
            if not ok:
                break
            j += 1
        if j - i > best[1] - best[0]:
            best = (i, j)
    i, j = best
    if j - i < min_fields:
        return None
    sl = slice(i, j)
    if j - i >= 2:
        fit = np.polyfit(idx[sl], pos[sl], 1)
    else:
        fit = np.array([P, pos[i] - P * idx[i]])
    T = fit[0] / (FIELD * SEG)
    t0 = float(np.polyval(fit, idx[i]))
    return {"t0": t0, "T": float(T), "resid": pos[sl] - np.polyval(fit, idx[sl]), "fields": j - i,
            "gap_after_s": float(pos[j - 1] / fs + FIELD * SEG / RS) if j < len(pos) else None,
            "contrast": p["contrast"]}


def field_sync_fit(x: np.ndarray, fs: float, pilot_hz: float,
                   configs=((32, 16, 0), (64, 24, 64), (128, 100, 128), (256, 160, 256), (384, 200, 384))):
    """How well can ANY linear FFE+DFE explain the received field syncs? For each (nf, centre, nb),
    one LS fit pooled over all field syncs (the channel is ~static), with the DFE fed the known
    symbols. Returns [(nf, centre, nb, evm_db_fit, evm_db_holdout)], holdout = every other field.
    If EVM stays poor as the equalizer grows, the limit is noise/interference, not the model."""
    y, k, _ = _front_end(x, fs, pilot_hz)
    ft = field_timing(x, fs, pilot_hz)
    if ft is None:
        return []
    t0k, Tk = ft["t0"] * k, ft["T"] * k
    nsym = min(int((len(y) - t0k - 4 * fs * k / RS) // Tk), ft["fields"] * FIELD * SEG)
    ntap = int(fs * k / 200) | 1
    y = y - signal.fftconvolve(y, np.ones(ntap) / ntap, mode="same")
    u = _cubic(y, t0k + np.arange(2 * nsym) * Tk / 2)
    u = u / np.sqrt(np.mean(np.abs(u) ** 2) / 21.0)
    kval = np.zeros(nsym)
    starts = list(range(0, nsym - SEG, FIELD * SEG))
    for b in starts:
        sr = u[2 * b:2 * (b + SEG):2]
        sgn = 1.0 if np.real(np.dot(sr[578:641], PN63) * np.conj(np.dot(sr[515:578], PN63))) >= 0 else -1.0
        kval[b:b + FS_KNOWN] = np.concatenate([SYNC, PN511, PN63, sgn * PN63, PN63])
    out = []
    for nf, centre, nb in configs:
        rows_fit, rows_hold = [], []
        for n, b in enumerate(starts):
            r = np.arange(b + max(nb, 4), b + FS_KNOWN)
            r = r[(2 * r - centre >= 0) & (2 * r - centre + nf <= len(u))]
            (rows_fit if n % 2 == 0 else rows_hold).append(r)
        rf = np.concatenate(rows_fit)
        rh = np.concatenate(rows_hold) if rows_hold else rf
        def design(rows):
            V = _windows(u, rows, nf, centre)
            cols = [V.real, -V.imag]
            if nb:
                cols.append(-np.stack([kval[rows - m] for m in range(1, nb + 1)], 1))
            return np.concatenate(cols, 1)
        X = design(rf)
        G = X.T @ X
        G += 1e-3 * np.trace(G) / len(G) * np.eye(len(G))
        w = np.linalg.solve(G, X.T @ kval[rf])
        e_fit = np.mean((kval[rf] - X @ w) ** 2)
        e_hold = np.mean((kval[rh] - design(rh) @ w) ** 2)
        out.append((nf, centre, nb, float(10 * np.log10(e_fit / 21)), float(10 * np.log10(e_hold / 21))))
    return out
