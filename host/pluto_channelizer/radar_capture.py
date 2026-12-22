"""pluto-radar-capture: coherent RX1+RX2 capture from the Pluto+ to I1 (SigMF) recordings.

Writes a raw (JSON v2) run directory, `run<id>/` with `run.json`, `rx0_ch000` and
`rx1_ch000` (docs/interfaces.md, I1), with the
full I1 metadata: hardware identity, every RF setting, and a dump of every
readable IIO attribute (`pluto:hardware.iio`). Both RX share one sample clock, so
sample index n is the same instant on both files.

Overflow: libiio 0.x drops samples silently when the host can't keep up.
We can't see the drop, so buffers that took much longer than their duration
are recorded as `pluto:overflow_suspected` annotations; treat those
regions with suspicion. Keep the rate low (2.4 MS/s is plenty for one FM
station) and kernel buffers high.

Needs `uv sync --extra sdr` and the libiio system library.
"""

from __future__ import annotations

import argparse
import subprocess
import time
from pathlib import Path

import numpy as np

from . import runcfg, sigmf_io


def iio_dump(ctx) -> dict:
    """Every readable attribute in the IIO context, as strings."""
    out = {}
    if ctx is None:
        return out
    for k, v in getattr(ctx, "attrs", {}).items():
        out[f"context/{k}"] = str(v)
    for dev in ctx.devices:
        for name, a in dev.attrs.items():
            try:
                out[f"{dev.name}//{name}"] = a.value
            except Exception:                 # noqa: BLE001 - unreadable attrs are normal
                pass
        for ch in dev.channels:
            for name, a in ch.attrs.items():
                try:
                    out[f"{dev.name}/{ch.id}{'-out' if ch.output else ''}/{name}"] = a.value
                except Exception:             # noqa: BLE001
                    pass
    return out


def ssh_facts(host: str | None) -> dict:
    """Board facts only a shell can see. Needs key-based ssh as root; skipped if it fails."""
    if not host:
        return {}
    cmds = {"versions": "cat /opt/VERSIONS", "uname": "uname -r", "pss_idcode": "devmem 0xf8000530",
            "model": "tr '\\0' ' ' < /proc/device-tree/model"}
    out = {}
    for k, c in cmds.items():
        try:
            r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", f"root@{host}", c],
                               capture_output=True, text=True, timeout=15)
            if r.returncode == 0:
                out[k] = r.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            pass
    return out


SETTINGS = ("sample_rate", "rx_rf_bandwidth", "rx_lo", "rx_enabled_channels", "rx_buffer_size",
            "gain_control_mode_chan0", "gain_control_mode_chan1", "rx_hardwaregain_chan0", "rx_hardwaregain_chan1")


def _phy_port(sdr):
    phy = sdr.ctx.find_device("ad9361-phy") if getattr(sdr, "ctx", None) else None
    return phy.find_channel("voltage0", False).attrs["rf_port_select"] if phy is not None else None


def snapshot(sdr) -> dict:
    """The radio settings we change, so they can be put back (the board is shared)."""
    snap = {}
    for k in SETTINGS:
        try:
            v = getattr(sdr, k)
            snap[k] = list(v) if isinstance(v, (list, tuple)) else v
        except Exception:                                   # noqa: BLE001 - attribute missing on this build
            pass
    try:
        port = _phy_port(sdr)
        if port is not None:
            snap["rf_port_select"] = port.value
    except Exception:                                       # noqa: BLE001
        pass
    return snap


def restore(sdr, snap: dict) -> list[str]:
    """Put back what snapshot() saw. Manual gains only where the mode was manual. Returns failures."""
    failed = []
    if hasattr(sdr, "rx_destroy_buffer"):
        try:
            sdr.rx_destroy_buffer()
        except Exception:                                   # noqa: BLE001
            pass
    order = [k for k in SETTINGS if k in snap and not k.startswith("rx_hardwaregain")]
    for i in (0, 1):
        if snap.get(f"gain_control_mode_chan{i}") == "manual" and f"rx_hardwaregain_chan{i}" in snap:
            order.append(f"rx_hardwaregain_chan{i}")
    for k in order:
        try:
            setattr(sdr, k, snap[k])
        except Exception as e:                              # noqa: BLE001
            failed.append(f"{k}: {e}")
    if "rf_port_select" in snap:
        try:
            _phy_port(sdr).value = snap["rf_port_select"]
        except Exception as e:                              # noqa: BLE001
            failed.append(f"rf_port_select: {e}")
    return failed


