import importlib.util
from pathlib import Path

import numpy as np

spec = importlib.util.spec_from_file_location("gain_sweep", Path(__file__).parents[1] / "scripts/gain_sweep.py")
gs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gs)


def fake(g, rng):
    """A strong carrier plus receiver noise; past 50 dB, clipping and a compressive nonlinearity."""
    n = 1 << 16
    t = np.arange(n)
    a = 10 ** ((g - 60) / 20) * 2048 * 0.5
    x = a * np.exp(2j * np.pi * 0.11 * t) + 0.1 * 10 ** (g / 20) * (rng.normal(size=n) + 1j * rng.normal(size=n))
    if g > 50:
        x = x + 1e-6 * x * np.abs(x) ** 2                # 3rd-order intermod raises the floor
    return np.clip(x.real, -2048, 2047) + 1j * np.clip(x.imag, -2048, 2047)


def test_recommend_stops_before_overload():
    rng = np.random.default_rng(0)
    rows = [(g, gs.analyse(fake(g, rng))) for g in (0, 10, 20, 30, 40, 50, 60, 70)]
    assert gs.recommend(rows) == 50
