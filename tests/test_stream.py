"""Independent wire examples, real loopback datagrams and CLI integration."""

import csv
import json
from pathlib import Path
import socket
import struct
import subprocess
import sys

import numpy as np
import pytest

from pluto_channelizer.config import WIDTH, Run, raw_run
from pluto_channelizer.generate import generate
from pluto_channelizer.sigmf_io import read_iq, stem

native = pytest.importorskip("pluto_channelizer._stream", reason="build host/cpp to run UDP tests")
from pluto_channelizer.benchmark import loopback
from pluto_channelizer.stream import NO_FAULT, listen, receive, replay_paths, transmit

EXAMPLES = Path(__file__).parents[1] / "docs/examples"
HEADER = struct.Struct("<BBHIIQ")


@pytest.mark.parametrize("encoding", WIDTH)
def test_all_signed_12_bit_values(encoding):
    values = np.arange(-2048, 2048, dtype="<i2")
    samples = np.column_stack((values, values[::-1]))
    packed = native.transcode(samples.tobytes(), encoding, False)
    assert len(packed) == len(values) * WIDTH[encoding]
    if encoding == "ci12_packed_le":
        reference = b"".join(((int(i) & 4095) | ((int(q) & 4095) << 12)).to_bytes(3, "little")
                             for i, q in samples)
        assert packed == reference
    elif encoding == "ci8":
        assert packed == (samples >> 4).astype("i1").tobytes()
    else:
        assert packed == samples.tobytes()
    restored = native.transcode(packed, encoding, True)
    expected = (samples >> 4) << 4 if encoding == "ci8" else samples
    assert restored == expected.tobytes()
    with pytest.raises(ValueError):
        native.transcode(packed + b"x", encoding, True)


def test_range_errors_and_rails():
    rails = struct.pack("<hh", -32768, 32767)
    assert native.transcode(rails, "ci16_le", False) == rails
    for encoding in ("ci8", "ci12_packed_le"):
        for count in (-2049, 2048):
            with pytest.raises((ValueError, RuntimeError)):
                native.transcode(struct.pack("<hh", count, 0), encoding, False)
    with pytest.raises(ValueError):
        native.transcode(rails, "unknown", False)


def test_example_packet_and_native_sender(tmp_path):
    wire = bytes.fromhex((EXAMPLES / "packet.hex").read_text())
    assert HEADER.unpack_from(wire) == (1, 1, 5, 7, 2, 512)
    assert struct.unpack_from("<hhhh", wire, HEADER.size) == (1, -1, -2048, 2047)
    src = tmp_path / "adc"
    src.write_bytes(bytes(512 * 4) + wire[20:])
    run = Run.load(EXAMPLES / "fm/run.json")
    with listen("127.0.0.1", 0) as sink, socket.socket(type=socket.SOCK_DGRAM) as tx:
        tx.connect(sink.getsockname())
        sink.settimeout(1)
        transmit(tx, run, {(1, 5): str(src)}, 514, mbps=0)
        assert [len(sink.recv(1500)) for _ in range(2)] == [1044, 1044]
        assert sink.recv(1500) == wire


@pytest.mark.parametrize("action", ["drop", "duplicate", "reorder", "none"])
@pytest.mark.parametrize("encoding", WIDTH)
def test_replay(tmp_path, action, encoding):
    spec = Run.load(EXAMPLES / "fm/run.json").spec
    run = Run.parse(dict(spec, mode="fm", format_version=2, wire_encoding=encoding))
    src, dst = tmp_path / "src", tmp_path / "dst"
    dst.mkdir()
    generate(src, run, samples=900, delay=7, tones=[22000], noise=2)
    paths, size = replay_paths(run, 2, src)
    fault = (action, 1, 5, 1) if action != "none" else NO_FAULT
    with listen("127.0.0.1", 0) as sink, socket.socket(type=socket.SOCK_DGRAM) as tx:
        tx.connect(sink.getsockname())
        transmit(tx, run, paths, size, mbps=0, fault=fault)
        result = receive(sink, run, 2, dst, size, idle_ms=10)
    for rx, k in paths:
        affected = (rx, k) == (1, 5)
        dropped = action == "drop" and affected
        stats = result["streams"][f"rx{rx}_ch{k:03d}"]
        assert stats["missing_packets"] == int(dropped)
        assert stats["missing_samples"] == 256 * dropped
        assert stats["duplicates"] == int(action == "duplicate" and affected)
        assert stats["reordered"] == int(action == "reorder" and affected)
        iq, _ = read_iq(stem(src, rx, k))
        output, meta = read_iq(stem(dst, rx, k))
        if encoding == "ci8":
            iq = (iq >> 4) << 4
        if dropped:
            iq = np.delete(iq, np.s_[256:512], axis=0)
            assert meta["captures"][1] == {"core:sample_start": 256, "core:global_index": 512,
                                           "core:frequency": run.channels[k]}
            with pytest.raises(ValueError, match="continuous"):
                replay_paths(run, 2, dst)
        np.testing.assert_array_equal(iq, output)