def configure(sdr, *, fs: int, lo: int, bw: int, gain: list[float | None], port: str, buffer: int,
              kernel_buffers: int, rxs: tuple[int, ...] = (0, 1)) -> None:
    sdr.sample_rate = fs
    sdr.rx_rf_bandwidth = bw
    sdr.rx_lo = lo
    sdr.rx_enabled_channels = list(rxs)
    for i, g in enumerate(gain):
        if i not in rxs:
            continue
        setattr(sdr, f"gain_control_mode_chan{i}", "slow_attack" if g is None else "manual")
        if g is not None:
            setattr(sdr, f"rx_hardwaregain_chan{i}", g)
    sdr.rx_buffer_size = buffer
    phy = sdr.ctx.find_device("ad9361-phy") if getattr(sdr, "ctx", None) else None
    if phy is not None:
        phy.find_channel("voltage0", False).attrs["rf_port_select"].value = port
    try:
        sdr._rxadc.set_kernel_buffers_count(kernel_buffers)
    except AttributeError:
        pass


def rf_settings(sdr, iio: dict, refclk_source: str) -> dict:
    lo_range = iio.get("ad9361-phy/altvoltage0-out/frequency_available", "")
    rf = {}
    for i in range(2):
        rf[str(i)] = {
            "lo_hz": int(sdr.rx_lo), "sample_rate_hz": int(sdr.sample_rate),
            "rf_bandwidth_hz": int(sdr.rx_rf_bandwidth),
            "rf_port": iio.get(f"ad9361-phy/voltage{i}/rf_port_select"),
            "gain_control_mode": getattr(sdr, f"gain_control_mode_chan{i}"),
            "hardware_gain_db": float(getattr(sdr, f"rx_hardwaregain_chan{i}")),
            "bias_tee": None,
            "fir_enabled": iio.get("ad9361-phy/voltage0/filter_fir_en"),
            "lo_range_hz": lo_range, "refclk_source": refclk_source,
        }
    return rf


def device_info(iio: dict, ssh: dict, refclk_source: str) -> dict:
    return {"board": iio.get("context/hw_model", "Pluto+ (unknown model string)"),
            "serial": iio.get("context/hw_serial"), "fw_version": iio.get("context/fw_version"),
            "pss_idcode": ssh.get("pss_idcode"), "soc": "XC7Z020",
            "firmware": {"versions": ssh.get("versions"), "kernel": ssh.get("uname") or iio.get("context/local,kernel")},
            "model_string": ssh.get("model"), "refclk_source": refclk_source,
            "refclk_hz": None}


