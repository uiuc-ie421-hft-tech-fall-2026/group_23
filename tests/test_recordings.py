import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from pluto_channelizer.capture import capture
from pluto_channelizer.config import Run, raw_run, recording
from pluto_channelizer.generate import generate
from pluto_channelizer.sigmf_io import read_iq, stem

EXAMPLES = Path(__file__).parents[1] / "docs/examples"


def test_profiles():
    fm = Run.load(EXAMPLES / "fm/run.json")
    assert fm.rate == 400_000 and fm.channels == {5: 99100000, 123: 97100000}
    assert fm.encoding == "ci16_le"
    assert Run.parse(dict(fm.spec, wire_encoding="ci8")).encoding == "ci8"
    raw = Run.load(EXAMPLES / "raw/run.json")
    assert raw.rate == 8_000_000 and raw.encoding == "ci12_packed_le"
    assert raw.channels == {0: 1090000000}
    assert Run.parse(dict(fm.spec, format_version=2, mode="fm", wire_encoding="ci8")).rate == fm.rate


@pytest.mark.parametrize("change", [
    {"run_id": -1}, {"run_id": 1 << 32}, {"format_version": 3}, {"num_bins": False},
    {"output_sample_rate_hz": 5}, {"input_sample_rate_hz": "1"}, {"oversampling_factor": 0},
    {"wire_encoding": "ci32"}, {"mode": "raw"}, {"selected_channels": []},
    {"num_bins": 65536, "input_sample_rate_hz": 13107200000,
     "selected_channels": [{"channel_id": 65535, "center_frequency_hz": 97900000}]},
    {"selected_channels": [{"channel_id": 123, "center_frequency_hz": 99100000}]},
    {"selected_channels": [{"channel_id": 5, "center_frequency_hz": 99100000}] * 2},
    {"format_version": 2, "mode": "fm"}, {"format_version": 2, "wire_encoding": "bad"},
])
def test_invalid_profile(change):
    spec = Run.load(EXAMPLES / "fm/run.json").spec
    with pytest.raises(ValueError):
        Run.parse({**spec, **change})


def test_streamed_generation_phase_delay_noise_and_metadata(tmp_path):
    rate = 1024000
    run = raw_run(9, 1090000000, rate)
    root = tmp_path / "tones"
    generate(root, run, samples=70000, tones=[64000], delay=10, phase=90)
    first, meta = read_iq(stem(root, 0, 0))
    second, _ = read_iq(stem(root, 1, 0))
    assert len(first) == len(second) == 70000
    assert meta["global"]["core:sample_rate"] == rate
    assert meta["global"]["pluto:source"] == "synthetic"
    assert meta["captures"][0]["core:frequency"] == 1090000000
    assert meta["captures"][0]["core:global_index"] == 0
    assert np.all(second[:10] == 0)
    np.testing.assert_allclose(second[10:], first[:-10, ::-1] * [-1, 1], atol=1)
    z = first[:, 0] + 1j * first[:, 1]
    assert np.argmax(np.abs(np.fft.fft(z))) * rate / len(z) == 64000
    for name in ["one", "two"]:
        generate(tmp_path / name, run, samples=101, bits=8, noise=1000, seed=1)
    a, _ = read_iq(stem(tmp_path / "one", 0, 0))
    b, _ = read_iq(stem(tmp_path / "two", 0, 0))
    np.testing.assert_array_equal(a, b)
    assert a.min() == -128 and a.max() == 127


def test_fm_instantaneous_frequency_and_bad_inputs(tmp_path):
    run = raw_run(1, 98100000, 1_000_000)
    dest = tmp_path / "fm"
    generate(dest, run, samples=8000, receivers=1, fm=[-200000])
    iq, _ = read_iq(stem(dest, 0, 0))
    z = iq[:, 0] + 1j * iq[:, 1]
    hz = np.angle(z[1:] * z[:-1].conj()) * run.rate / (2 * np.pi)
    assert abs(hz.mean() + 200000) < 20
    assert np.ptp(hz) == pytest.approx(150000, abs=300)
    with pytest.raises(FileExistsError):
        generate(dest, run, samples=100)
    with pytest.raises(ValueError):
        generate(tmp_path / "invalid", run, samples=100, fm=[490000])
    with pytest.raises(OSError):
        with recording(tmp_path / "aborted", run):
            raise OSError("full disk")
    assert not (tmp_path / "aborted").exists()


