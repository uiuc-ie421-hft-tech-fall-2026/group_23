"""I1 recordings: minimal SigMF writer/reader, one stream per file pair.

See docs/interfaces.md (I1). Gaps are not written; each contiguous run of
samples is a capture segment whose core:global_index is its stream index.
No dependency on sigmf-python, but the files it writes are plain SigMF 1.2.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

SIGMF_VERSION = "1.2.0"
EXTENSION = {"name": "plutoch", "version": "1.0.0", "optional": True}
DTYPES = {"ci16_le": np.dtype("<i2"), "ci8": np.dtype("i1"), "cf32_le": np.dtype("<f4")}


def stream_name(run_id: int, rx_id: int, channel_id: int | None) -> str:
    ch = "wb" if channel_id is None or channel_id == 0xFFFF else f"ch{channel_id}"
    return f"run{run_id}_rx{rx_id}_{ch}"


def recorder_id(tool: str) -> str:
    try:
        rev = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True,
                             text=True, check=True, cwd=Path(__file__).parent).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        rev = "unknown"
    return f"{tool} (git {rev})"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def global_meta(*, datatype: str, sample_rate: float, run: dict | None, rx_id: int,
                channel_id: int | None, sample_bits: int, device: dict, recorder: str,
                hw: str = "", rf: dict | None = None, iio: dict | None = None, **extra) -> dict:
    g = {
        "core:version": SIGMF_VERSION,
        "core:datatype": datatype,
        "core:sample_rate": sample_rate,
        "core:recorder": recorder,
        "core:extensions": [EXTENSION],
        "plutoch:run_id": run["run_id"] if run else None,
        "plutoch:rx_id": rx_id,
        "plutoch:channel_id": None if channel_id == 0xFFFF else channel_id,
        "plutoch:sample_bits": sample_bits,
        "plutoch:device": device,
    }
    if hw:
        g["core:hw"] = hw
    if run is not None:
        g["plutoch:run"] = run
    if rf is not None:
        g["plutoch:rf"] = rf
    if iio is not None:
        g["plutoch:iio"] = iio
    g.update(extra)
    return g


class Writer:
    """Append samples with their stream index; gaps start new capture segments."""

    def __init__(self, base: str | Path, global_fields: dict, frequency: float,
                 datetime_utc: str | None = None):
        self.base = Path(base)
        self.base.parent.mkdir(parents=True, exist_ok=True)
        self.meta = {"global": dict(global_fields), "captures": [], "annotations": []}
        dt = self.meta["global"]["core:datatype"]
        if dt not in DTYPES:
            raise ValueError(f"unsupported datatype {dt}")
        self.dtype = DTYPES[dt]
        self.frequency = frequency
        self.datetime = datetime_utc or utc_now()
        self.written = 0
        self.next_index: int | None = None
        self.lost = 0
        self._f = open(self.base.with_suffix(".sigmf-data"), "wb")

    def write(self, iq, global_index: int) -> None:
        a = np.asarray(iq)
        if np.iscomplexobj(a):
            a = np.stack([a.real, a.imag], axis=-1)
        if self.next_index is None or global_index != self.next_index:
            if self.next_index is not None:
                if global_index < self.next_index:
                    raise ValueError(f"index {global_index} goes backwards (expected {self.next_index})")
                self.lost += global_index - self.next_index
            seg = {"core:sample_start": self.written, "core:global_index": global_index,
                   "core:frequency": self.frequency}
            if not self.meta["captures"]:
                seg["core:datetime"] = self.datetime
            self.meta["captures"].append(seg)
        if self.dtype.kind == "i":
            info = np.iinfo(self.dtype)
            a = np.clip(np.rint(a), info.min, info.max)
        self._f.write(a.astype(self.dtype).tobytes())
        self.written += len(a)
        self.next_index = global_index + len(a)

    def annotate(self, sample_start: int, sample_count: int, **fields) -> None:
        self.meta["annotations"].append({"core:sample_start": sample_start,
                                         "core:sample_count": sample_count, **fields})

    def close(self) -> Path:
        if not self._f.closed:
            self._f.close()
            if not self.meta["captures"]:
                self.meta["captures"].append({"core:sample_start": 0, "core:frequency": self.frequency,
                                              "core:datetime": self.datetime})
            path = self.base.with_suffix(".sigmf-meta")
            path.write_text(json.dumps(self.meta, indent=2) + "\n")
        return self.base.with_suffix(".sigmf-meta")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


@dataclass
class Recording:
    meta: dict
    samples: np.ndarray          # complex64; zeros where samples were lost if zero_filled
    start_index: int             # stream index of samples[0]
    gaps: list[tuple[int, int]] = field(default_factory=list)  # (first missing index, count)

    @property
    def sample_rate(self) -> float:
        return self.meta["global"]["core:sample_rate"]


def read(base: str | Path, zero_fill: bool = True) -> Recording:
    base = Path(str(base).removesuffix(".sigmf-meta").removesuffix(".sigmf-data"))
    meta = json.loads(Path(f"{base}.sigmf-meta").read_text())
    dtype = DTYPES[meta["global"]["core:datatype"]]
    raw = np.fromfile(f"{base}.sigmf-data", dtype).reshape(-1, 2).astype(np.float32)
    data = (raw[:, 0] + 1j * raw[:, 1]).astype(np.complex64)
    caps = sorted(meta["captures"], key=lambda c: c["core:sample_start"])
    starts = [c["core:sample_start"] for c in caps] + [len(data)]
    gidx = [c.get("core:global_index", c["core:sample_start"]) for c in caps]
    gaps, pieces = [], []
    for i in range(len(caps)):
        if i:
            missing = gidx[i] - (gidx[i - 1] + starts[i] - starts[i - 1])
            if missing < 0:
                raise ValueError(f"capture {i} overlaps the previous one")
            if missing:
                gaps.append((gidx[i] - missing, missing))
                if zero_fill:
                    pieces.append(np.zeros(missing, np.complex64))
        pieces.append(data[starts[i]:starts[i + 1]])
    samples = np.concatenate(pieces) if pieces else data
    return Recording(meta, samples, gidx[0] if gidx else 0, gaps)
