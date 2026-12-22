"""End-to-end C2 -> C3 -> C3d simulation: geometry truth -> IQ -> ECA/CAF/CFAR -> tracks.

An aircraft flies a final approach (pluto-geometry). Its bistatic delay and
echo level drive a MovingEcho in the surveillance channel; the direct path
and static clutter are added, both channels are 12-bit quantized, each CPI is
processed, and the detections are tracked. Truth and tracks are compared.
"""

from __future__ import annotations

import argparse
import json

import numpy as np

from . import bistatic, eca_stress, geometry, synth, tracker

FS = 400_000


def simulate(rx: geometry.Site, station: str = "WBEZ", approach: str = "ORD-west-flow",
             t0_s: float = 120.0, seconds: float = 6.0, cpi_s: float = 0.5, yagi_fb_db: float = 20.0,
             direct_dbfs: float = -6.0, noise_dbfs: float = -75.0, max_range_km: float = 60.0,
             seed: int = 0) -> dict:
    st = geometry.STATIONS[station]
    geo = geometry.analyse(rx, st, geometry.APPROACHES[approach], dt=0.1)
    t_rel = geo["t_s"] - t0_s
    sel = (t_rel >= -1) & (t_rel <= seconds + 1)
    if not sel.any():
        raise ValueError("t0/seconds outside the approach track")
    delay = geo["excess_range_m"][sel] / geometry.C
    # echo relative to the direct path at the ADC: link budget minus the Yagi's front/back
    level = -(geo["direct_to_echo_db"][sel] - yagi_fb_db)
    me = synth.MovingEcho(t_rel[sel], delay, level)

    stations = [synth.Station.noise_like(st.freq_hz, level_dbfs=direct_dbfs, seed=seed)]
    clutter = eca_stress.clutter_set(12, 64e-6, seed)
    ref_sc = synth.Scene(stations, synth.Receiver(0, noise_dbfs=noise_dbfs), FS, st.freq_hz, seed)
    surv_sc = synth.Scene(stations, synth.Receiver(1, noise_dbfs=noise_dbfs, clutter=clutter, moving=(me,)),
                          FS, st.freq_hz, seed)
    q = lambda x: (lambda iq: (iq[:, 0] + 1j * iq[:, 1]).astype(np.complex128))(synth.quantize(x, 12))
    n = int(cpi_s * FS)
    lam = geometry.C / st.freq_hz
    trk = tracker.Tracker(tracker.TrackerConfig(dt=cpi_s, wavelength_m=lam))
    max_delay = int(max_range_km * 1e3 / geometry.C * FS)
    frames = []
    for k in range(int(seconds / cpi_s)):
        ref, surv = q(ref_sc.next(n)), q(surv_sc.next(n))
        clean = bistatic.eca(ref, surv, 32)
        caf = bistatic.caf(ref, clean, FS, max_delay, 100.0)
        dets = [d for d in bistatic.detections(caf) if d["delay_us"] > 2.5 or abs(d["doppler_hz"]) > 2]
        tc = (k + 0.5) * cpi_s
        trk.step(tc, dets)
        truth_r = float(np.interp(tc, t_rel[sel], geo["excess_range_m"][sel]))
        truth_fd = float(np.interp(tc, t_rel[sel], geo["doppler_hz"][sel]))
        frames.append({"t": tc, "truth_range_km": truth_r / 1e3, "truth_doppler_hz": truth_fd,
                       "level_db": float(np.interp(tc, t_rel[sel], level)), "detections": dets[:5]})
    return {"frames": frames, "tracks": trk.confirmed(), "wavelength_m": lam}


def score(res: dict) -> dict:
    """Match the best confirmed track to truth: RMS range and rate error over its life."""
    fr = {round(f["t"], 6): f for f in res["frames"]}
    best = None
    for tr in res["tracks"]:
        err = [(r - fr[round(t, 6)]["truth_range_km"] * 1e3,
                v + res["wavelength_m"] * fr[round(t, 6)]["truth_doppler_hz"]) for t, r, v in tr.history]
        e = np.asarray(err)
        rms = np.sqrt((e ** 2).mean(axis=0))
        if best is None or rms[0] < best["rms_range_m"]:
            best = {"track_id": tr.id, "scans": len(tr.history), "rms_range_m": float(rms[0]),
                    "rms_rate_mps": float(rms[1])}
    return {"confirmed_tracks": len(res["tracks"]), "best": best}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rx", required=True, type=geometry.parse_site, metavar="LAT,LON,H_M")
    ap.add_argument("--station", default="WBEZ", choices=sorted(geometry.STATIONS))
    ap.add_argument("--approach", default="ORD-west-flow", choices=sorted(geometry.APPROACHES))
    ap.add_argument("--t0", type=float, default=120.0, help="s after the track starts (30 km out)")
    ap.add_argument("--seconds", type=float, default=6.0)
    ap.add_argument("--yagi-fb", type=float, default=20.0, help="dB of direct-path rejection by the antenna")
    a = ap.parse_args(argv)
    res = simulate(a.rx, a.station, a.approach, a.t0, a.seconds, yagi_fb_db=a.yagi_fb)
    for f in res["frames"]:
        d = f["detections"][0] if f["detections"] else None
        print(f"t={f['t']:5.2f}s truth {f['truth_range_km']:6.2f} km {f['truth_doppler_hz']:6.1f} Hz "
              f"(echo {f['level_db']:6.1f} dB rel. direct) | top det "
              + (f"{d['bistatic_range_km']:6.2f} km {d['doppler_hz']:6.1f} Hz" if d else "none"))
    print(json.dumps(score(res), indent=1))


if __name__ == "__main__":
    main()
