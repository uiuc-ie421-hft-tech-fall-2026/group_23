"""Decode ADS-B from a 1090 MHz capture: aircraft, positions, and predicted radar delay/Doppler.

    uv run python scripts/adsb_decode.py <run_dir> [--rx 0] [--ref LAT,LON]
        [--rx-site LAT,LON,H_M --station WCIU-TV] [--json out.json]

--ref: any point within ~180 NM (default Willis Tower) for single-message positions.
With --rx-site and --station, each position also gets the bistatic excess range, delay and
Doppler it would have in a radar using that illuminator, to compare with CAF detections.
Note the 1090 capture and the radar capture can't be simultaneous on one board (one LO).
"""

import argparse
import json
from pathlib import Path

import numpy as np

from pluto_channelizer import adsb, geometry, sigmf_io

KT = 0.514444
FT = 0.3048


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run", type=Path)
    ap.add_argument("--rx", type=int, help="receiver stream (default: first found)")
    ap.add_argument("--ref", default=f"{geometry.WILLIS.lat},{geometry.WILLIS.lon}")
    ap.add_argument("--rx-site", type=geometry.parse_site)
    ap.add_argument("--station", choices=sorted(geometry.STATIONS))
    ap.add_argument("--chunk", type=float, default=1.0, help="seconds per demodulation block")
    ap.add_argument("--json", type=Path)
    a = ap.parse_args()
    streams = sorted(a.run.glob("rx*_ch000.sigmf-meta"))
    if a.rx is not None:
        streams = [p for p in streams if p.name.startswith(f"rx{a.rx}_")]
    if not streams:
        raise SystemExit(f"no rx*_ch000 streams in {a.run}")
    r = sigmf_io.read(streams[0].with_suffix(""))
    fs, f0 = r.sample_rate, r.frequency
    if f0 and abs(f0 - 1090e6) > fs / 2:
        print(f"warning: capture centred at {f0 / 1e6:.3f} MHz, 1090 MHz is outside it")
    if fs < 4e6:
        print(f"warning: {fs / 1e6:g} MS/s is too narrow for 0.5 us pulses; capture at 6 MS/s or more")
    x = r.samples
    step = int(a.chunk * fs)
    pad = int(130e-6 * fs)                                   # one message, so none is cut at a block edge
    msgs, seen = [], set()
    for i in range(0, len(x), step):
        blk = x[i:i + step + pad].astype(np.complex128)
        for m in adsb.demodulate(blk, fs):
            m.t += i / fs
            m.sample += i
            key = (m.icao, round(m.t * 1e5))
            if key not in seen:
                seen.add(key)
                msgs.append(m)
    ref_lat, ref_lon = (float(v) for v in a.ref.split(","))
    acs = adsb.tracks(msgs, ref_lat, ref_lon)
    print(f"{len(msgs)} messages from {len(acs)} aircraft in {len(x) / fs:.1f} s")
    print(f"{'ICAO':6} {'call':8} {'msgs':>4} {'pos':>4}  {'last lat':>9} {'last lon':>10} {'alt ft':>7} {'gs kt':>6} {'trk':>4}")
    out = []
    frame = geometry.ENU(a.rx_site) if a.rx_site else None
    st = geometry.STATIONS.get(a.station) if a.station else None
    for ac in sorted(acs.values(), key=lambda ac: -ac.messages):
        last = ac.points[-1] if ac.points else None
        v = ac.velocity[-1] if ac.velocity else None
        gs = np.hypot(v[1], v[2]) if v else float("nan")
        trk = np.degrees(np.arctan2(v[1], v[2])) % 360 if v else float("nan")
        print(f"{ac.icao:06X} {ac.callsign:8} {ac.messages:4d} {len(ac.points):4d}  "
              + (f"{last[1]:9.4f} {last[2]:10.4f} {last[3]:7.0f}" if last else f"{'':9} {'':10} {'':7}")
              + f" {gs:6.0f} {trk:4.0f}")
        rec = {"icao": f"{ac.icao:06X}", "callsign": ac.callsign, "messages": ac.messages,
               "points": [{"t": t, "lat": la, "lon": lo, "alt_ft": al} for t, la, lo, al in ac.points],
               "velocity": [{"t": t, "v_east_kt": e, "v_north_kt": n, "vrate_fpm": vr} for t, e, n, vr in ac.velocity]}
        if frame is not None and st is not None and ac.points and ac.velocity:
            tx, rxp = frame(st.site), np.zeros(3)
            for p in rec["points"]:
                vv = min(ac.velocity, key=lambda q: abs(q[0] - p["t"]))
                pos = frame(geometry.Site("ac", p["lat"], p["lon"], p["alt_ft"] * FT))
                vel = np.array([vv[1] * KT, vv[2] * KT, vv[3] * FT / 60])
                b = geometry.bistatic(tx, rxp, pos, vel, st.freq_hz)
                p["excess_range_km"] = float(b["excess_range_m"][0] / 1e3)
                p["delay_us"] = float(b["excess_range_m"][0] / geometry.C * 1e6)
                p["doppler_hz"] = float(b["doppler_hz"][0])
            q = rec["points"][-1]
            print(f"       -> {st.call}: excess range {q['excess_range_km']:.2f} km, delay {q['delay_us']:.1f} us, "
                  f"Doppler {q['doppler_hz']:+.1f} Hz")
        out.append(rec)
    if a.json:
        a.json.write_text(json.dumps({"run": str(a.run), "fs": fs, "aircraft": out}, indent=1))
        print(f"wrote {a.json}")


if __name__ == "__main__":
    main()
