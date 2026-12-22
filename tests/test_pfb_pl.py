"""Python reference checks and Icarus end-to-end tests of the synthesizable RTL."""

import json
from pathlib import Path
import shutil
import subprocess

import numpy as np
import pytest
from scipy import signal

from pluto_channelizer.pfb import Channelizer, channelize, design_prototype
from pluto_channelizer.pfb_fixed import BINS, HOP, channelize_fixed, write_roms

FPGA = Path(__file__).resolve().parents[1] / "fpga"


@pytest.mark.parametrize("factor", [1, 2])
def test_stream_matches_direct_mix_filter_decimate(factor):
    rng = np.random.default_rng(41)
    m = 12
    hop = m // factor
    x = rng.normal(size=313) + 1j * rng.normal(size=313)
    h = rng.normal(size=m * 4)  # asymmetric taps expose phase and time reversals
    n = np.arange(x.size)
    direct = np.array([
        signal.lfilter(h, [1], x * np.exp(-2j * np.pi * k * n / m))[hop-1::hop]
        for k in range(m)
    ])
    np.testing.assert_allclose(channelize(x, m, h, oversampling=factor), direct, atol=2e-11)
    pfb = Channelizer(m, h, oversampling=factor)
    blocks = np.split(x, [0, 1, 6, 6, 18, 53, 54, 97, 203, 311])
    streamed = np.concatenate([pfb.process(block) for block in blocks], axis=1)
    np.testing.assert_allclose(streamed, direct, atol=2e-11)
    assert pfb.frames_emitted == len(x) // hop


def test_fm_passband_and_baseband_phase():
    fs = 25_600_000
    n = np.arange(128 * 100)
    frequency = np.array([1_075_000, -1_090_000])  # offsets in bins 5 and 123
    x = np.exp(2j * np.pi * frequency[:, None] * n / fs).sum(axis=0)
    y = channelize(x, 128, oversampling=2)[[5, 123], 40:]
    rotation = np.exp(2j * np.pi * np.array([75_000, -90_000]) / 400_000)
    np.testing.assert_allclose(y[:, 1:] / y[:, :-1], np.broadcast_to(rotation[:, None], y[:, 1:].shape),
                               atol=2e-5)
    np.testing.assert_allclose(abs(y), 1, atol=3e-4)
    h = design_prototype(128, cutoff=1.25)
    _, response = signal.freqz(h, worN=[100_000, 200_000], fs=fs)
    assert 20 * np.log10(abs(response[0])) > -0.1
    assert 20 * np.log10(abs(response[1])) < -85


def test_i2_example_extracts_both_stations():
    run = json.loads((FPGA.parent / "docs" / "run.example.json").read_text())
    fs, m = run["input_sample_rate_hz"], run["num_bins"]
    assert (m, fs, run["oversampling_factor"]) == (BINS, 25_600_000, 2)
    assert run["output_sample_rate_hz"] == fs / HOP
    n = np.arange(64 * 80)
    iq = np.zeros(len(n), dtype=complex)
    ids = []
    for station, amplitude in zip(run["selected_channels"], [900, 450], strict=True):
        k = station["channel_id"]
        offset = station["center_frequency_hz"] - run["center_frequency_hz"]
        signed_bin = k if k < m // 2 else k - m
        assert offset == signed_bin * (fs // m)
        ids.append(k)
        iq += amplitude * np.exp(2j * np.pi * offset * n / fs)
    assert ids == [5, 123]
    adc = np.rint(np.column_stack((iq.real, iq.imag))).astype(np.int16)
    fixed = channelize_fixed(adc)
    for k, amplitude in zip(ids, [900, 450], strict=True):
        np.testing.assert_array_equal(fixed[k, 32:, 0], amplitude)
        np.testing.assert_array_equal(fixed[k, 32:, 1], 0)


def iq_vectors(n):
    rng = np.random.default_rng(7020)
    iq = rng.integers(-32768, 32768, (n, 2), dtype=np.int16)
    # Force both output rails after FIR warm-up, using the bin-zero matched input.
    h = design_prototype(BINS, cutoff=1.25)
    if n >= len(h):
        polarity = np.sign(h[::-1])
        iq[:len(h), 0] = np.where(polarity > 0, 32767, -32768)
        iq[:len(h), 1] = np.where(polarity > 0, -32768, 32767)
    return iq


def test_fixed_gain_rounding_saturation_and_roms(tmp_path):
    iq = iq_vectors(4099)
    fx = channelize_fixed(iq)
    fl = channelize(iq[:, 0] + 1j * iq[:, 1], BINS, oversampling=2)
    ideal = np.clip(np.stack((fl.real, fl.imag), axis=-1), -32768, 32767)
    np.testing.assert_allclose(fx, ideal, rtol=0, atol=1)
    np.testing.assert_array_equal(fx[0, 31], [32767, -32768])
    write_roms(tmp_path)
    for name in ["pfb_taps.mem", "pfb_twiddles.mem"]:
        assert (FPGA / name).read_bytes() == (tmp_path / name).read_bytes()


@pytest.fixture(scope="module")
def simulator(tmp_path_factory):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("install Icarus Verilog (iverilog and vvp) to run RTL equivalence")
    executable = tmp_path_factory.mktemp("rtl") / "pfb.vvp"
    subprocess.run([
        "iverilog", "-g2012", "-s", "tb_pfb_channelizer", "-o", str(executable),
        "pfb_channelizer.sv", "pfb_fft_stage.sv", "tb_pfb_channelizer.sv",
    ], cwd=FPGA, check=True)
    return executable


@pytest.mark.parametrize("n,mask,paced,stalls,restart", [
    pytest.param(64 * 50 + 31, (1 << 128) - 1, 1, 0, 0, id="all-bins-at-adc-rate"),
    pytest.param(64 * 66 + 13, sum(1 << k for k in [0, 5, 64, 123, 127]), 0, 1, 1,
                 id="sparse-backpressure-and-reset"),
    pytest.param(64 * 42, (1 << 128) - 1, 0, 1, 0, id="all-bins-backpressure"),
    pytest.param(64, 1 << 5, 0, 0, 0, id="drain-isolated-hop"),
    pytest.param(63, (1 << 128) - 1, 0, 0, 0, id="incomplete-hop"),
    pytest.param(64 * 5, 0, 1, 0, 0, id="no-selected-channels"),
])
def test_rtl_matches_fixed(simulator, tmp_path, n, mask, paced, stalls, restart):
    iq = iq_vectors(n)
    src, dst = tmp_path / "input.hex", tmp_path / "output.txt"
    words = iq.astype(np.uint16).astype(np.uint32)
    np.savetxt(src, words[:, 0] | words[:, 1] << 16, fmt="%08x")
    subprocess.run([
        "vvp", str(simulator), f"+INPUT={src}", f"+OUTPUT={dst}", f"+N={n}", f"+MASK={mask:032x}",
        f"+PACED={paced}", f"+STALLS={stalls}", f"+RESTART={restart}",
    ], cwd=FPGA, check=True, timeout=90)
    golden = channelize_fixed(iq)
    order = [int(f"{k:07b}"[::-1], 2) for k in range(BINS)]
    expected = [(frame, k, *golden[k, frame]) for frame in range(n // HOP)
                for k in order if mask & (1 << k)]
    actual = [tuple(map(int, line.split())) for line in dst.read_text().splitlines()]
    assert len(actual) == len(expected)
    np.testing.assert_array_equal(actual, expected)
