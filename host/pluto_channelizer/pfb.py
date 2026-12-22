"""Floating-point analysis PFB. Channel k mixes down by k * fs / m."""

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy import signal


def design_prototype(m: int, taps_per_branch: int = 16, cutoff: float = 1.0) -> np.ndarray:
    """Design a unity-DC-gain FIR with cutoff in units of half a bin spacing."""
    return signal.firwin(m * taps_per_branch, cutoff / m, window=("kaiser", 8.0))


class Channelizer:
    """Stateful reference. Use one instance per receiver and per continuous run."""

    def __init__(self, m: int, h: np.ndarray | None = None, *, oversampling: int = 1):
        if m < 1 or oversampling not in (1, 2) or m % oversampling:
            raise ValueError("use a positive bin count divisible by the oversampling factor (1 or 2)")
        self.m = m
        self.hop = m // oversampling
        if h is None:
            h = design_prototype(m, cutoff=1.0 if oversampling == 1 else 1.25)
        h = np.asarray(h)
        if h.ndim != 1 or h.size < m:
            raise ValueError("the prototype must be a vector containing at least one tap per bin")
        # Keep the original API's truncation to complete sets of M taps.
        h = h[: h.size // m * m]
        self._weights = h[::-1].reshape(-1, m).copy()
        self._overlap = h.size - self.hop
        self._tail = np.zeros(self._overlap, dtype=complex)
        self.frames_emitted = 0

    def process(self, x: np.ndarray) -> np.ndarray:
        """Return (bins, complete hops). Keep partial hops and FIR history for the next call."""
        x = np.asarray(x)
        if x.ndim != 1:
            raise ValueError("expected a one-dimensional complex sample stream")
        samples = np.concatenate((self._tail, x))
        frames = (samples.size - self._overlap) // self.hop
        self._tail = samples[frames * self.hop :].copy()
        if frames == 0:
            return np.empty((self.m, 0), dtype=complex)

        windows = sliding_window_view(samples, self._weights.size)[:: self.hop]
        branches = np.einsum("ftp,tp->fp", windows.reshape(frames, -1, self.m), self._weights)
        if self.hop != self.m:
            # FFT index = absolute input index mod M. Every other half-hop window
            # starts at phase M/2. Rotating it keeps odd-bin center tones at DC.
            shifted = branches[self.frames_emitted % 2 :: 2]
            shifted[:] = np.roll(shifted, self.hop, axis=1)
        self.frames_emitted += frames
        return np.fft.fft(branches, axis=1).T


def channelize(
    x: np.ndarray, m: int, h: np.ndarray | None = None, *, oversampling: int = 1
) -> np.ndarray:
    """Return (m, len(x)//hop) complex outputs, with zero history at the start."""
    return Channelizer(m, h, oversampling=oversampling).process(x)


def channel_index(freq_offset: float, fs: float, m: int) -> int:
    """Channel bin that contains a tone at freq_offset Hz from centre."""
    return int(round(freq_offset / (fs / m))) % m
