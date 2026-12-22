"""C2: bistatic geometry for Chicago FM illuminators and airport approaches.

For a receiver site (a parameter: we haven't picked one yet) this computes,
along an aircraft track, the bistatic excess range and Doppler the CAF will
see, plus an SNR estimate after coherent integration and the direct-path to
echo ratio the cancellation must handle. Use it to compare candidate sites
and stations, and to size the CAF (max range/Doppler).

Positions are WGS84 lat/lon/height converted to a local ENU frame at a
reference point (default: Willis Tower). Conventions match Radar Toolbox's
bistaticFreeSpacePath: excess range = R_tx->tgt + R_tgt->rx - baseline,
Doppler = -(dR1/dt + dR2/dt) / lambda (negative when the path lengthens).

Station data is from FCC records (see STATIONS); runway positions are
approximate (from the airport reference point): check FAA charts.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field

import numpy as np

C = 299_792_458.0
K_BOLTZ = 1.380649e-23
T0 = 290.0

# --- WGS84 ---
_A = 6378137.0
_E2 = 6.69437999014e-3


def lla_to_ecef(lat_deg, lon_deg, h_m):
    lat, lon = np.radians(lat_deg), np.radians(lon_deg)
    n = _A / np.sqrt(1 - _E2 * np.sin(lat) ** 2)
    return np.array([(n + h_m) * np.cos(lat) * np.cos(lon),
                     (n + h_m) * np.cos(lat) * np.sin(lon),
                     (n * (1 - _E2) + h_m) * np.sin(lat)])


@dataclass(frozen=True)
class Site:
    name: str
    lat: float
    lon: float
    h: float            # metres above the ellipsoid (approx. MSL + antenna height)

    def ecef(self):
        return lla_to_ecef(self.lat, self.lon, self.h)


class ENU:
    """Local east-north-up frame at a reference site."""

    def __init__(self, ref: Site):
        self.ref = ref
        lat, lon = np.radians(ref.lat), np.radians(ref.lon)
        self.R = np.array([[-np.sin(lon), np.cos(lon), 0],
                           [-np.sin(lat) * np.cos(lon), -np.sin(lat) * np.sin(lon), np.cos(lat)],
                           [np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)]])
        self.o = ref.ecef()

    def __call__(self, s: Site) -> np.ndarray:
        return self.R @ (s.ecef() - self.o)


# --- illuminators ---
# From the FCC contours API (geo.fcc.gov/api/contours/entity.json), retrieved
# 2026-12-19. Main licence records only (auxiliary "BX..." records skipped).
# Site h = antenna radiation centre above mean sea level (rcamsl).
WILLIS = Site("Willis Tower", 41.87892, -87.63561, 655)
HANCOCK = Site("Hancock Center", 41.89892, -87.62310, 606)

FM_BW, ATSC_BW = 150e3, 5.38e6      # occupied bandwidth: sets range resolution (c/B), not post-CPI SNR


@dataclass(frozen=True)
class Station:
    call: str
    freq_hz: int
    site: Site
    erp_w: float | None
    kind: str = "fm"                # "fm" or "atsc" (ATSC 1.0 8-VSB unless noted)
    note: str = ""

    @property
    def bandwidth_hz(self) -> float:
        return ATSC_BW if self.kind == "atsc" else FM_BW


def _w(h):  # Willis antenna at a given height
    return Site("Willis Tower", 41.87892, -87.63561, h)


def _h(h):
    return Site("Hancock Center", 41.89892, -87.62310, h)


_FM = [  # call, MHz, kW, site, FCC file number
    ("WBEZ", 91.5, 5.7, _h(605.7), "BLED-20101206AAE"),
    ("WPWX", 92.3, 50, Site("Hammond, IN", 41.63059, -87.52782, 333), "BMLH-20110815ACZ"),
    ("WXRT", 93.1, 6.7, _h(579), "BLH-19810930AF"),
    ("WLIT-FM", 93.9, 4.0, _w(663), "BMLH-20140908AEF"),
    ("WCHI-FM", 95.5, 5.3, _h(606), "BLH-20150622AFL"),
    ("WBBM-FM", 96.3, 3.3, _w(655), "BLH-20100517AFR"),
    ("WDRV", 97.1, 8.3, Site("Aon Center", 41.88503, -87.62172, 542), "BLH-20090921ABG"),
    ("WFMT", 98.7, 6.0, _w(651), "BMLH-20090415AAX"),
    ("WUSN", 99.5, 5.7, _h(606), "BLH-20030611AAT"),
    ("WSHE-FM", 100.3, 5.7, _h(606), "BLH-20030702AAW"),
    ("WKQX", 101.1, 5.7, _h(606), "BMLH-20110629BQS"),
    ("WTMX", 101.9, 4.2, _w(657), "BLH-20020722ABF"),
    ("WVAZ", 102.7, 3.8, _h(606), "BLH-20150622AFI"),
    ("WKSC-FM", 103.5, 4.3, _w(653), "BLH-20010413AAM"),
    ("WOJO", 105.1, 5.7, _h(606), "BLH-20030616ACT"),
    ("WCFS-FM", 105.9, 4.1, _w(661), "BMLH-20011101AAC"),
    ("WGCI-FM", 107.5, 3.7, _w(653), "BLH-20010413AAL"),
]
# UHF TV with post-repack (LMS) records only; centre = 470 + 6 (RF - 14) + 3 MHz.
# Stale pre-repack records (RF 38-51, e.g. WLS-TV, WTTW, WPWR, WSNS) are left out.
_TV = [  # call, RF channel, kW, site
    ("WMEU-CD", 18, 15, _w(650.2)),
    ("WGN-TV", 19, 645, _w(677.3)),
    ("WWME-CD", 20, 15, _w(623.4)),
    ("WJYS", 21, 140, _w(689.5)),
    ("WCIU-TV", 23, 1000, _w(653.4)),
    ("WEDE-CD", 28, 2.84, _w(625.4)),
    ("WCPX-TV", 34, 400, _w(689.5)),
    ("WGBO-DT", 35, 635, _h(583)),
]

STATIONS = {s.call: s for s in
            [Station(c, int(round(f * 1e6)), site, kw * 1e3, "fm", fn) for c, f, kw, site, fn in _FM]
            + [Station(c, (470 + 6 * (rf - 14) + 3) * 1_000_000, site, kw * 1e3, "atsc", f"RF {rf}")
               for c, rf, kw, site in _TV]}


# --- airports: runway thresholds approximated from the airport reference point ---
@dataclass(frozen=True)
class Approach:
    name: str
    threshold: Site      # touchdown point (approx.)
    course_deg: float    # true course flown on final (direction of travel)


ORD = Site("O'Hare", 41.9786, -87.9048, 205)
MDW = Site("Midway", 41.7868, -87.7522, 188)
APPROACHES = {a.name: a for a in [
    Approach("ORD-west-flow", ORD, 270.0),    # landing 27/28 L/C/R, arriving from the east
    Approach("ORD-east-flow", ORD, 90.0),     # landing 9/10, arriving from the west
    Approach("MDW-31C", MDW, 315.0),
    Approach("MDW-13C", MDW, 135.0),
]}


@dataclass
class Track:
    t: np.ndarray        # s
    pos: np.ndarray      # (n, 3) ENU m
    vel: np.ndarray      # (n, 3) ENU m/s


def final_approach(app: Approach, frame: ENU, start_km: float = 30.0, speed_mps: float = 75.0,
                   glide_deg: float = 3.0, dt: float = 1.0) -> Track:
    """Straight-in final from start_km out to touchdown on a constant glide path."""
    thr = frame(app.threshold)
    c = np.radians(app.course_deg)
    u = np.array([np.sin(c), np.cos(c), 0.0])          # horizontal direction of travel
    g = np.radians(glide_deg)
    v = speed_mps * np.array([u[0] * np.cos(g), u[1] * np.cos(g), -np.sin(g)])
    d0 = start_km * 1e3
    t = np.arange(0, d0 / (speed_mps * np.cos(g)), dt)
    start = thr - u * d0 + np.array([0, 0, d0 * np.tan(g)])
    pos = start + t[:, None] * v
    return Track(t, pos, np.broadcast_to(v, pos.shape).copy())


def bistatic(tx: np.ndarray, rx: np.ndarray, pos: np.ndarray, vel: np.ndarray, freq_hz: float) -> dict:
    """Excess range (m), Doppler (Hz), R1, R2 (m), bistatic angle (deg) for each target state."""
    pos, vel = np.atleast_2d(pos), np.atleast_2d(vel)
    r1v, r2v = pos - tx, pos - rx
    r1, r2 = np.linalg.norm(r1v, axis=1), np.linalg.norm(r2v, axis=1)
    rate = np.sum(r1v * vel, 1) / r1 + np.sum(r2v * vel, 1) / r2
    lam = C / freq_hz
    beta = np.degrees(np.arccos(np.clip(np.sum(r1v * r2v, 1) / (r1 * r2), -1, 1)))
    return {"excess_range_m": r1 + r2 - np.linalg.norm(tx - rx), "doppler_hz": -rate / lam,
            "r1_m": r1, "r2_m": r2, "baseline_m": float(np.linalg.norm(tx - rx)), "bistatic_angle_deg": beta}


def urban_noise_figure_db(freq_hz: float) -> float:
    """ITU-R P.372 man-made noise, 'city' curve: Fa = 76.8 - 27.7 log10(f/MHz) dB above kT0.

    The curve is specified to 250 MHz; at UHF this extrapolates to Fa ~ 0 dB, so
    the receiver noise figure (LinkBudget.rx_nf_db) dominates there.
    """
    return 76.8 - 27.7 * np.log10(freq_hz / 1e6)


@dataclass
class LinkBudget:
    erp_w: float
    rcs_m2: float = 10.0          # airliner, bistatic, FM band: order of 10-20 dBsm
    rx_gain_dbi: float = 7.0      # small Yagi on the surveillance channel
    noise_figure_db: float | None = None   # None = urban man-made noise + receiver NF
    rx_nf_db: float = 4.0         # receiver (AD9361 + LNA) noise figure
    bandwidth_hz: float = 150e3   # processed bandwidth (FM ~150 kHz; ATSC up to 5.38 MHz)
    cpi_s: float = 0.5
    losses_db: float = 6.0        # cabling, polarisation, processing


def budget(b: LinkBudget, r1, r2, baseline, freq_hz) -> dict:
    lam = C / freq_hz
    g = 10 ** (b.rx_gain_dbi / 10)
    loss = 10 ** (b.losses_db / 10)
    if b.noise_figure_db is None:     # external (man-made) + receiver noise factors add: F = Fa + Frx - 1
        nf = 10 * np.log10(10 ** (urban_noise_figure_db(freq_hz) / 10) + 10 ** (b.rx_nf_db / 10) - 1)
    else:
        nf = b.noise_figure_db
    noise = K_BOLTZ * T0 * 10 ** (nf / 10) * b.bandwidth_hz
    p_echo = b.erp_w * g * lam ** 2 * b.rcs_m2 / ((4 * np.pi) ** 3 * r1 ** 2 * r2 ** 2 * loss)
    p_direct = b.erp_w * g * lam ** 2 / ((4 * np.pi * baseline) ** 2 * loss)  # worst case: direct in main lobe
    gain = b.bandwidth_hz * b.cpi_s
    db = lambda x: 10 * np.log10(x)
    return {"snr_db": db(p_echo / noise * gain), "snr_single_sample_db": db(p_echo / noise),
            "direct_to_echo_db": db(p_direct / p_echo), "direct_snr_db": db(p_direct / noise),
            "integration_gain_db": db(gain), "noise_figure_db": nf}


def analyse(rx: Site, station: Station, approach: Approach, **kw) -> dict:
    frame = ENU(WILLIS)
    tx, rxp = frame(station.site), frame(rx)
    track = final_approach(approach, frame, **{k: v for k, v in kw.items() if k in
                                                ("start_km", "speed_mps", "glide_deg", "dt")})
    geo = bistatic(tx, rxp, track.pos, track.vel, station.freq_hz)
    out = {"t_s": track.t, **geo, "dist_to_touchdown_km": np.linalg.norm(
        track.pos[:, :2] - frame(approach.threshold)[:2], axis=1) / 1e3}
    if station.erp_w is not None:
        lb = {k: v for k, v in kw.items() if k in ("rcs_m2", "rx_gain_dbi", "cpi_s", "rx_nf_db")}
        lb["bandwidth_hz"] = kw.get("bandwidth_hz") or station.bandwidth_hz
        out.update(budget(LinkBudget(station.erp_w, **lb),
                          geo["r1_m"], geo["r2_m"], geo["baseline_m"], station.freq_hz))
    out["range_resolution_m"] = 299_792_458.0 / (kw.get("bandwidth_hz") or station.bandwidth_hz)
    return out


def summary(a: dict) -> dict:
    s = {"baseline_km": a["baseline_m"] / 1e3,
         "excess_range_km": [float(a["excess_range_m"].min() / 1e3), float(a["excess_range_m"].max() / 1e3)],
         "doppler_hz": [float(a["doppler_hz"].min()), float(a["doppler_hz"].max())],
         "bistatic_angle_deg": [float(a["bistatic_angle_deg"].min()), float(a["bistatic_angle_deg"].max())]}
    if "snr_db" in a:
        s["snr_db_after_cpi"] = [float(a["snr_db"].min()), float(a["snr_db"].max())]
        s["direct_to_echo_db"] = [float(a["direct_to_echo_db"].min()), float(a["direct_to_echo_db"].max())]
        s["noise_figure_db"] = float(a["noise_figure_db"])
    if "range_resolution_m" in a:
        s["range_resolution_m"] = float(a["range_resolution_m"])
    return s


def parse_site(s: str) -> Site:
    lat, lon, h = (float(v) for v in s.split(","))
    return Site("rx", lat, lon, h)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Bistatic geometry and link budget for a candidate receiver site.")
    ap.add_argument("--rx", type=parse_site, metavar="LAT,LON,H_M",
                    help="receiver site, height in m above sea level including the mast")
    ap.add_argument("--station", default="WBEZ", choices=sorted(STATIONS))
    ap.add_argument("--approach", default="ORD-west-flow", choices=sorted(APPROACHES))
    ap.add_argument("--start-km", type=float, default=30.0)
    ap.add_argument("--rcs", type=float, default=10.0, help="target RCS, m^2")
    ap.add_argument("--cpi", type=float, default=0.5)
    ap.add_argument("--bandwidth", type=float, help="processed bandwidth, Hz (default: FM 150 kHz, ATSC 5.38 MHz). "
                                                     "Sets range resolution only: post-CPI SNR is Pr*T/(kTF)")
    ap.add_argument("--list-stations", action="store_true")
    ap.add_argument("--plot", help="save range/Doppler/SNR vs time (needs the plot extra)")
    a = ap.parse_args(argv)
    if a.list_stations:
        for s in sorted(STATIONS.values(), key=lambda s: s.freq_hz):
            print(f"{s.call:8} {s.freq_hz / 1e6:7.1f} MHz {s.kind:4} {s.erp_w / 1e3:7.1f} kW  {s.site.name:15} "
                  f"{s.site.h:6.1f} m AMSL  {s.note}")
        return
    if a.rx is None:
        ap.error("--rx is required")
    st, app = STATIONS[a.station], APPROACHES[a.approach]
    res = analyse(a.rx, st, app, start_km=a.start_km, rcs_m2=a.rcs, cpi_s=a.cpi, bandwidth_hz=a.bandwidth)
    print(json.dumps({"station": st.call, "freq_mhz": st.freq_hz / 1e6, "tx": st.site.name,
                      "approach": app.name, **summary(res)}, indent=1))
    if a.plot:
        import matplotlib.pyplot as plt
        n = 3 if "snr_db" in res else 2
        fig, ax = plt.subplots(n, 1, figsize=(7, 2.4 * n), sharex=True)
        x = res["dist_to_touchdown_km"]
        ax[0].plot(x, res["excess_range_m"] / 1e3); ax[0].set_ylabel("excess range (km)")
        ax[1].plot(x, res["doppler_hz"]); ax[1].set_ylabel("Doppler (Hz)")
        if n == 3:
            ax[2].plot(x, res["snr_db"]); ax[2].axhline(13, ls="--", c="gray")
            ax[2].set_ylabel(f"SNR after {a.cpi:g} s (dB)")
        ax[-1].set_xlabel("distance to touchdown (km)"); ax[-1].invert_xaxis()
        ax[0].set_title(f"{st.call} ({st.site.name}) -> {app.name}, rx {a.rx.lat:.4f},{a.rx.lon:.4f}")
        for x_ in ax:
            x_.grid(alpha=0.3)
        fig.tight_layout(); fig.savefig(a.plot, dpi=120)
        print(f"wrote {a.plot}")


if __name__ == "__main__":
    main()
