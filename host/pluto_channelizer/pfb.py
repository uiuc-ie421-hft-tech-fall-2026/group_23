"""Reference critically sampled polyphase filter bank (PFB) channelizer.

This is the golden model the FPGA implementation is checked against: clear
rather than fast. A wideband complex input at fs is split into M equally
spaced channels, each decimated by M, so channel k is centred at k*fs/M
(FFT bin order, so channels k >= M/2 are negative frequencies).

Pipeline per output sample (the same structure goes into the PL):
  commutator -> M polyphase FIR branches -> M-point FFT across branches
"""

import numpy as np
from scipy import signal


def design_prototype(m: int, taps_per_branch: int = 16, cutoff: float = 1.0) -> np.ndarray:
    """Low-pass prototype with M * taps_per_branch taps, cutoff at ~fs/(2M)."""
    n = m * taps_per_branch
    return signal.firwin(n, cutoff / m, window=("kaiser", 8.0))


def channelize(x: np.ndarray, m: int, h: np.ndarray | None = None) -> np.ndarray:
    """Split complex x into m channels. Returns array of shape (m, len(x)//m)."""
    if h is None:
        h = design_prototype(m)
    taps_per_branch = len(h) // m
    h = h[: m * taps_per_branch]

    n_out = len(x) // m
    x = x[: n_out * m]

    # Polyphase decomposition: branch p holds h[p], h[p+M], h[p+2M], ...
    hp = h.reshape(taps_per_branch, m).T  # (m, taps_per_branch)

    # Commutator: input samples enter branches in reverse order, so row p of
    # xp is the input sequence x[n*M + (M-1-p)].
    xp = x.reshape(n_out, m)[:, ::-1].T  # (m, n_out)

    # Filter each branch; this is the FIR half of the PFB.
    y = np.stack([signal.lfilter(hp[p], 1.0, xp[p]) for p in range(m)])

    # Undo the commutator's reversal, then the FFT across branches applies
    # the per-channel phase rotation. With branches in this order a forward
    # FFT puts a tone at +k*fs/M into output channel k.
    y = y[::-1]
    return np.fft.fft(y, axis=0)


def channel_index(freq_offset: float, fs: float, m: int) -> int:
    """Channel bin that contains a tone at freq_offset Hz from centre."""
    return int(round(freq_offset / (fs / m))) % m
