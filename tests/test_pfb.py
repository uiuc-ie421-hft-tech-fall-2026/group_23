import numpy as np
import pytest

from pluto_channelizer.pfb import channel_index, channelize


@pytest.mark.parametrize("k", [0, 1, 5, 13, 31, 48, 63])
def test_tone_lands_in_its_channel(k):
    m, fs = 64, 20e6
    n = np.arange(m * 2000)
    f = k * fs / m if k < m // 2 else (k - m) * fs / m
    x = np.exp(2j * np.pi * f / fs * n)

    y = channelize(x, m)
    power = np.mean(np.abs(y[:, 100:]) ** 2, axis=1)  # skip filter warm-up

    assert np.argmax(power) == channel_index(f, fs, m) == k
    others = np.delete(power, k)
    assert 10 * np.log10(power[k] / others.max()) > 40  # >40 dB isolation


def test_output_shape():
    y = channelize(np.zeros(1000, complex), 8)
    assert y.shape == (8, 125)