def capture(sdr, outdir: Path, seconds: float, run_id: int, device: dict, rf: dict, iio: dict,
            slow_factor: float = 1.5, progress=print, rxs: tuple[int, ...] = (0, 1), ram: bool = False) -> dict:
    """Record `seconds` from the enabled RX channels `rxs` into a raw run directory.

    ram: hold everything in memory and write after the last buffer, so disk speed can't
    stall the refill loop (use at high rates; 8 MS/s x 2 RX x 4 B = 64 MB/s).
    """
    fs = int(sdr.sample_rate)
    n_buf = int(sdr.rx_buffer_size)
    buf_s = n_buf / fs
    total = int(np.ceil(seconds * fs / n_buf))
    # I1: a raw (JSON v2) run directory, one rx{N}_ch000 stream per RX.
    roles = {0: {"rx_id": 0, "chain": "RX1", "role": "reference"}, 1: {"rx_id": 1, "chain": "RX2", "role": "surveillance"}}
    sigmf_io.write_run(outdir, runcfg.raw_run(run_id, int(sdr.rx_lo), fs, receivers=[roles[r] for r in rxs]))
    writers = []
    held = [[] for _ in rxs]
    for rx in rxs:
        g = sigmf_io.global_meta(sample_rate=fs, run_id=run_id, rx_id=rx, channel_id=None, source="pyadi-iio",
                                 adc_bits=12, hardware={**device, "iio": iio}, receiver=rf.get(str(rx)),
                                 recorder=sigmf_io.recorder_id("pluto-radar-capture"),
                                 hw=f"{device.get('board')} RX{rx + 1}")
        writers.append(sigmf_io.Writer(outdir / sigmf_io.stream_name(rx, None), g, int(sdr.rx_lo)))
    suspects = 0
    idx = 0
    p_sum = [0.0] * len(rxs)
    peak = [0.0] * len(rxs)
    t_prev = time.perf_counter()
    for b in range(total):
        data = sdr.rx()
        if not isinstance(data, (list, tuple)):             # pyadi returns a bare array for one channel
            data = [data]
        now = time.perf_counter()
        if b and now - t_prev > slow_factor * buf_s:
            suspects += 1
            for w in writers:
                w.annotate(idx, n_buf, overflow_suspected=True, refill_s=round(now - t_prev, 4))
        t_prev = now
        for i, w in enumerate(writers):
            d = np.asarray(data[i])
            p_sum[i] += float(np.mean(np.abs(d) ** 2))
            peak[i] = max(peak[i], float(np.max(np.abs(d.real)).item() if d.size else 0),
                          float(np.max(np.abs(d.imag)).item() if d.size else 0))
            if ram:
                held[i].append(d.copy())
            else:
                w.write(d, idx)
        idx += n_buf
        if progress and b % max(1, int(1 / buf_s)) == 0:
            progress(f"{idx / fs:6.1f} s captured, {suspects} slow buffers")
    fsq = 2048.0 ** 2                          # 12-bit full scale, per I or Q
    if ram:
        for i, w in enumerate(writers):
            at = 0
            for d in held[i]:
                w.write(d, at)
                at += len(d)
        held = None
    level = {f"rx{rx}": {"rms_dbfs": round(10 * np.log10(max(p_sum[i] / max(total, 1), 1e-12) / (2 * fsq)), 1),
                         "peak_dbfs": round(20 * np.log10(max(peak[i], 1e-6) / 2048.0), 1)} for i, rx in enumerate(rxs)}
    for i, (rx, w) in enumerate(zip(rxs, writers)):
        w.meta["global"]["pluto:capture"] = {"buffer_size": n_buf, "buffers": total, "slow_buffers": suspects,
                                             "slow_factor": slow_factor, "in_ram": ram, **level[f"rx{rx}"]}
    paths = [w.close() for w in writers]
    return {"paths": [str(p) for p in paths], "samples": idx, "seconds": idx / fs, "slow_buffers": suspects,
            "level": level}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--uri", default="ip:10.30.200.47", help="libiio URI of the board (as seen from hft02; DHCP)")
    ap.add_argument("--ssh-host", help="also read /opt/VERSIONS and PSS_IDCODE over ssh (key auth)")
    ap.add_argument("--lo", type=float, default=100.0, help="RX LO in MHz (e.g. the station, or 0.7 MHz off it)")
    ap.add_argument("--rate", type=float, default=2.4, help="MS/s per channel (2.4 -> narrows to 400 kS/s by 6)")
    ap.add_argument("--bw", type=float, help="RF bandwidth MHz (default: 0.8 x rate)")
    ap.add_argument("--gain", nargs=2, default=["40", "40"], metavar=("RX1", "RX2"),
                    help="dB per RX, or 'agc'")
    ap.add_argument("--port", default="A_BALANCED")
    ap.add_argument("--seconds", type=float, default=10.0)
    ap.add_argument("--buffer", type=int, default=1 << 18)
    ap.add_argument("--kernel-buffers", type=int, default=8)
    ap.add_argument("--refclk", default="unknown", help="e.g. tcxo-40MHz, ext-10MHz-rubidium")
    ap.add_argument("--out", type=Path, default=Path("captures"))
    ap.add_argument("--probe-only", action="store_true", help="dump identity/settings JSON and exit")
    ap.add_argument("--rx", choices=["both", "1", "2"], default="both", help="which RX chains to record")
    ap.add_argument("--ram", action="store_true", help="buffer in memory, write at the end (high rates)")
    ap.add_argument("--no-restore", action="store_true",
                    help="leave the radio as configured (default: put back the settings found, the board is shared)")
    a = ap.parse_args(argv)

    import json

    import adi  # pyadi-iio (uv sync --extra sdr)

    sdr = adi.ad9361(uri=a.uri)
    if a.probe_only:                      # read-only: don't touch the radio's settings
        iio = iio_dump(sdr.ctx)
        ssh = ssh_facts(a.ssh_host)
        print(json.dumps({"device": device_info(iio, ssh, a.refclk), "rf": rf_settings(sdr, iio, a.refclk),
                          "iio": iio}, indent=1))
        return
    fs = int(round(a.rate * 1e6))
    gains = [None if g == "agc" else float(g) for g in a.gain]
    rxs = {"both": (0, 1), "1": (0,), "2": (1,)}[a.rx]
    snap = snapshot(sdr)
    print("radio settings before capture:", json.dumps(snap))
    try:
        configure(sdr, fs=fs, lo=int(round(a.lo * 1e6)), bw=int(round((a.bw or 0.8 * a.rate) * 1e6)),
                  gain=gains, port=a.port, buffer=a.buffer, kernel_buffers=a.kernel_buffers, rxs=rxs)
        iio = iio_dump(sdr.ctx)
        ssh = ssh_facts(a.ssh_host)
        dev = device_info(iio, ssh, a.refclk)
        rf = rf_settings(sdr, iio, a.refclk)
        run_id = int(time.time()) & 0xFFFFFFFF
        res = capture(sdr, a.out / f"run{run_id}", a.seconds, run_id, dev, rf, iio, rxs=rxs, ram=a.ram)
        print(json.dumps(res, indent=1))
    finally:
        if not a.no_restore:
            bad = restore(sdr, snap)
            print("restored radio settings" + (f"; FAILED: {bad}" if bad else f" (LO {snap.get('rx_lo')}, "
                                                                        f"{snap.get('sample_rate')} S/s)"))


if __name__ == "__main__":
    main()