def test_corrupt_foreign_and_partial_stream(tmp_path):
    run = raw_run(55, 1090000000, 8000000)
    valid = HEADER.pack(1, 0, 0, 55, 1, 4) + bytes(8)
    with listen("127.0.0.1", 0) as sink, socket.socket(type=socket.SOCK_DGRAM) as tx:
        tx.connect(sink.getsockname())
        for packet in [b"", b"junk", valid[:20], valid[:-1], bytes(4) + valid[4:],
                       valid + bytes(1024), HEADER.pack(1, 0, 0, 55, 0, 2**64 - 1) + bytes(4),
                       HEADER.pack(1, 0, 0, 55, 3, 10) + bytes(4),
                       HEADER.pack(1, 0, 0, 0, 0, 0) + bytes(4),
                       HEADER.pack(1, 0, 5, 55, 0, 0) + bytes(4), valid, valid]:
            tx.send(packet)
        result = receive(sink, run, 2, tmp_path, expected=8, idle_ms=10)
        assert result["malformed"] == 8 and result["foreign"] == 2
        stats = result["streams"]["rx0_ch000"]
        assert (stats["missing_samples"], stats["missing_packets"], stats["duplicates"]) == (6, 1, 1)
        assert result["streams"]["rx1_ch000"]["missing_samples"] == 8
        _, meta = read_iq(stem(tmp_path, 0, 0))
        assert meta["captures"][0]["core:global_index"] == 4
        with pytest.raises(TimeoutError):
            receive(sink, run, 1, initial_ms=10)


def test_wrap_and_late_packet():
    run = raw_run(3, 100000000, 1000000)
    with listen("127.0.0.1", 0) as sink, socket.socket(type=socket.SOCK_DGRAM) as tx:
        tx.connect(sink.getsockname())
        for i in [*range(2**32 - 1, 2**32 + 40), 0]:
            tx.send(HEADER.pack(1, 0, 0, run.id, i % 2**32, i) + bytes(4))
        result = receive(sink, run, 1, idle_ms=15)
    stats = result["streams"]["rx0_ch000"]
    assert stats["missing_packets"] == stats["missing_samples"] == 2**32 - 1
    assert stats["late"] == 1 and stats["samples"] == 41


def test_refuse_to_replay_known_radio_loss(tmp_path):
    run = raw_run(2, 1090000000, 8000000)
    src = tmp_path / "bad"
    generate(src, run, samples=900, receivers=1)
    meta_path = stem(src, 0, 0).with_suffix(".sigmf-meta")
    meta = json.loads(meta_path.read_text())
    meta["global"]["pluto:capture"] = {"overflow_intervals": 1}
    meta_path.write_text(json.dumps(meta))
    with pytest.raises(ValueError, match="overflow"):
        replay_paths(run, 1, src)


@pytest.mark.parametrize("strategy", ["poll", "drain"])
def test_timed_loopback(strategy):
    result = loopback(raw_run(1, 98100000, 400000), 2, 513, 128, 1, stride=1, strategy=strategy)
    assert result["lost_samples"] == result["lost_packets"] == 0
    assert result["latency_count"] == 10
    assert result["p99_us"] >= result["p50_us"] > 0
    assert result["aggregate_msps"] > 0


def test_cli_pipeline(tmp_path):
    script = EXAMPLES.parents[1] / "scripts/demo.py"
    subprocess.run([sys.executable, script, tmp_path / "demo"], check=True, timeout=20)
    dst = tmp_path / "demo/out"
    report = json.loads((dst / "stats.json").read_text())
    assert report["streams"]["rx1_ch005"]["missing_samples"] == 256
    _, meta = read_iq(stem(dst, 1, 5))
    assert meta["captures"][1]["core:global_index"] == 512


@pytest.mark.parametrize("option,target", [("--msps", "0.1"), ("--rates", "3.2")])
def test_bench_cli(tmp_path, option, target):
    exe = Path(sys.executable).parent / "pluto-bench"
    out = tmp_path / "bench"
    subprocess.run([exe, out, option, target, "--seconds", "0.05", "--receivers", "1", "2"],
                   check=True, timeout=20)
    with (out / "results.csv").open() as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 6
    assert len(json.loads((out / "codecs.json").read_text())) == 3
    assert json.loads((out / "environment.json").read_text())["mode"] == "loopback"
    for row in rows:
        assert int(row["invalid"]) == 0
        assert float(row["min_rx_msps"]) > 0
        if option == "--msps":
            assert float(row["target_msps_per_rx"]) == 0.1
            assert float(row["target_mbps"]) == pytest.approx(
                int(row["receivers"]) * WIDTH[row["encoding"]] * 8 * 0.1)
        else:
            assert float(row["target_mbps"]) == 3.2
