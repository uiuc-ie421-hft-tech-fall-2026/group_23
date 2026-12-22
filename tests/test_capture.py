"""pluto-radar-capture against a fake radio, and pluto-narrow against synthetic wideband data."""

import json
import subprocess
import sys

import numpy as np

from pluto_channelizer import bistatic, narrow, runcfg, sigmf_io, synth
from pluto_channelizer import radar_capture as capture


class FakeSDR:
    """Just the pyadi-iio ad9361 surface capture.py uses."""

    def __init__(self, scenes):
        self.scenes = scenes
        self.ctx = None
        self.rx_lo = 98_400_000
        self.sample_rate = 2_400_000
        self.rx_rf_bandwidth = 2_000_000
        self.rx_buffer_size = 1 << 14
        self.gain_control_mode_chan0 = self.gain_control_mode_chan1 = "manual"
        self.rx_hardwaregain_chan0 = self.rx_hardwaregain_chan1 = 40.0

    def rx(self):
        out = []
        for s in self.scenes:
            iq = synth.quantize(s.next(self.rx_buffer_size), 12).astype(float)
            out.append(iq[:, 0] + 1j * iq[:, 1])
        return out


def scenes():
    run = runcfg.make_run(1, 98_100_000, [99_100_000])
    st = [synth.Station.noise_like(99_100_000, level_dbfs=-10)]
    rxs = synth.default_receivers(run, synth.Echo(50e-6, 60.0, -30.0))
    return [synth.Scene(st, r, 2.4e6, 98.4e6) for r in rxs]


def test_capture_writes_aligned_i1_recordings(tmp_path):
    sdr = FakeSDR(scenes())
    dev = capture.device_info({}, {}, "tcxo-40MHz")
    rf = capture.rf_settings(sdr, {}, "tcxo-40MHz")
    res = capture.capture(sdr, tmp_path / "run1234", 0.05, 1234, dev, rf, {}, progress=None)
    assert res["samples"] == 8 * (1 << 14) and len(res["paths"]) == 2
    assert -30 < res["level"]["rx0"]["rms_dbfs"] < 0 and res["level"]["rx0"]["peak_dbfs"] <= 0
    meta = json.loads(open(res["paths"][1]).read())
    g = meta["global"]
    assert g["pluto:run_id"] == 1234 and g["pluto:rx_id"] == 1 and g["pluto:channel_id"] == 0
    assert g["pluto:adc_bits"] == 12 and g["pluto:receiver"]["refclk_source"] == "tcxo-40MHz"
    assert g["pluto:source"] == "pyadi-iio" and g["pluto:capture"]["buffers"] == 8
    run = runcfg.load(tmp_path / "run1234" / "run.json")
    assert run["mode"] == "raw" and run["input_sample_rate_hz"] == 2_400_000
    assert meta["captures"][0]["core:frequency"] == 98_400_000
    r0, r1 = sigmf_io.read(tmp_path / "run1234/rx0_ch000"), sigmf_io.read(tmp_path / "run1234/rx1_ch000")
    assert len(r0.samples) == len(r1.samples) == res["samples"]


def test_narrow_then_caf_finds_the_echo(tmp_path):
    sdr = FakeSDR(scenes())
    capture.capture(sdr, tmp_path / "run1", 0.6, 1, capture.device_info({}, {}, "x"), capture.rf_settings(sdr, {}, "x"),
                    {}, progress=None)
    subprocess.run([sys.executable, "-m", "pluto_channelizer.narrow", "--station", "99.1",
                    str(tmp_path / "run1/rx0_ch000.sigmf-meta"), str(tmp_path / "run1/rx1_ch000.sigmf-meta")],
                   check=True, capture_output=True)
    ref, surv, fs, _ = bistatic.load_pair(tmp_path / "run1_991/rx0_ch000", tmp_path / "run1_991/rx1_ch000")
    assert runcfg.load(tmp_path / "run1_991/run.json")["center_frequency_hz"] == 99_100_000
    assert fs == 400_000
    clean = bistatic.eca(ref, surv, 16)
    tau, fd, snr = bistatic.caf(ref, clean, fs, 40, 200).peak()
    assert abs(tau - 50e-6) <= 0.5 / fs and abs(fd - 60) < 3 and snr > 30


def test_narrow_matches_direct_channel_synthesis():
    st = [synth.Station.noise_like(99_100_000)]
    rx = synth.Receiver(0, noise_dbfs=-200)
    wb = synth.Scene(st, rx, 2.4e6, 98.4e6).next(240_000)
    y, ratio = narrow.narrow(wb, 2.4e6, 700e3)
    assert ratio.numerator == 1 and ratio.denominator == 6
    ch = synth.Scene(st, rx, 400e3, 99.1e6).next(len(y))
    sl = slice(200, -200)                       # skip filter edges
    c = abs(np.vdot(y[sl], ch[sl])) / (np.linalg.norm(y[sl]) * np.linalg.norm(ch[sl]))
    assert c > 0.99


class OneChannelSDR(FakeSDR):
    """pyadi returns a bare array when one channel is enabled."""

    def rx(self):
        return super().rx()[self.rx_enabled_channels[0]]


def test_capture_single_rx_in_ram(tmp_path):
    sdr = OneChannelSDR(scenes())
    sdr.rx_enabled_channels = [1]
    res = capture.capture(sdr, tmp_path / "run7", 0.05, 7, capture.device_info({}, {}, "x"),
                          capture.rf_settings(sdr, {}, "x"), {}, progress=None, rxs=(1,), ram=True)
    assert len(res["paths"]) == 1 and "rx1" in res["level"]
    r = sigmf_io.read(tmp_path / "run7/rx1_ch000")
    assert len(r.samples) == res["samples"] and not (tmp_path / "run7/rx0_ch000.sigmf-meta").exists()
    assert runcfg.load(tmp_path / "run7/run.json")["receivers"][0]["rx_id"] == 1


def test_snapshot_restore_puts_settings_back():
    sdr = FakeSDR(scenes())
    sdr.rx_enabled_channels = [0, 1]
    sdr.gain_control_mode_chan1 = "slow_attack"
    snap = capture.snapshot(sdr)
    capture.configure(sdr, fs=8_000_000, lo=527_000_000, bw=7_000_000, gain=[40.0, 40.0], port="A_BALANCED",
                      buffer=1 << 16, kernel_buffers=4, rxs=(1,))
    assert sdr.rx_lo == 527_000_000 and sdr.gain_control_mode_chan1 == "manual"
    assert capture.restore(sdr, snap) == []
    assert sdr.rx_lo == 98_400_000 and sdr.sample_rate == 2_400_000 and sdr.rx_enabled_channels == [0, 1]
    assert sdr.gain_control_mode_chan1 == "slow_attack" and sdr.rx_hardwaregain_chan0 == 40.0
