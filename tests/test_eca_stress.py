"""C3c findings as regression tests (12-bit, clutter, direct path at -6 dBFS)."""

from pluto_channelizer.eca_stress import Case, run


def test_80db_dpi_target_outside_clutter_window_is_found():
    r = run(Case(dpi_db=80, doppler_hz=2.0, delay_us=120.0, batch_s=0.05))
    assert r["cancellation_db"] > 45
    assert r["detected"] and r["strongest_is_target"] and r["target_db"] > 25


def test_batched_eca_erases_slow_targets_inside_tap_window_whole_cpi_keeps_them():
    slow = dict(dpi_db=60, doppler_hz=0.5, delay_us=40.0)
    assert not run(Case(**slow, batch_s=0.05))["detected"]      # notch ~ 1/batch = 20 Hz wide
    whole = run(Case(**slow, batch_s=None))                     # notch ~ 1/CPI = 2 Hz wide
    assert whole["detected"] and whole["target_db"] > 30
