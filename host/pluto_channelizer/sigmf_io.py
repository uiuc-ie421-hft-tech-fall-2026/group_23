"""I1 recordings: SigMF, one stream per file pair, in a run directory.

See docs/interfaces.md (I1). This follows the team layout on
`oviyan/iq-streaming-and-capture`: a recording is a directory with
`run.json` and one `rx{rx}_ch{channel:03d}` pair per stream, always
`ci16_le` on disk, with project fields under the `pluto:` namespace.
Raw (wideband) streams are local channel 0 (`ch000`), while the wire uses
channel 0xFFFF. Gaps are not written: each contiguous run of samples is a
capture segment whose `core:global_index` is its stream index.

Two APIs share this module: `Writer`/`read` (radar and link tools) and
`write_meta`/`read_iq` (the capture, stream and benchmark tools), which use
`config.Run`. Both write the same on-disk layout.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .config import Run

SIGMF_VERSION = "1.2.6"
NS = "pluto"
EXTENSION = {"name": NS, "version": "1.0.0", "optional": True}
WIDEBAND = 0xFFFF
DTYPE = np.dtype("<i2")      # the only on-disk datatype: ci16_le


def local_channel(channel_id: int | None) -> int:
    """Wire channel -> file channel: raw/wideband streams are stored as channel 0."""
    return 0 if channel_id is None or channel_id == WIDEBAND else channel_id


def stream_name(rx_id: int, channel_id: int | None) -> str:
    return f"rx{rx_id}_ch{local_channel(channel_id):03d}"


def recorder_id(tool: str) -> str:
    try:
        rev = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True,
                             text=True, check=True, cwd=Path(__file__).parent).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        rev = "unknown"
    return f"{tool} (git {rev})"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def key(name: str) -> str:
    return name if ":" in name else f"{NS}:{name}"


def global_meta(*, sample_rate: float, run_id: int | None, rx_id: int, channel_id: int | None,
                source: str, recorder: str, adc_bits: int | None = None, wire_encoding: str = "ci16_le",
                hardware: dict | None = None, receiver: dict | None = None, capture: dict | None = None,
                hw: str = "", **extra) -> dict:
    """SigMF global object. Extra keyword fields go under pluto: unless already namespaced."""
    g = {
        "core:version": SIGMF_VERSION,
        "core:datatype": "ci16_le",
        "core:sample_rate": sample_rate,
        "core:recorder": recorder,
        "core:extensions": [EXTENSION],
        "pluto:run_id": run_id,
        "pluto:rx_id": rx_id,
        "pluto:channel_id": local_channel(channel_id),
        "pluto:source": source,
        "pluto:wire_encoding": wire_encoding,
        "pluto:adc_bits": adc_bits,
        "pluto:hardware": hardware,
        "pluto:receiver": receiver,
        "pluto:capture": capture,
    }
    if hw:
        g["core:hw"] = hw
    g.update({key(k): v for k, v in extra.items()})
    return {k: v for k, v in g.items() if v is not None or k in ("pluto:run_id",)}


def write_run(directory: str | Path, run: dict) -> Path:
    """Put the run description next to the streams (every recording directory has one)."""
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    p = d / "run.json"
    p.write_text(json.dumps(run, indent=2) + "\n")
    return p


class Writer:
    """Append samples with their stream index; gaps start new capture segments."""

    def __init__(self, base: str | Path, global_fields: dict, frequency: float | None,
                 datetime_utc: str | None = None):
        self.base = Path(base)
        self.base.parent.mkdir(parents=True, exist_ok=True)
        self.meta = {"global": dict(global_fields), "captures": [], "annotations": []}
        if self.meta["global"].get("core:datatype", "ci16_le") != "ci16_le":
            raise ValueError("I1 files are ci16_le on disk")
        self.meta["global"]["core:datatype"] = "ci16_le"
        self.frequency = frequency
        self.datetime = datetime_utc or utc_now()
        self.written = 0
        self.next_index: int | None = None
        self.lost = 0
        self._f = open(self.base.with_suffix(".sigmf-data"), "wb")

    def _segment(self, start: int, index: int) -> dict:
        seg = {"core:sample_start": start, "core:global_index": index}
        if self.frequency is not None:
            seg["core:frequency"] = self.frequency
        if not self.meta["captures"]:
            seg["core:datetime"] = self.datetime
        return seg

    def write(self, iq, global_index: int) -> None:
        a = np.asarray(iq)
        if np.iscomplexobj(a):
            a = np.stack([a.real, a.imag], axis=-1)
        if self.next_index is None or global_index != self.next_index:
            if self.next_index is not None:
                if global_index < self.next_index:
                    raise ValueError(f"index {global_index} goes backwards (expected {self.next_index})")
                self.lost += global_index - self.next_index
            self.meta["captures"].append(self._segment(self.written, global_index))
        info = np.iinfo(DTYPE)
        self._f.write(np.clip(np.rint(a), info.min, info.max).astype(DTYPE).tobytes())
        self.written += len(a)
        self.next_index = global_index + len(a)

    def annotate(self, sample_start: int, sample_count: int, **fields) -> None:
        self.meta["annotations"].append({"core:sample_start": sample_start, "core:sample_count": sample_count,
                                         **{key(k): v for k, v in fields.items()}})

    def close(self) -> Path:
        if not self._f.closed:
            self._f.close()
            if not self.meta["captures"]:
                self.meta["captures"].append(self._segment(0, 0))
            if self.lost:
                self.meta["global"]["pluto:missing_samples"] = self.lost
            path = self.base.with_suffix(".sigmf-meta")
            path.write_text(json.dumps(self.meta, indent=2, allow_nan=False) + "\n")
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
    run: dict | None = None      # run.json from the recording directory, if present

    @property
    def sample_rate(self) -> float:
        return self.meta["global"]["core:sample_rate"]

    @property
    def frequency(self) -> float | None:
        f = self.meta["captures"][0].get("core:frequency") if self.meta["captures"] else None
        if f is None and self.run:
            ch = self.meta["global"].get("pluto:channel_id", 0)
            f = next((c["center_frequency_hz"] for c in self.run.get("selected_channels", [])
                      if c["channel_id"] == ch), self.run.get("center_frequency_hz"))
        return f


def read(base: str | Path, zero_fill: bool = True) -> Recording:
    base = Path(str(base).removesuffix(".sigmf-meta").removesuffix(".sigmf-data"))
    meta = json.loads(Path(f"{base}.sigmf-meta").read_text())
    if meta["global"].get("core:datatype") != "ci16_le":
        raise ValueError(f"{base}: expected ci16_le, got {meta['global'].get('core:datatype')}")
    raw = np.fromfile(f"{base}.sigmf-data", DTYPE).reshape(-1, 2).astype(np.float32)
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
    run_path = base.parent / "run.json"
    run = json.loads(run_path.read_text()) if run_path.exists() else None
    return Recording(meta, samples, gidx[0] if gidx else 0, gaps, run)


# Team-tool API (config.Run based); same layout as Writer above.

def stem(root, rx, channel):
    return Path(root) / f"rx{rx}_ch{channel:03d}"


def write_meta(root, run: Run, rx, channel, *, source, segments=((0, 0),), **extra):
    """Each segment maps a position in the file to a sample index in the run."""
    base = stem(root, rx, channel)
    fields = {
        "core:version": "1.2.6",
        "core:datatype": "ci16_le",
        "core:sample_rate": run.rate,
        "core:extensions": [{"name": "pluto", "version": "1.0.0", "optional": True}],
        "pluto:run_id": run.id,
        "pluto:rx_id": rx,
        "pluto:channel_id": channel,
        "pluto:source": source,
        "pluto:wire_encoding": run.encoding,
        **{f"pluto:{key}": val for key, val in extra.items() if val is not None},
    }
    captures = [{"core:sample_start": start, "core:global_index": index,
                 "core:frequency": run.channels[channel]} for start, index in segments]
    meta = {"global": fields, "captures": captures, "annotations": []}
    base.with_suffix(".sigmf-meta").write_text(json.dumps(meta, indent=2, allow_nan=False) + "\n")


def read_iq(base):
    """Return memory-mapped (samples, 2) signed I/Q and metadata, retaining gaps."""
    base = Path(base)
    data = base.with_suffix(".sigmf-data")
    meta = json.loads(base.with_suffix(".sigmf-meta").read_text())
    if meta["global"]["core:datatype"] != "ci16_le" or data.stat().st_size % 4:
        raise ValueError(f"expected whole ci16_le pairs in {data}")
    size = data.stat().st_size // 4
    if not size:
        return np.empty((0, 2), dtype="<i2"), meta
    return np.memmap(data, mode="r", dtype="<i2", shape=(size, 2)), meta


def to_iq(values, bits=16):
    """Round complex values to signed ADC counts with saturation."""
    bound = 1 << (bits - 1)
    pairs = np.column_stack((values.real, values.imag))
    if not np.isfinite(pairs).all():
        raise ValueError("non-finite IQ sample")
    return np.clip(np.rint(pairs), -bound, bound - 1).astype("<i2")