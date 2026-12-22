import numpy as np

from pluto_channelizer import bistatic, fm

FS = 400e3


def cancellation(c, y):
    s = slice(100_000, 250_000)
    res = bistatic.eca(np.roll(c, -4)[s], y[s], taps=40)
    return 10 * np.log10(np.mean(abs(y[s]) ** 2) / np.mean(abs(res) ** 2))


def test_demodulate_recovers_mpx():
    mpx = fm.synth_mpx(100_000, FS)
    f = fm.demodulate(fm.modulate(mpx, FS), FS)
    assert np.allclose(f[1:], fm.DEVIATION * mpx[1:], atol=1.0)


def test_regenerate_clean_channel():
    x, y = fm.channel_capture(300_000, FS, snr_db=30)
    c, info = fm.regenerate(x, FS)
    assert info["coherence"] > 0.99 and cancellation(c, y) > 32


def test_regenerate_removes_multipath():
    x, y = fm.channel_capture(300_000, FS, snr_db=35, echoes=((5e-6, 0, 0.3), (20e-6, 0, 0.15)))
    c0, _ = fm.regenerate(x, FS, iterations=0)
    c, _ = fm.regenerate(x, FS)
    assert cancellation(c, y) > cancellation(c0, y) + 8 and cancellation(c, y) > 35
