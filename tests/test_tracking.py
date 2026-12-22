import numpy as np

from pluto_channelizer import geometry, scenario, tracker


def test_tracker_confirms_one_target_among_false_alarms():
    lam, dt = 3.0, 0.5
    trk = tracker.Tracker(tracker.TrackerConfig(dt=dt, wavelength_m=lam))
    rng = np.random.default_rng(0)
    r0, v = 20e3, -90.0
    for k in range(20):
        t = k * dt
        dets = []
        if k % 5 != 2:                                   # target missed every 5th scan
            dets.append({"bistatic_range_km": (r0 + v * t + rng.normal(0, 300)) / 1e3,
                         "doppler_hz": -(v + rng.normal(0, 2)) / lam})
        for _ in range(3):                               # uniform false alarms
            dets.append({"bistatic_range_km": rng.uniform(0, 60), "doppler_hz": rng.uniform(-100, 100)})
        rng.shuffle(dets)
        trk.step(t, dets)
    conf = trk.confirmed()
    assert len(conf) == 1
    t, r, vv = conf[0].history[-1]
    assert abs(r - (r0 + v * t)) < 400 and abs(vv - v) < 3


def test_end_to_end_approach_is_tracked():
    rx = geometry.Site("rx", 41.970, -87.763, 210)
    res = scenario.simulate(rx, "WBEZ", "ORD-west-flow", t0_s=60, seconds=3.0)
    s = scenario.score(res)
    assert s["confirmed_tracks"] >= 1
    assert s["best"]["rms_range_m"] < 300 and s["best"]["rms_rate_mps"] < 3
