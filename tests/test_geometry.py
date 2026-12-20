import numpy as np
import pytest

from pluto_channelizer import geometry as g


def test_willis_to_hancock_distance():
    f = g.ENU(g.WILLIS)
    d = np.linalg.norm(f(g.HANCOCK)[:2])
    assert 2.2e3 < d < 2.6e3                       # ~2.4 km apart
    assert np.allclose(f(g.WILLIS), 0, atol=1e-6)


# Reference values from Radar Toolbox bistaticFreeSpacePath (R2026b) at t = 0:
# (freq, tx, rx, target, velocity) -> (target path length m, Doppler Hz, direct path m)
TOOLBOX_CASES = [
    (3e8, [-5e3, 0, 0], [5e3, 0, 0], [4e3, 8e3 * np.sin(np.radians(60)), 0], [0, 150, 0],
     18357.816692, -240.126761, 10000.0),                 # the C1 example geometry
    (91.5e6, [1000, 2200, 440], [-9000, 6000, 20], [25000, 9000, 1500], [-75, 0, -3.9],
     59131.418913, 44.886968, 10705.904913),              # Chicago-like: WBEZ, inbound airliner
]


@pytest.mark.parametrize("f,tx,rx,tgt,vel,path,dop,direct", TOOLBOX_CASES)
def test_matches_radar_toolbox(f, tx, rx, tgt, vel, path, dop, direct):
    r = g.bistatic(np.array(tx, float), np.array(rx, float), np.array(tgt, float), np.array(vel, float), f)
    assert r["r1_m"][0] + r["r2_m"][0] == pytest.approx(path, abs=1e-5)
    assert r["doppler_hz"][0] == pytest.approx(dop, abs=1e-5)
    assert r["baseline_m"] == pytest.approx(direct, abs=1e-5)


def test_doppler_is_minus_range_rate_over_lambda():
    f = g.ENU(g.WILLIS)
    st, app = g.STATIONS["WBEZ"], g.APPROACHES["ORD-west-flow"]
    tr = g.final_approach(app, f, dt=0.5)
    r = g.bistatic(f(st.site), f(g.Site("rx", 41.95, -87.75, 200)), tr.pos, tr.vel, st.freq_hz)
    total = r["r1_m"] + r["r2_m"]
    numeric = -np.gradient(total, tr.t) / (g.C / st.freq_hz)
    assert np.allclose(numeric[1:-1], r["doppler_hz"][1:-1], atol=0.05)


def test_glide_path_ends_at_touchdown():
    f = g.ENU(g.WILLIS)
    app = g.APPROACHES["ORD-west-flow"]
    tr = g.final_approach(app, f, start_km=10, dt=0.1)
    thr = f(app.threshold)
    assert np.linalg.norm(tr.pos[-1] - thr) < 20
    assert tr.pos[0, 2] - thr[2] == pytest.approx(10e3 * np.tan(np.radians(3)), rel=1e-6)
    assert tr.pos[0, 0] > thr[0]                   # west flow: starts east of the field


def test_station_table_from_fcc():
    s = g.STATIONS
    assert s["WBEZ"].erp_w == 5700 and s["WBEZ"].site.h == 605.7 and s["WBEZ"].freq_hz == 91_500_000
    assert s["WDRV"].site.name == "Aon Center"
    tv = [x for x in s.values() if x.kind == "atsc"]
    assert tv and all(470e6 < x.freq_hz < 608e6 for x in tv)     # post-repack UHF only
    assert all(x.freq_hz > 325e6 for x in tv)                     # reachable even with the AD9363 LO limit
    assert s["WCIU-TV"].freq_hz == 527_000_000 and s["WCIU-TV"].bandwidth_hz == g.ATSC_BW


def test_noise_combines_external_and_receiver():
    b = g.LinkBudget(erp_w=1000, rx_nf_db=4.0)
    fm = g.budget(b, np.array([1e4]), np.array([1e4]), 1e4, 91.5e6)["noise_figure_db"]
    uhf = g.budget(b, np.array([1e4]), np.array([1e4]), 1e4, 600e6)["noise_figure_db"]
    assert 22 < fm < 23.5                                  # man-made noise dominates at FM
    assert 3.5 < uhf < 5.0                                 # receiver NF dominates at UHF (Fa ~ 0 dB there)


def test_budget_scaling():
    b = g.LinkBudget(erp_w=5000)
    r = g.budget(b, np.array([10e3, 20e3]), np.array([10e3, 10e3]), 15e3, 100e6)
    assert r["snr_db"][0] - r["snr_db"][1] == pytest.approx(20 * np.log10(2), abs=1e-9)  # 1/R1^2
    assert g.urban_noise_figure_db(100e6) == pytest.approx(76.8 - 55.4, abs=0.01)
