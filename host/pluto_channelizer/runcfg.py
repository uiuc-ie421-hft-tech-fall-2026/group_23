"""I2 run configuration (run.json): load, build and validate.

See docs/interfaces.md (I2). Channel k is centred at LO + k*fs/M for k < M/2
and LO + (k-M)*fs/M for k > M/2 (FFT order, as in pfb.py).
"""

from __future__ import annotations

import json
from pathlib import Path

BASE = ("format_version", "run_id", "center_frequency_hz", "input_sample_rate_hz")
REQUIRED = BASE + ("num_bins", "oversampling_factor", "output_sample_rate_hz", "selected_channels")
ENCODINGS = ("ci16_le", "ci12_packed_le", "ci8")


def mode(run: dict) -> str:
    return run.get("mode", "fm")


def encoding(run: dict) -> str:
    return run.get("wire_encoding", "ci16_le")


def raw_run(run_id: int, center_hz: int, fs: int, wire_encoding: str = "ci16_le",
            receivers: list[dict] | None = None) -> dict:
    """JSON v2 raw profile: one unchannelized stream per RX, channel 0 on disk, 0xFFFF on the wire."""
    run = {"format_version": 2, "run_id": run_id, "mode": "raw", "center_frequency_hz": center_hz,
           "input_sample_rate_hz": fs, "wire_encoding": wire_encoding}
    if receivers:
        run["receivers"] = receivers
    validate(run)
    return run


def stream_rate(run: dict, channel_id: int) -> int:
    if mode(run) == "raw" or channel_id == 0xFFFF:
        return run["input_sample_rate_hz"]
    return run["output_sample_rate_hz"]


def stream_frequency(run: dict, channel_id: int) -> int | None:
    if mode(run) == "raw" or channel_id == 0xFFFF:
        return run["center_frequency_hz"]
    return next((c["center_frequency_hz"] for c in run["selected_channels"] if c["channel_id"] == channel_id), None)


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
    missing = [k for k in BASE if k not in run]
    if missing:
        raise ValueError(f"run.json missing {missing}")
    v = run["format_version"]
    if v not in (1, 2):
        raise ValueError(f"unsupported format_version {v}")
    if v == 2 and ("mode" not in run or "wire_encoding" not in run):
        raise ValueError("format_version 2 requires mode and wire_encoding")
    if encoding(run) not in ENCODINGS:
        raise ValueError(f"unknown wire_encoding {encoding(run)!r}")
    if mode(run) not in ("fm", "raw") or (mode(run) == "raw" and v != 2):
        raise ValueError(f"mode {mode(run)!r} needs format_version 2 (raw) or is unknown")
    ints = BASE if mode(run) == "raw" else REQUIRED[:7]
    for k in ints:
        if not isinstance(run.get(k), int) or isinstance(run.get(k), bool):
            errs.append(f"{k} must be an integer")
    if "receivers" in run:
        rx_ids = [r.get("rx_id") for r in run["receivers"]]
        if not rx_ids or len(set(rx_ids)) != len(rx_ids) or not all(
                isinstance(r, int) and 0 <= r < 256 for r in rx_ids):
            errs.append("receivers need unique integer rx_id in 0..255")
    if errs:
        raise ValueError("; ".join(errs))
    if mode(run) == "raw":
        return warns
    missing = [k for k in REQUIRED if k not in run]
    if missing:
        raise ValueError(f"run.json missing {missing}")
    fs, m, os_ = run["input_sample_rate_hz"], run["num_bins"], run["oversampling_factor"]
    lo = run["center_frequency_hz"]
    if m <= 0 or fs % m:
        errs.append("input_sample_rate_hz must be divisible by num_bins")
    elif fs * os_ % m or run["output_sample_rate_hz"] != fs * os_ // m:
        errs.append(f"output_sample_rate_hz should be {fs * os_ / m:g}")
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
