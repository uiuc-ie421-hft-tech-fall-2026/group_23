"""C3d: track CAF detections across CPIs.

State per track: bistatic excess range R (m) and its rate v = dR/dt (m/s).
Each detection measures both: R from delay, v = -lambda * fd from Doppler,
so a constant-velocity Kalman filter with H = I is enough. Association is
nearest neighbour inside a chi-square gate. Tracks are confirmed after
M hits in the last N scans and dropped after a run of misses.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

C = 299_792_458.0


@dataclass
class TrackerConfig:
    dt: float                         # s between scans (CPI step)
    wavelength_m: float
    sigma_r_m: float = 400.0          # measurement noise: ~ half a 750 m range cell
    sigma_v_mps: float = 3.0          # ~ one Doppler cell (2 Hz) at 3 m
    accel_mps2: float = 2.0           # process noise (manoeuvre)
    gate_chi2: float = 13.8           # 99.9 % for 2 dof
    confirm_m: int = 3
    confirm_n: int = 4
    max_misses: int = 3


@dataclass
class Track:
    id: int
    x: np.ndarray                     # [R, v]
    P: np.ndarray
    hits: list[bool] = field(default_factory=list)
    misses: int = 0
    confirmed: bool = False
    history: list[tuple[float, float, float]] = field(default_factory=list)  # (t, R, v)


class Tracker:
    def __init__(self, cfg: TrackerConfig):
        self.cfg = cfg
        dt, q = cfg.dt, cfg.accel_mps2 ** 2
        self.F = np.array([[1, dt], [0, 1]])
        self.Q = q * np.array([[dt ** 4 / 4, dt ** 3 / 2], [dt ** 3 / 2, dt ** 2]])
        self.R = np.diag([cfg.sigma_r_m ** 2, cfg.sigma_v_mps ** 2])
        self.tracks: list[Track] = []
        self.dead: list[Track] = []
        self._next = 1

    def measurement(self, det: dict) -> np.ndarray:
        return np.array([det["bistatic_range_km"] * 1e3, -self.cfg.wavelength_m * det["doppler_hz"]])

    def step(self, t: float, detections: list[dict]) -> None:
        z = [self.measurement(d) for d in detections]
        used = set()
        for tr in self.tracks:                       # predict
            tr.x = self.F @ tr.x
            tr.P = self.F @ tr.P @ self.F.T + self.Q
        for tr in sorted(self.tracks, key=lambda tr: -int(tr.confirmed)):   # confirmed tracks pick first
            S = tr.P + self.R
            Si = np.linalg.inv(S)
            best, bd = None, self.cfg.gate_chi2
            for i, zi in enumerate(z):
                if i in used:
                    continue
                y = zi - tr.x
                d = float(y @ Si @ y)
                if d < bd:
                    best, bd = i, d
            if best is None:
                tr.hits.append(False)
                tr.misses += 1
            else:
                used.add(best)
                K = tr.P @ Si
                tr.x = tr.x + K @ (z[best] - tr.x)
                tr.P = (np.eye(2) - K) @ tr.P
                tr.hits.append(True)
                tr.misses = 0
            tr.hits = tr.hits[-self.cfg.confirm_n:]
            if not tr.confirmed and sum(tr.hits) >= self.cfg.confirm_m:
                tr.confirmed = True
            tr.history.append((t, float(tr.x[0]), float(tr.x[1])))
        keep = []
        for tr in self.tracks:
            limit = self.cfg.max_misses if tr.confirmed else self.cfg.confirm_n - self.cfg.confirm_m + 1
            (keep if tr.misses < limit else self.dead).append(tr)
        self.tracks = keep
        for i, zi in enumerate(z):                    # new tentative tracks
            if i not in used:
                self.tracks.append(Track(self._next, zi.copy(), self.R * 4, [True],
                                         history=[(t, float(zi[0]), float(zi[1]))]))
                self._next += 1

    def confirmed(self) -> list[Track]:
        return [t for t in self.tracks + self.dead if t.confirmed]
