"""Single-stream SigMF files, indexed in complex samples, four bytes each."""

import json
from pathlib import Path

import numpy as np

from .config import Run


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
