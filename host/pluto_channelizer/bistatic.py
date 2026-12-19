"""C3 reference: direct-path cancellation (ECA) and cross-ambiguity function.

Passive bistatic radar on one FM channel: `ref` is the direct signal from
the transmitter, `surv` the surveillance antenna (direct-path leakage +
clutter + target echoes). Steps:

1. ECA (extensive cancellation algorithm): least-squares remove delayed
   copies of ref (0..K-1 samples) from surv, in batches so slow changes in
   the direct path/clutter are tracked. Leaves moving targets (Doppler != 0
   decorrelates within a batch only weakly, so batches must stay short
   relative to 1/Doppler for clutter but long enough not to eat targets).
2. CAF by the batches algorithm: for each delay, multiply surv by the
   conjugate delayed ref, sum in blocks of D samples (low-pass + decimate),
   FFT across blocks -> Doppler. Resolution 1/CPI in Doppler, 1/fs in delay.

Delay tau maps to bistatic excess range c*tau (Rtx->target->rx minus
baseline); Doppler fd maps to bistatic range rate -lambda*fd.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy import ndimage

C = 299_792_458.0


def _delayed(x: np.ndarray, k: int) -> np.ndarray:
    """x delayed by k samples with zeros shifted in."""
    if k == 0:
        return x
    out = np.zeros_like(x)
    out[k:] = x[:-k]
    return out


def eca(ref: np.ndarray, surv: np.ndarray, taps: int = 32, batch: int | None = None,
        doppler_bins: tuple[float, ...] = (), fs: float | None = None) -> np.ndarray:
    """Return surv with its projection onto delayed (and optionally Doppler-shifted) ref removed.

    taps: clutter delays 0..taps-1 samples. batch: samples per LS solve (None = one
    solve over everything). doppler_bins: extra Doppler shifts (Hz, needs fs) to cancel,
    e.g. (+-1/CPI) to widen the zero-Doppler notch.
    """
    ref = np.asarray(ref, np.complex128)
    surv = np.asarray(surv, np.complex128)
    n = len(surv)
    cols = [_delayed(ref, k) for k in range(taps)]
    if doppler_bins:
        if fs is None:
            raise ValueError("doppler_bins needs fs")
        t = np.arange(n) / fs
        cols += [c * np.exp(2j * np.pi * f * t) for f in doppler_bins for c in cols[:taps]]
    X = np.stack(cols, axis=1)
    out = np.empty_like(surv)
    step = batch or n
    for s in range(0, n, step):
        e = min(s + step, n)
        w, *_ = np.linalg.lstsq(X[s:e], surv[s:e], rcond=None)
        out[s:e] = surv[s:e] - X[s:e] @ w
    return out


@dataclass
class CAF:
    power: np.ndarray        # |CAF|^2, shape (n_delays, n_doppler), Doppler fftshifted
    delays_s: np.ndarray
    doppler_hz: np.ndarray

    @property
    def bistatic_range_m(self) -> np.ndarray:
        return C * self.delays_s

    def db(self) -> np.ndarray:
        p = self.power / self.power.max()
        return 10 * np.log10(np.maximum(p, 1e-30))

    def peak(self) -> tuple[float, float, float]:
        """(delay s, Doppler Hz, peak-to-median dB) of the strongest cell."""
        i, j = np.unravel_index(np.argmax(self.power), self.power.shape)
        snr = 10 * np.log10(self.power[i, j] / np.median(self.power))
        return float(self.delays_s[i]), float(self.doppler_hz[j]), float(snr)


def caf(ref: np.ndarray, surv: np.ndarray, fs: float, max_delay: int,
        max_doppler_hz: float = 500.0, window: str | None = "hann") -> CAF:
    """Cross-ambiguity over delays 0..max_delay samples and +-max_doppler_hz.

    Block length D = floor(fs / (2 * max_doppler_hz)) so the decimated rate covers
    the Doppler span; the CPI is the whole input (truncated to whole blocks).
    """
    ref = np.asarray(ref, np.complex128)
    surv = np.asarray(surv, np.complex128)
    d = max(1, int(fs // (2 * max_doppler_hz)))
    nb = len(surv) // d
    if nb < 2:
        raise ValueError("input shorter than two Doppler blocks")
    n = nb * d
    win = np.hanning(nb) if window == "hann" else np.ones(nb)
    out = np.empty((max_delay + 1, nb))
    for k in range(max_delay + 1):
        prod = surv[:n] * np.conj(_delayed(ref, k)[:n])
        blocks = prod.reshape(nb, d).sum(axis=1) * win
        out[k] = np.abs(np.fft.fftshift(np.fft.fft(blocks))) ** 2
    dopp = np.fft.fftshift(np.fft.fftfreq(nb, d / fs))
    return CAF(out, np.arange(max_delay + 1) / fs, dopp)


def cfar(power: np.ndarray, guard: int = 2, train: int = 8, pfa_db: float = 13.0) -> np.ndarray:
    """2-D cell-averaging CFAR: mask of cells pfa_db above their local training mean."""
    full = 2 * (guard + train) + 1
    inner = 2 * guard + 1
    s_full = ndimage.uniform_filter(power, full, mode="wrap") * full ** 2
    s_in = ndimage.uniform_filter(power, inner, mode="wrap") * inner ** 2
    noise = (s_full - s_in) / (full ** 2 - inner ** 2)
    return power > noise * 10 ** (pfa_db / 10)


def load_pair(ref_path, surv_path) -> tuple[np.ndarray, np.ndarray, float, dict]:
    """Two I1 recordings of the same run/channel -> index-aligned (ref, surv, fs, meta)."""
    from . import sigmf_io
    r, s = sigmf_io.read(ref_path), sigmf_io.read(surv_path)
    gr, gs = r.meta["global"], s.meta["global"]
    for k in ("plutoch:run_id", "plutoch:channel_id", "core:sample_rate"):
        if gr.get(k) != gs.get(k):
            raise ValueError(f"recordings differ in {k}: {gr.get(k)} vs {gs.get(k)}")
    start = max(r.start_index, s.start_index)
    end = min(r.start_index + len(r.samples), s.start_index + len(s.samples))
    if end <= start:
        raise ValueError("recordings don't overlap in sample index")
    ref = r.samples[start - r.start_index:end - r.start_index]
    surv = s.samples[start - s.start_index:end - s.start_index]
    return ref, surv, gr["core:sample_rate"], {"start_index": start, "ref_gaps": r.gaps, "surv_gaps": s.gaps,
                                                "frequency": r.meta["captures"][0].get("core:frequency")}


def detections(c: CAF, **kw) -> list[dict]:
    """CFAR hits, each reduced to its local maximum, strongest first."""
    mask = cfar(c.power, **kw)
    labels, n = ndimage.label(mask)
    db = c.db()
    dt = c.delays_s[1] - c.delays_s[0] if len(c.delays_s) > 1 else 0.0
    df = c.doppler_hz[1] - c.doppler_hz[0]

    def interp(a, b, m):      # parabolic peak offset on log power, in cells (-0.5..0.5)
        den = a - 2 * m + b
        return float(np.clip(0.5 * (a - b) / den, -0.5, 0.5)) if den < 0 else 0.0

    hits = []
    for i in range(1, n + 1):
        cells = np.argwhere(labels == i)
        k, j = max(cells, key=lambda ij: c.power[tuple(ij)])
        dk = interp(db[k - 1, j], db[k + 1, j], db[k, j]) if 0 < k < db.shape[0] - 1 else 0.0
        dj = interp(db[k, j - 1], db[k, j + 1], db[k, j]) if 0 < j < db.shape[1] - 1 else 0.0
        tau = c.delays_s[k] + dk * dt
        hits.append({"delay_us": tau * 1e6, "bistatic_range_km": C * tau / 1e3,
                     "doppler_hz": float(c.doppler_hz[j] + dj * df), "power_db": float(db[k, j]),
                     "cell": (int(k), int(j))})
    return sorted(hits, key=lambda h: -h["power_db"])