class FakeRadio:
    rx_rf_bandwidth = 7000000
    gain_control_mode_chan0 = gain_control_mode_chan1 = "slow_attack"
    rx_hardwaregain_chan0 = rx_hardwaregain_chan1 = 70
    description = "Test SDR"
    attrs = {"hw_serial": "test-42", "fw_version": "v-test"}

    def __init__(self):
        self.ctx = self
        self.status = iter([4, 0, 4, 0])
        self.clears = []
        self.released = False
        self.offset = 0

    def find_device(self, name):
        assert name in ("ad9361-phy", "cf-ad9361-lpc")
        return self

    def find_channel(self, channel, output):
        if output:
            assert channel == "altvoltage0"
            return SimpleNamespace(attrs={"frequency_available": SimpleNamespace(
                value="[325000000 1 3800000000]")})
        return SimpleNamespace(attrs={"rf_port_select": SimpleNamespace(value="A_BALANCED")})

    def reg_read(self, address):
        assert address == 0x80000088
        return next(self.status)

    def reg_write(self, address, mask):
        self.clears.append((address, mask))

    def rx(self):
        n = np.arange(self.rx_buffer_size) + self.offset
        self.offset += self.rx_buffer_size
        arrays = [n + 1j * (rx - n) for rx in self.rx_enabled_channels]
        return arrays if len(arrays) > 1 else arrays[0]

    def rx_destroy_buffer(self):
        self.released = True


ARGS = dict(run_id=42, frequency=1090000000, rate=8000000, samples=9, buffer_size=4)


@pytest.mark.parametrize("receivers", [1, 2])
def test_capture(tmp_path, receivers):
    radio = FakeRadio()
    root = tmp_path / "real"
    stats = capture(radio, root, receivers=receivers, gain=65, bandwidth=6000000,
                    check_overflow=True, extra={"image": "trial"}, **ARGS)
    assert stats["overflow_intervals"] == 1
    assert radio.clears == [(0x80000088, 4)] * 2
    assert radio.released and radio.offset == 12
    assert stats == json.loads((root / "stats.json").read_text())
    for rx in range(receivers):
        iq, meta = read_iq(stem(root, rx, 0))
        np.testing.assert_array_equal(iq[:, 0], np.arange(9))
        np.testing.assert_array_equal(iq[:, 1], rx - np.arange(9))
        fields = meta["global"]
        assert fields["pluto:hardware"]["serial_number"] == "test-42"
        assert fields["pluto:hardware"]["rf_bandwidth_hz"] == 6000000
        assert fields["pluto:receiver"]["rf_port"] == "A_BALANCED"
        assert fields["pluto:receiver"]["gain_mode"] == "manual"
        assert fields["pluto:receiver"]["gain_db"] == 65
        assert fields["pluto:receiver"]["bias_tee"] is None


def test_capture_failures(tmp_path):
    radio = FakeRadio()
    with pytest.raises(ValueError, match="outside"):
        capture(radio, None, **{**ARGS, "frequency": 98100000})
    assert not hasattr(radio, "rx_lo")
    radio.reg_read = lambda _: raise_error()
    stats = capture(radio, None, check_overflow=True, **ARGS)
    assert stats["overflow_intervals"] is None and stats["overflow_error"]
    assert stats["hardware"]["serial_number"] == "test-42"
    assert stats["receiver_settings"][0]["gain_mode"] == "slow_attack"
    assert stats["delivered_msps_per_rx"] == pytest.approx(stats["payload_MB_s"] / 8)
    radio = FakeRadio()
    radio.rx = lambda: [np.zeros(4, complex), np.zeros(3, complex)]
    with pytest.raises(ValueError, match="length"):
        capture(radio, tmp_path / "bad", **ARGS)
    assert radio.released and not (tmp_path / "bad").exists()
    radio.rx = raise_error
    with pytest.raises(OSError):
        capture(radio, tmp_path / "disconnected", **ARGS)
    assert not (tmp_path / "disconnected").exists()


def raise_error():
    raise OSError("hardware unavailable")
