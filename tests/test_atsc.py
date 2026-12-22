import numpy as np
import pytest

from pluto_channelizer import atsc, bistatic

FS = 8e6
PILOT = -2.69e6          # RF 23 captured at 527 MHz


def ser(dec, sym):
    for off in range(0, 3 * atsc.SEG):
        L = min(len(dec), len(sym) - off)
        e = np.mean(dec[:L] != sym[off:off + L])
        if e < 0.3:
            return e
    return 1.0


def test_pilot_frequency():
    assert atsc.pilot_frequency(23) == pytest.approx(524.309e6, abs=1e3)
    assert atsc.pilot_frequency(14) == pytest.approx(470.309e6, abs=1e3)


def test_find_pilot():
    x, _ = atsc.channel_capture(300, FS, PILOT + 1234.0, snr_db=25)
    assert atsc.find_pilot(x, FS, PILOT) == pytest.approx(PILOT + 1234.0, abs=5)


def test_demodulate_clean_with_clock_offset():
    x, sym = atsc.channel_capture(400, FS, PILOT, snr_db=30, clock_ppm=3.0)
    _, dec, info = atsc.demodulate(x, FS, atsc.find_pilot(x, FS, PILOT))
    assert info["clock_ppm"] == pytest.approx(3.0, abs=0.2)
    assert ser(dec, sym) < 1e-4


def test_reconstruction_cancels_direct_path():
    x, sym = atsc.channel_capture(400, FS, PILOT, snr_db=30)
    y, _ = atsc.channel_capture(400, FS, PILOT, snr_db=300)
    clean, info = atsc.reconstruct(x, FS, atsc.find_pilot(x, FS, PILOT))
    assert info["coherence"] > 0.99
    s = slice(len(x) // 2, len(x) // 2 + 50_000)
    res = bistatic.eca(np.roll(clean, -16)[s], y[s], taps=40)
    assert 10 * np.log10(np.mean(abs(y[s]) ** 2) / np.mean(abs(res) ** 2)) > 30
