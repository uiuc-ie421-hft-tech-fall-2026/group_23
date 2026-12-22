"""Integer reference and ROM generation for the 128-bin, 2x PL profile."""

from pathlib import Path

import numpy as np

from .pfb import design_prototype

BINS = 128
HOP = BINS // 2
TAPS = 16
COEF_FRAC = 16
DATA_FRAC = 6


def quantized_tables():
    """Signed 18-bit coefficients and forward FFT twiddles, with 16 fraction bits."""
    scale = 1 << COEF_FRAC
    taps = np.rint(design_prototype(BINS, TAPS, 1.25) * BINS * scale).astype(np.int64)
    angles = -2 * np.pi * np.arange(BINS // 2) / BINS
    twiddles = np.rint(scale * np.column_stack((np.cos(angles), np.sin(angles)))).astype(np.int64)
    return taps, twiddles


def _round_shift(value, bits):
    # Nearest integer, exact halves toward positive infinity, including negatives.
    return (value + (1 << (bits - 1))) >> bits


def _fft(branches, twiddles):
    """Radix-2 decimation in frequency, scaled by two at every butterfly."""
    data = branches.copy()
    span = BINS
    while span > 1:
        half = span // 2
        groups = data.reshape(-1, span, 2)
        a, b = groups[:, :half], groups[:, half:]
        difference = _round_shift(a - b, 1)
        a[:] = _round_shift(a + b, 1)
        re, im = difference[..., 0], difference[..., 1]
        cos, sin = twiddles[:: BINS // span].T
        b[..., 0] = _round_shift(re * cos - im * sin, COEF_FRAC)
        b[..., 1] = _round_shift(re * sin + im * cos, COEF_FRAC)
        span = half
    return data  # DIF emits bit-reversed bin order.


def channelize_fixed(iq: np.ndarray) -> np.ndarray:
    """Map signed integer (samples, I/Q) to int16 (bin, frame, I/Q), starting at index 0."""
    iq = np.asarray(iq)
    if iq.ndim != 2 or iq.shape[1] != 2 or not np.issubdtype(iq.dtype, np.integer):
        raise ValueError("expected an integer array of shape (samples, 2)")
    if np.any(iq < -32768) or np.any(iq > 32767):
        raise ValueError("I and Q must fit signed 16 bits")
    taps, twiddles = quantized_tables()
    weights = taps[::-1].reshape(TAPS, BINS, 1)
    samples = np.pad(iq.astype(np.int64), ((taps.size - HOP, 0), (0, 0)))
    bit_reverse = [int(f"{k:07b}"[::-1], 2) for k in range(BINS)]
    result = np.empty((BINS, len(iq) // HOP, 2), dtype=np.int16)
    for frame in range(result.shape[1]):
        start = frame * HOP
        window = samples[start : start + taps.size].reshape(TAPS, BINS, 2)
        fir = _round_shift((window * weights).sum(axis=0), COEF_FRAC - DATA_FRAC)
        if frame % 2 == 0:
            fir = np.roll(fir, HOP, axis=0)
        spectrum = _round_shift(_fft(fir, twiddles), DATA_FRAC)
        result[:, frame] = np.clip(spectrum[bit_reverse], -32768, 32767)
    return result


def write_roms(directory: Path):
    """Write readmemh words with tap zero and twiddle real in the least significant bits."""
    taps, twiddles = quantized_tables()

    def write_words(name, rows):
        width = rows.shape[1] * 18
        words = []
        for row in rows:
            word = sum((int(v) & 0x3FFFF) << (18 * i) for i, v in enumerate(row))
            words.append(f"{word:0{(width + 3) // 4}x}\n")
        (directory / name).write_text("".join(words), encoding="ascii")

    write_words("pfb_taps.mem", taps.reshape(TAPS, BINS).T)
    write_words("pfb_twiddles.mem", twiddles)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Regenerate the FPGA PFB coefficient ROMs")
    parser.add_argument("directory", type=Path, help="existing FPGA source directory")
    write_roms(parser.parse_args().directory)
