"""Native queue safety and end-to-end SigMF comparisons."""

import csv
import os
from pathlib import Path
import socket
import subprocess
import sys

import pytest

pytest.importorskip("pluto_channelizer._stream")
from pluto_channelizer import benchmark as bench
from pluto_channelizer.config import raw_run, recording
from pluto_channelizer.stream import data_paths, listen, receive, transmit

ROOT = Path(__file__).parents[1]


def test_delayed_consumer_overflow_and_wrap(tmp_path):
    exe = tmp_path / "writer-test"
    subprocess.run([os.environ.get("CXX", "c++"), "-std=c++17", "-pthread", "-O2",
                    "-I", ROOT / "host/cpp", ROOT / "tests/writer_test.cpp", "-o", exe],
                   check=True, timeout=90)
    subprocess.run([exe], check=True, timeout=30)


@pytest.mark.parametrize("fmt", ["ci8", "ci12_packed_le", "ci16_le"])
@pytest.mark.parametrize("fault", ["none", "drop", "reorder", "duplicate", "upstream-loss"])
def test_identical_files_and_counters(tmp_path, fmt, fault):
    run = raw_run(42, 1_090_000_000, 12_500_000, fmt)
    results = []
    for mode in ("sync", "async"):
        out = tmp_path / mode
        with listen("127.0.0.1", 0) as sink, socket.socket(type=socket.SOCK_DGRAM) as src:
            src.connect(sink.getsockname())
            transmit(src, run, data_paths(run, 2), 400, 128, 0, fault=(fault, 1, 0, 1))
            with recording(out, run) as dest:
                result = receive(sink, run, 2, dest, expected=400, idle_ms=10, writer=mode)
        assert result["written_bytes"] == result["samples"] * 4
        if mode == "async":
            assert result["ring_bytes_per_stream"] == 8 * 1024**2
            assert result["ring_peak_bytes"] == 1600
            assert result["write_calls"] == 2
        for stats in result["streams"].values():
            stats.pop("ring_peak_bytes")
        results.append(result["streams"])
    assert results[0] == results[1]
    for path in (tmp_path / "sync").iterdir():
        assert path.read_bytes() == (tmp_path / "async" / path.name).read_bytes()


def test_balanced_cli(tmp_path):
    out = tmp_path / "compare"
    exe = Path(sys.executable).parent / "pluto-bench"
    subprocess.run([exe, out, "--writer", "both", "--record", "--ring-mib", "1",
                    "--msps", "0.1", "--seconds", "0.2", "--encodings", "ci12_packed_le",
                    "--blocks", "480", "--repeat", "2", "--fresh-process", "--no-plot"],
                   check=True, timeout=60)
    with (out / "results.csv").open() as f:
        rows = list(csv.DictReader(f))
    assert [r["writer"] for r in rows] == ["sync", "async", "async", "sync"]
    for r in rows:
        assert int(r["verified_iq"]) == 40000
        if r["writer"] == "async":
            assert 0 < int(r["ring_peak_bytes"]) <= int(r["ring_bytes_per_stream"]) == 524288
            assert 2 <= int(r["write_calls"]) < 84
        else:
            assert int(r["write_calls"]) == 84
    with (out / "summary.csv").open() as f:
        assert {r["writer"]: r["complete"] for r in csv.DictReader(f)} == {"sync": "2", "async": "2"}
    assert "Recording performance" in (out / "report.md").read_text()
    assert not list(out.rglob("*.sigmf-data"))


@pytest.mark.parametrize("args", [
    ["--writer", "async"], ["--writer", "both"], ["--record", "--writer-cpu", "1"],
    ["--record", "--ring-mib", "2"], ["--record", "--writer", "async", "--ring-mib", "0"],
    ["--record", "--writer", "async", "--ring-mib", "257"],
    ["--record", "--writer", "async", "--writer-cpu", "-1"],
])
def test_invalid_writer_options(tmp_path, monkeypatch, args):
    out = tmp_path / "invalid"
    monkeypatch.setattr(sys, "argv", ["pluto-bench", str(out), *args])
    with pytest.raises(SystemExit) as err:
        bench.main()
    assert err.value.code == 2 and not out.exists()


@pytest.mark.skipif(not Path("/dev/full").exists(), reason="needs Linux /dev/full")
def test_write_failure_is_not_published(tmp_path):
    run = raw_run(42, 100, 10_000)
    out = tmp_path / "failed"
    with listen("127.0.0.1", 0) as sink, socket.socket(type=socket.SOCK_DGRAM) as src:
        src.connect(sink.getsockname())
        transmit(src, run, data_paths(run, 1), 256, 128, 0)
        with pytest.raises((OSError, RuntimeError)):
            with recording(out, run) as dest:
                (dest / "rx0_ch000.sigmf-data").symlink_to("/dev/full")
                receive(sink, run, 1, dest, expected=256, idle_ms=10, writer="async")
    assert not out.exists()


@pytest.mark.skipif(not hasattr(os, "sched_getaffinity"), reason="Linux thread affinity")
def test_writer_pinning(tmp_path):
    allowed = os.sched_getaffinity(0)
    row = bench.loopback(raw_run(1, 100, 10000), 2, 512, 128, 1, rx_cpu=min(allowed),
                         writer="async", writer_cpu=max(allowed), directory=tmp_path)
    assert row["writer_cpu"] == max(allowed) and row["verified_iq"] == 1024
    assert os.sched_getaffinity(0) == allowed
