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

Station and runway data are approximate (see STATIONS/AIRPORTS notes);
check FCC LMS and FAA charts before relying on them.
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


# --- illuminators: antenna sites and stations (ERP None = not looked up yet) ---
WILLIS = Site("Willis Tower", 41.8789, -87.6359, 180 + 520)     # ground ~180 m MSL, antennas ~520 m up
HANCOCK = Site("Hancock Center", 41.8988, -87.6229, 180 + 440)


@dataclass(frozen=True)
class Station:
    call: str
    freq_hz: int
    site: Site
    erp_w: float | None
    note: str = ""


STATIONS = {s.call: s for s in [
    Station("WBBM-FM", 96_300_000, WILLIS, 3300, "ERP per Wikipedia"),
    Station("WGCI-FM", 107_500_000, WILLIS, 3700, "ERP per Wikipedia"),
    Station("WBEZ", 91_500_000, HANCOCK, 5700, "ERP per Wikipedia"),
    Station("WLIT-FM", 93_900_000, WILLIS, None),
    Station("WLS-FM", 94_700_000, WILLIS, None),
    Station("WFMT", 98_700_000, WILLIS, None),
    Station("WKSC-FM", 103_500_000, WILLIS, None),
    Station("WXRT", 93_100_000, HANCOCK, None),
    Station("WKQX", 101_100_000, HANCOCK, None),
]}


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
    """ITU-R P.372 man-made noise, 'city' curve: Fa = 76.8 - 27.7 log10(f/MHz) dB above kT0."""
    return 76.8 - 27.7 * np.log10(freq_hz / 1e6)


@dataclass
class LinkBudget:
    erp_w: float
    rcs_m2: float = 10.0          # airliner, bistatic, FM band: order of 10-20 dBsm
    rx_gain_dbi: float = 7.0      # small Yagi on the surveillance channel
    noise_figure_db: float | None = None   # None = urban man-made noise at freq
    bandwidth_hz: float = 150e3   # occupied FM bandwidth
    cpi_s: float = 0.5
    losses_db: float = 6.0        # cabling, polarisation, processing


def budget(b: LinkBudget, r1, r2, baseline, freq_hz) -> dict:
    lam = C / freq_hz
    g = 10 ** (b.rx_gain_dbi / 10)
    loss = 10 ** (b.losses_db / 10)
    nf = urban_noise_figure_db(freq_hz) if b.noise_figure_db is None else b.noise_figure_db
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
        out.update(budget(LinkBudget(station.erp_w, **{k: v for k, v in kw.items() if k in
                                                         ("rcs_m2", "rx_gain_dbi", "cpi_s")}),
                          geo["r1_m"], geo["r2_m"], geo["baseline_m"], station.freq_hz))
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
    return s


def parse_site(s: str) -> Site:
    lat, lon, h = (float(v) for v in s.split(","))
    return Site("rx", lat, lon, h)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Bistatic geometry and link budget for a candidate receiver site.")
    ap.add_argument("--rx", required=True, type=parse_site, metavar="LAT,LON,H_M",
                    help="receiver site, height in m above sea level including the mast")
    ap.add_argument("--station", default="WBEZ", choices=sorted(STATIONS))
    ap.add_argument("--approach", default="ORD-west-flow", choices=sorted(APPROACHES))
    ap.add_argument("--start-km", type=float, default=30.0)
    ap.add_argument("--rcs", type=float, default=10.0, help="target RCS, m^2")
    ap.add_argument("--cpi", type=float, default=0.5)
    ap.add_argument("--plot", help="save range/Doppler/SNR vs time (needs the plot extra)")
    a = ap.parse_args(argv)
    st, app = STATIONS[a.station], APPROACHES[a.approach]
    res = analyse(a.rx, st, app, start_km=a.start_km, rcs_m2=a.rcs, cpi_s=a.cpi)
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
