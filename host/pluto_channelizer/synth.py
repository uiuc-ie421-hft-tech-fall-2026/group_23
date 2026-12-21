"""A1: synthetic FM scenes written as I1 (SigMF) recordings.

Signals are evaluated analytically at absolute sample times, so blocks join
seamlessly and echoes can have fractional delays. Two kinds of output:

- wideband: the AD9361's view at input_sample_rate_hz around the LO (input for B)
- channels: each selected station at baseband at output_sample_rate_hz, as an
  ideal channelizer would emit it (input for A's sender and for C)

On the surveillance receiver the direct path is attenuated and one echo per
station (delay, Doppler) is added, so C has a target to find.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import runcfg, sigmf_io


@dataclass
class Station:
    freq_hz: int
    level_dbfs: float = -12.0
    audio_hz: tuple[float, ...] = (1000.0, 3100.0)
    deviation_hz: float = 75e3
    audio_phase: tuple[float, ...] = ()   # per tone, radians; default 0
    audio_amp: tuple[float, ...] = ()     # per tone, fraction of deviation; default 1/n each

    @classmethod
    def noise_like(cls, freq_hz: int, level_dbfs: float = -12.0, tones: int = 48, seed: int = 0,
                   deviation_hz: float = 75e3) -> "Station":
        """Program-like audio: many random tones in 30 Hz-15 kHz at 0.35 RMS of full
        deviation (dense program material), so the ambiguity function has no periodic
        sidelobes and a realistic ~2-sample delay main lobe at 400 kS/s."""
        rng = np.random.default_rng([seed, freq_hz])
        f = rng.uniform(30, 15e3, tones)
        amp = (0.35 * np.sqrt(2 / tones),) * tones
        return cls(freq_hz, level_dbfs, tuple(f), deviation_hz, tuple(rng.uniform(0, 2 * np.pi, tones)), amp)

    def baseband(self, t: np.ndarray, offset_hz: float) -> np.ndarray:
        """FM with m(t) = sum of amp*sin(2 pi fa t + phi) at offset_hz from centre."""
        n = len(self.audio_hz)
        phis = self.audio_phase or (0.0,) * n
        amps = self.audio_amp or (1.0 / n,) * n
        phase = 2 * np.pi * offset_hz * t
        for fa, phi, w in zip(self.audio_hz, phis, amps):
            phase += w * self.deviation_hz / fa * (np.cos(phi) - np.cos(2 * np.pi * fa * t + phi))
        return 10 ** (self.level_dbfs / 20) * np.exp(1j * phase)


@dataclass
class Echo:
    delay_s: float = 50e-6        # bistatic excess delay (~15 km path difference)
    doppler_hz: float = 120.0
    level_db: float = -40.0       # relative to the direct signal


@dataclass
class MovingEcho:
    """Echo with a time-varying bistatic delay tau(t) (from pluto-geometry), interpolated.

    The complex envelope of a delayed passband signal is s(t - tau) * exp(-j 2 pi fc tau),
    so Doppler fd = -fc * dtau/dt comes out of the delay track itself.
    """
    t_s: np.ndarray               # sample times of the track (s, stream time)
    delay_s: np.ndarray           # bistatic excess delay at those times
    level_db: np.ndarray | float  # echo level relative to the station's direct signal

    def delay(self, t):
        return np.interp(t, self.t_s, self.delay_s)

    def gain(self, t):
        lv = np.interp(t, self.t_s, self.level_db) if np.ndim(self.level_db) else self.level_db
        return 10 ** (np.asarray(lv) / 20)


@dataclass
class Receiver:
    rx_id: int
    direct_db: float = 0.0        # direct-path gain into this antenna
    echo: Echo | None = None
    noise_dbfs: float = -60.0
    clutter: tuple[Echo, ...] = ()  # extra reflectors (static clutter: doppler_hz=0)
    moving: tuple[MovingEcho, ...] = ()


@dataclass
class Scene:
    """Generates one stream (one receiver; wideband or one channel) in blocks."""
    stations: list[Station]
    rx: Receiver
    sample_rate: float
    center_hz: float              # LO for wideband, the station for a channel
    seed: int = 0
    n0: int = 0
    _rng: np.random.Generator = field(init=False, repr=False)

    def __post_init__(self):
        self._rng = np.random.default_rng([self.seed, self.rx.rx_id, int(self.center_hz)])

    def next(self, n: int) -> np.ndarray:
        t = (self.n0 + np.arange(n)) / self.sample_rate
        x = np.zeros(n, np.complex128)
        g = 10 ** (self.rx.direct_db / 20)
        for s in self.stations:
            off = s.freq_hz - self.center_hz
            if abs(off) >= self.sample_rate / 2:
                continue
            x += g * s.baseband(t, off)
            for e in ((self.rx.echo,) if self.rx.echo else ()) + tuple(self.rx.clutter):
                x += (10 ** (e.level_db / 20) * s.baseband(t - e.delay_s, off)
                      * np.exp(2j * np.pi * e.doppler_hz * t))
            for m in self.rx.moving:
                tau = m.delay(t)
                x += m.gain(t) * s.baseband(t - tau, off) * np.exp(-2j * np.pi * s.freq_hz * tau)
        sigma = 10 ** (self.rx.noise_dbfs / 20) / np.sqrt(2)
        x += sigma * (self._rng.standard_normal(n) + 1j * self._rng.standard_normal(n))
        self.n0 += n
        return x


def quantize(x: np.ndarray, bits: int = 12) -> np.ndarray:
    """Full-scale complex float -> int16 (n, 2) with values in a bits-wide signed range."""
    fs = 2 ** (bits - 1)
    iq = np.stack([x.real, x.imag], axis=-1) * fs
    return np.clip(np.rint(iq), -fs, fs - 1).astype(np.int16)


def default_receivers(run: dict, echo: Echo | None = None) -> list[Receiver]:
    out = []
    for r in run["receivers"]:
        surv = r.get("role") == "surveillance"
        out.append(Receiver(r["rx_id"], direct_db=-20.0 if surv else 0.0,
                            echo=(echo or Echo()) if surv else None))
    return out


def channel_scenes(run: dict, stations: list[Station], receivers: list[Receiver], seed: int = 0):
    """{(rx_id, channel_id): Scene} at the channel output rate."""
    fs = run["output_sample_rate_hz"]
    return {(rx.rx_id, c["channel_id"]): Scene(stations, rx, fs, c["center_frequency_hz"], seed)
            for rx in receivers for c in run["selected_channels"]}


def synthetic_device(**params) -> dict:
    return {"board": "synthetic", "generator": "pluto_channelizer.synth", "params": params}


def write_recordings(outdir: Path, run: dict, stations: list[Station], receivers: list[Receiver],
                     seconds: float, wideband: bool, channels: bool, bits: int = 12,
                     block: int = 1 << 16, seed: int = 0) -> list[Path]:
    params = {"stations": [vars(s) for s in stations], "receivers": [
        {**vars(r), "echo": vars(r.echo) if r.echo else None} for r in receivers], "seed": seed}
    device = synthetic_device(**json.loads(json.dumps(params, default=list)))
    rec = sigmf_io.recorder_id("pluto-synth")
    jobs = []
    if wideband:
        for rx in receivers:
            jobs.append((rx.rx_id, None, Scene(stations, rx, run["input_sample_rate_hz"],
                                                run["center_frequency_hz"], seed)))
    if channels:
        jobs += [(rx, ch, sc) for (rx, ch), sc in channel_scenes(run, stations, receivers, seed).items()]
    paths = []
    # I1: one directory per run. Channel streams go in outdir with the FM run.json;
    # wideband streams are a raw (v2) run of their own in outdir/wideband.
    if channels:
        sigmf_io.write_run(outdir, run)
    if wideband:
        sigmf_io.write_run(outdir / "wideband", runcfg.raw_run(
            run["run_id"], run["center_frequency_hz"], run["input_sample_rate_hz"],
            receivers=run.get("receivers")))
    for rx_id, ch, scene in jobs:
        g = sigmf_io.global_meta(sample_rate=scene.sample_rate, run_id=run["run_id"], rx_id=rx_id,
                                 channel_id=ch, source="synthetic", adc_bits=bits, recorder=rec,
                                 hardware=device, hw="synthetic", generator=device["params"])
        base = (outdir if ch is not None else outdir / "wideband") / sigmf_io.stream_name(rx_id, ch)
        total = int(round(seconds * scene.sample_rate))
        with sigmf_io.Writer(base, g, scene.center_hz) as w:
            for start in range(0, total, block):
                w.write(quantize(scene.next(min(block, total - start)), bits), start)
        paths.append(base.with_suffix(".sigmf-meta"))
    return paths


def parse_station(s: str) -> Station:
    f, *rest = s.split(":")
    return Station(int(round(float(f) * 1e6)), *(float(v) for v in rest[:1]))


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Write synthetic FM recordings (SigMF, I1).")
    ap.add_argument("--run", type=Path, help="run.json (I2); default: LO 98.1, stations 99.1 and 97.1 MHz")
    ap.add_argument("--out", type=Path, default=Path("captures/synth"))
    ap.add_argument("--seconds", type=float, default=0.25)
    ap.add_argument("--station", action="append", default=[], metavar="MHZ[:DBFS]",
                    help="extra on-air station not in the run (e.g. adjacent-channel interferer)")
    ap.add_argument("--wideband", action="store_true", help="write wideband streams (input for B)")
    ap.add_argument("--channels", action="store_true", help="write per-channel streams (default)")
    ap.add_argument("--echo-delay-us", type=float, default=50.0)
    ap.add_argument("--echo-doppler-hz", type=float, default=120.0)
    ap.add_argument("--echo-db", type=float, default=-40.0)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args(argv)

    run = runcfg.load(a.run) if a.run else runcfg.make_run(1, 98_100_000, [99_100_000, 97_100_000])
    stations = [Station.noise_like(c["center_frequency_hz"], seed=a.seed) for c in run["selected_channels"]]
    stations += [parse_station(s) for s in a.station]
    echo = Echo(a.echo_delay_us * 1e-6, a.echo_doppler_hz, a.echo_db)
    a.out.mkdir(parents=True, exist_ok=True)
    for p in write_recordings(a.out, run, stations, default_receivers(run, echo), a.seconds,
                              a.wideband, a.channels or not a.wideband, seed=a.seed):
        print(p)


if __name__ == "__main__":
    main()
