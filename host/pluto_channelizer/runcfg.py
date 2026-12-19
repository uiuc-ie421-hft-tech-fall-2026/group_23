"""I2 run configuration (run.json): load, build and validate.

See docs/interfaces.md (I2). Channel k is centred at LO + k*fs/M for k < M/2
and LO + (k-M)*fs/M for k > M/2 (FFT order, as in pfb.py).
"""

from __future__ import annotations

import json
from pathlib import Path

REQUIRED = ("format_version", "run_id", "center_frequency_hz", "input_sample_rate_hz",
            "num_bins", "oversampling_factor", "output_sample_rate_hz", "receivers",
            "selected_channels")


def bin_offset_hz(channel_id: int, fs: int, m: int) -> int:
    k = channel_id if channel_id < m // 2 else channel_id - m
    return k * fs // m


def bin_for_frequency(freq_hz: int, center_hz: int, fs: int, m: int) -> int:
    spacing = fs // m
    off = freq_hz - center_hz
    if off % spacing:
        raise ValueError(f"{freq_hz} Hz is not on a bin centre ({spacing} Hz grid from {center_hz})")
    return (off // spacing) % m


def make_run(run_id: int, center_hz: int, stations_hz: list[int], fs: int = 25_600_000,
             m: int = 128, oversampling: int = 2, roles: tuple[str, ...] = ("reference", "surveillance")) -> dict:
    run = {
        "format_version": 1,
        "run_id": run_id,
        "center_frequency_hz": center_hz,
        "input_sample_rate_hz": fs,
        "num_bins": m,
        "oversampling_factor": oversampling,
        "output_sample_rate_hz": fs * oversampling // m,
        "receivers": [{"rx_id": i, "chain": f"RX{i + 1}", "role": r} for i, r in enumerate(roles)],
        "selected_channels": [{"channel_id": bin_for_frequency(f, center_hz, fs, m),
                               "center_frequency_hz": f} for f in stations_hz],
    }
    validate(run)
    return run


def validate(run: dict) -> list[str]:
    """Return warnings; raise ValueError listing every hard error."""
    errs, warns = [], []
    missing = [k for k in REQUIRED if k not in run]
    if missing:
        raise ValueError(f"run.json missing {missing}")
    for k in REQUIRED[:7]:
        if not isinstance(run[k], int) or isinstance(run[k], bool):
            errs.append(f"{k} must be an integer")
    if errs:
        raise ValueError("; ".join(errs))
    if run["format_version"] != 1:
        errs.append(f"unsupported format_version {run['format_version']}")
    fs, m, os_ = run["input_sample_rate_hz"], run["num_bins"], run["oversampling_factor"]
    lo = run["center_frequency_hz"]
    if m <= 0 or fs % m:
        errs.append("input_sample_rate_hz must be divisible by num_bins")
    elif fs * os_ % m or run["output_sample_rate_hz"] != fs * os_ // m:
        errs.append(f"output_sample_rate_hz should be {fs * os_ / m:g}")
    rx_ids = [r.get("rx_id") for r in run["receivers"]]
    if not rx_ids or len(set(rx_ids)) != len(rx_ids) or not all(isinstance(r, int) and 0 <= r < 256 for r in rx_ids):
        errs.append("receivers need unique integer rx_id in 0..255")
    ids = [c.get("channel_id") for c in run["selected_channels"]]
    if len(set(ids)) != len(ids):
        errs.append("duplicate channel_id")
    for c in run["selected_channels"]:
        k, f = c.get("channel_id"), c.get("center_frequency_hz")
        if not isinstance(k, int) or not 0 <= k < m:
            errs.append(f"channel_id {k} outside 0..{m - 1}")
            continue
        if k == m // 2:
            errs.append(f"channel_id {k} is the Nyquist bin")
            continue
        if m and not fs % m and f != lo + bin_offset_hz(k, fs, m):
            errs.append(f"channel {k} is at {lo + bin_offset_hz(k, fs, m)} Hz, not {f}")
        elif abs(f - lo) > 0.4 * fs:
            warns.append(f"channel {k} ({f} Hz) is near the band edge; expect analog roll-off")
    if errs:
        raise ValueError("; ".join(errs))
    return warns


def load(path: str | Path) -> dict:
    run = json.loads(Path(path).read_text())
    validate(run)
    return run


def save(run: dict, path: str | Path) -> None:
    validate(run)
    Path(path).write_text(json.dumps(run, indent=2) + "\n")
