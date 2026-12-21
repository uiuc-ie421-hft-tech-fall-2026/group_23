"""FM and raw run profiles. The JSON schema version is independent of I3."""

import json
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

WIDTH = {"ci16_le": 4, "ci12_packed_le": 3, "ci8": 2}
WIDEBAND = 0xFFFF


def integer(obj, name, low=0, high=2**63 - 1):
    value = obj.get(name)
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer in [{low}, {high}]")
    return value


@dataclass(frozen=True)
class Run:
    spec: dict
    rate: int
    channels: dict[int, int]
    encoding: str

    @property
    def id(self):
        return self.spec["run_id"]

    @classmethod
    def load(cls, path):
        return cls.parse(json.loads(Path(path).read_text()))

    @classmethod
    def parse(cls, spec):
        if not isinstance(spec, dict):
            raise ValueError("expected a JSON object")
        version = integer(spec, "format_version", 1, 2)
        integer(spec, "run_id", 0, 2**32 - 1)
        center = integer(spec, "center_frequency_hz")
        fs = integer(spec, "input_sample_rate_hz", 1)
        # The shared FM schema permits extra keys. Accept an explicit I3
        # encoding there too, keeping existing FM files pinned to ci16_le.
        encoding = spec.get("wire_encoding", "ci16_le" if version == 1 else None)
        if not isinstance(encoding, str) or encoding not in WIDTH:
            raise ValueError("unknown or missing wire_encoding")
        mode = spec.get("mode", "fm" if version == 1 else None)
        if version == 2 and mode == "raw":
            return cls(spec, fs, {0: center}, encoding)
        if mode != "fm":
            raise ValueError("expected FM or a v2 raw run")

        bins = integer(spec, "num_bins", 1, 65536)
        factor = integer(spec, "oversampling_factor", 1, bins)
        rate = integer(spec, "output_sample_rate_hz", 1)
        if bins % factor or rate * bins != fs * factor:
            raise ValueError("inconsistent output rate or oversampling factor")
        selected = spec.get("selected_channels")
        if not isinstance(selected, list) or not selected:
            raise ValueError("select at least one channel")
        channels = {}
        for channel in selected:
            if not isinstance(channel, dict):
                raise ValueError("invalid channel")
            k = integer(channel, "channel_id", 0, min(bins - 1, WIDEBAND - 1))
            hz = integer(channel, "center_frequency_hz")
            offset = k if 2 * k < bins else k - bins
            if k in channels or (hz - center) * bins != offset * fs:
                raise ValueError(f"duplicate channel or wrong center frequency for bin {k}")
            channels[k] = hz
        return cls(spec, rate, channels, encoding)

    def streams(self, receivers):
        return [(rx, k) for rx in range(receivers) for k in self.channels]

    def wire_channel(self, k):
        """Keep raw recordings at local channel 0 while reserving bin 0 for FM on UDP."""
        return WIDEBAND if self.spec.get("mode") == "raw" else k


def raw_run(run_id, center, rate, encoding="ci16_le"):
    return Run.parse(dict(format_version=2, mode="raw", run_id=run_id,
                          center_frequency_hz=center, input_sample_rate_hz=rate,
                          wire_encoding=encoding))


@contextmanager
def recording(directory: Path, run: Run):
    """Publish all streams together only after every file closed successfully."""
    directory = Path(directory)
    if directory.exists():
        raise FileExistsError(f"choose a new recording directory: {directory}")
    directory.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory.parent, prefix=".recording-") as tmp:
        root = Path(tmp)
        (root / "run.json").write_text(json.dumps(run.spec, indent=2) + "\n")
        yield root
        root.rename(directory)
