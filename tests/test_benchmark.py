"""Recording integrity, scheduling controls and reproducible loopback comparisons."""

import csv
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

import pytest

pytest.importorskip("pluto_channelizer._stream", reason="build host/cpp for loopback tests")
from pluto_channelizer import benchmark as bench
from pluto_channelizer.bench_recording import verify_recording
from pluto_channelizer.bench_report import summarize
from pluto_channelizer.config import WIDTH, Run, raw_run
from pluto_channelizer.sigmf_io import stem
from pluto_channelizer.stream import affinity, check_cpu, data_paths, listen, receive, transmit

BENCH = Path(sys.executable).parent / "pluto-bench"


@pytest.mark.parametrize("encoding", WIDTH)
@pytest.mark.parametrize("receivers", [1, 2])
def test_recording_with_short_tail(tmp_path, encoding, receivers):
    run = raw_run(17, 100_000_000, 10_000, encoding)
    row = bench.loopback(run, receivers, 517, 256, 1, directory=tmp_path, stride=1)
    expected = (520 if encoding == "ci12_packed_le" else 517) * receivers
    assert row["verified_iq"] == expected
    assert row["recorded_bytes"] == expected * 4
    assert row["warmup_ms"] == 50
    assert row["latency_count"] == 3 * receivers
    assert row["tx_trace_reserved"] == row["rx_trace_reserved"] == row["latency_count"]
    assert row["first_us"] > 0
    assert row["invalid"] == row["startup_lost_samples"] == row["later_lost_samples"] == 0


@pytest.mark.parametrize("stride,slots", [(1, 260418), (32, 8140), (0, 0)])
def test_hft02_trace_budget(stride, slots):
    assert bench._stream.trace_slots(62_500_000, 480, 2, stride) == slots


@pytest.mark.parametrize("stride,offsets", [(0, []), (1, [0, 128, 256]), (2, [0, 256]), (32, [0])])
def test_trace_per_stream_with_tail_and_loss(tmp_path, stride, offsets):
    run = raw_run(3, 100_000_000, 10_000, "ci12_packed_le")
    with listen("127.0.0.1", 0) as sink, socket.socket(type=socket.SOCK_DGRAM) as src:
        src.connect(sink.getsockname())
        tx = transmit(src, run, data_paths(run, 2), 260, 128, 0, stride=stride,
                      fault=("drop", 1, 0, 0))
        rx = receive(sink, run, 2, tmp_path, expected=260, idle_ms=10, stride=stride, block=128)
    expected = [(r, off) for off in offsets for r in (0, 1) if (r, off) != (1, 0)]
    for side in (tx, rx):
        assert side["trace_reserved"] == 2 * len(offsets)
        assert side["trace_omitted"] == 0
        assert [(r, off) for r, _, off, _ in side["trace"]] == expected
    assert tx["packets"] == rx["datagrams"] == 5
    assert rx["streams"]["rx1_ch000"]["missing_packets"] == 1
    assert verify_recording(tmp_path, run, 2, 260, 128, rx["streams"])["verified_iq"] == 392


@pytest.mark.parametrize("expected,block,reserved", [(0, 128, 0), (260, 0, 0), (260, 512, 1)])
def test_unknown_or_inexact_receiver_hint(expected, block, reserved):
    run = raw_run(4, 100_000_000, 10_000)
    with listen("127.0.0.1", 0) as sink, socket.socket(type=socket.SOCK_DGRAM) as src:
        src.connect(sink.getsockname())
        transmit(src, run, data_paths(run, 1), 260, 128, 0)
        rx = receive(sink, run, 1, expected=expected, idle_ms=10, stride=1, block=block)
    assert rx["trace_reserved"] == reserved
    assert rx["trace_omitted"] == 0
    assert [entry[2] for entry in rx["trace"]] == [0, 128, 256]
    assert rx["samples"] == 260


def test_trace_budget_one_wrap_and_overflow():
    slots = bench._stream.trace_slots
    assert slots(2**32 + 1, 1, 2, 2**32 - 1) == 6
    assert slots(2**64 - 1, 1, 2, 0) == 0
    assert slots(2**19, 1, 2, 1) == 2**20
    for samples in (2**19 + 1, 2**64 - 1):
        with pytest.raises(ValueError, match="trace-stride"):
            slots(samples, 1, 2, 1)


def test_multiple_channels_reserve_per_receiver_and_channel(tmp_path):
    run = Run.load(Path(__file__).parents[1] / "docs/examples/fm/run.json")
    row = bench.loopback(run, 2, 260, 128, 1, stride=2, directory=tmp_path)
    # Two receivers, two bins each, timing sequence numbers zero and two.
    assert row["tx_trace_reserved"] == row["rx_trace_reserved"] == row["latency_count"] == 8
    assert row["verified_iq"] == 4 * 260
    assert row["lost_packets"] == row["invalid"] == 0


@pytest.mark.parametrize("side", ["transmit", "receive"])
def test_incomplete_timing_is_not_published(monkeypatch, side):
    original = getattr(bench, side)
    def truncated(*args, **kwargs):
        return dict(original(*args, **kwargs), trace_omitted=1)
    monkeypatch.setattr(bench, side, truncated)
    with pytest.raises(RuntimeError, match="incomplete latency trace"):
        bench.loopback(raw_run(1, 100, 1000), 1, 32, 16, 1, stride=1)


def test_oversize_sweep_rejected_before_output(tmp_path, monkeypatch, capsys):
    out = tmp_path / "oversize"
    monkeypatch.setattr(sys, "argv", ["pluto-bench", str(out), "--msps", "0.01", "12.5",
                        "--seconds", "30", "--blocks", "480", "--encodings", "ci12_packed_le",
                        "--trace-stride", "1"])
    with pytest.raises(SystemExit) as exc:
        bench.main()
    assert exc.value.code == 2 and not out.exists()
    assert "increase --trace-stride" in capsys.readouterr().err


@pytest.mark.parametrize("seq,early,late", [(0, 128, 0), (1, 72, 56), (2, 0, 128), (3, 0, 16)])
def test_gap_including_window_boundary_and_tail(tmp_path, seq, early, late):
    run = raw_run(18, 100_000_000, 10_000, "ci12_packed_le")
    with listen("127.0.0.1", 0) as sink, socket.socket(type=socket.SOCK_DGRAM) as src:
        src.connect(sink.getsockname())
        transmit(src, run, data_paths(run, 2), 400, 128, 0, fault=("drop", 1, 0, seq))
        rx = receive(sink, run, 2, tmp_path, expected=400, idle_ms=10)
    result = verify_recording(tmp_path, run, 2, 400, 128, rx["streams"])
    assert (result["startup_lost_samples"], result["later_lost_samples"]) == (early, late)
    assert result["verified_iq"] == 800 - early - late


@pytest.mark.parametrize("corrupt", ["packet", "tail", "metadata"])
def test_reject_corrupt_recording(tmp_path, corrupt):
    run = raw_run(123, 100_000_000, 10_000)
    bench.loopback(run, 1, 129, 128, 1, warmup_ms=0, directory=tmp_path)
    path = stem(tmp_path, 0, 0)
    if corrupt == "metadata":
        meta = path.with_suffix(".sigmf-meta")
        doc = json.loads(meta.read_text())
        doc["global"]["pluto:rx_id"] = 1
        meta.write_text(json.dumps(doc))
    else:
        with path.with_suffix(".sigmf-data").open("r+b") as f:
            f.seek(1 if corrupt == "packet" else 513)
            f.write(b"x")
    with pytest.raises(ValueError, match="metadata|IQ mismatch"):
        verify_recording(tmp_path, run, 1, 129, 128, {"rx0_ch000": {"samples": 129}})


def test_warmup_precedes_payload_and_marker_is_excluded(monkeypatch):
    calls = []
    def send(sock, run, *args, **kwargs):
        calls.append(run.id)
        return transmit(sock, run, *args, **kwargs)
    sleep = bench.time.sleep
    def pause(seconds):
        if seconds == .025:
            calls.append("pause")
        sleep(seconds)
    monkeypatch.setattr(bench, "transmit", send)
    monkeypatch.setattr(bench.time, "sleep", pause)
    row = bench.loopback(raw_run(1, 100, 1_000), 1, 32, 16, 1, warmup_ms=25, stride=1)
    assert calls == [0, "pause", 1]
    assert row["invalid"] == row["lost_packets"] == row["lost_samples"] == 0
    assert row["latency_count"] == 2
    assert row["verified_iq"] is None


def test_temporary_cleanup_on_failure(tmp_path, monkeypatch):
    def fail(*args):
        raise ValueError("verification failed")
    monkeypatch.setattr(bench, "verify_recording", fail)
    with pytest.raises(ValueError, match="verification failed"):
        bench._trial(tmp_path, True, False, raw_run(5, 1, 1000), 1, 256, 128, 1)
    assert not list(tmp_path.iterdir())


def test_fresh_recording_cli(tmp_path):
    out = tmp_path / "recording test"
    subprocess.run([BENCH, out, "--record", "--keep-recordings", "--fresh-process",
                    "--encodings", "ci12_packed_le", "--msps", "0.01", "--blocks", "480",
                    "--warmup-ms", "0", "5", "--seconds", ".05", "--repeat", "2",
                    "--trace-stride", "1", "--no-plot"], check=True, timeout=40)
    rows = list(csv.DictReader((out / "results.csv").open()))
    assert [r["warmup_ms"] for r in rows] == ["0", "5", "5", "0"]
    for i, row in enumerate(rows, 1):
        root = out / "recordings" / f"run-{i:04d}"
        assert (root / "run.json").exists()
        assert len(list(root.glob("*.sigmf-data"))) == 2
        assert json.loads((root / "stats.json").read_text())["verified_iq"] == 1000
        assert row["latency_count"] == "4"
        assert row["trace_stride"] == "1"
        assert row["tx_trace_reserved"] == row["rx_trace_reserved"] == "4"
    summary = list(csv.DictReader((out / "summary.csv").open()))
    assert len(summary) == 2
    assert all(r["verified_iq"] == "2000" and r["complete"] == "2" for r in summary)
    report = (out / "report.md").read_text()
    assert "First 20 ms" in report and "--fresh-process" in report
    assert "trace stride 1" in report
    assert not (out / "loopback.png").exists()


def test_graphs_and_temporary_recordings(tmp_path):
    pytest.importorskip("matplotlib")
    out = tmp_path / "graphs"
    subprocess.run([BENCH, out, "--record", "--rates", "1", "--seconds", ".01",
                    "--warmup-ms", "0", "5", "--encodings", "ci8"], check=True, timeout=45)
    assert (out / "loopback.png").read_bytes().startswith(b"\x89PNG")
    assert "loopback.png" in (out / "report.md").read_text()
    assert not list(out.rglob("*.sigmf-data"))
    assert not list(out.glob(".trial-*"))


def test_summary_separates_placements_and_reports_loss():
    row = bench.loopback(raw_run(1, 100, 10_000), 1, 128, 128, 1)
    rows = [row, dict(row, lost_samples=64), dict(row, tx_cpu=0, rx_cpu=1)]
    auto, pinned = summarize(rows)
    assert auto["trials"] == 2 and auto["complete"] == 1 and auto["lost_samples"] == 64
    assert pinned["trials"] == 1 and pinned["tx_cpu"] == 0


@pytest.mark.parametrize("args", [
    ["--warmup-ms", "-1"], ["--tx-cpu", "-1"], ["--rx-cpu", "10000000"],
    ["--compare-auto"], ["--keep-recordings"], ["--trace-stride", "0"],
])
def test_invalid_options(tmp_path, monkeypatch, args):
    out = tmp_path / "bench"
    monkeypatch.setattr(sys, "argv", ["pluto-bench", str(out), *args])
    with pytest.raises(SystemExit) as exc:
        bench.main()
    assert exc.value.code == 2 and not out.exists()


def test_affinity_unsupported(monkeypatch):
    monkeypatch.delattr(os, "sched_setaffinity", raising=False)
    check_cpu(None)
    with pytest.raises(ValueError, match="Linux"):
        check_cpu(1)


@pytest.mark.skipif(not hasattr(os, "sched_setaffinity"), reason="Linux thread affinity")
def test_native_thread_affinity(monkeypatch):
    original = os.sched_getaffinity(0)
    tx, rx = min(original), max(original)
    observed = {}
    def watch_tx(*args, **kwargs):
        observed["tx"] = os.sched_getaffinity(0)
        return transmit(*args, **kwargs)
    def watch_rx(*args, **kwargs):
        observed["rx"] = os.sched_getaffinity(0)
        return receive(*args, **kwargs)
    monkeypatch.setattr(bench, "transmit", watch_tx)
    monkeypatch.setattr(bench, "receive", watch_rx)
    bench.loopback(raw_run(1, 100, 10_000), 1, 128, 128, 1, tx_cpu=tx, rx_cpu=rx, warmup_ms=1)
    assert observed == {"tx": {tx}, "rx": {rx}}
    assert os.sched_getaffinity(0) == original
    with pytest.raises(RuntimeError):
        with affinity(tx):
            assert os.sched_getaffinity(0) == {tx}
            raise RuntimeError
    assert os.sched_getaffinity(0) == original


@pytest.mark.parametrize("writer", ["sync", "async"])
def test_standalone_sender_receiver_options(tmp_path, writer):
    config = Path(__file__).parents[1] / "docs/examples/raw/run.json"
    # Port zero lets the OS select a free loopback port for this receiver.
    tx_cpu, rx_cpu = [], []
    if hasattr(os, "sched_getaffinity"):
        allowed = os.sched_getaffinity(0)
        tx_cpu = ["--tx-cpu", str(min(allowed))]
        rx_cpu = ["--rx-cpu", str(max(allowed))]
    out = tmp_path / "sigmf"
    with subprocess.Popen(
        [BENCH.with_name("pluto-receive"), config, "--port", "0", "--output", out, "--writer", writer,
         "--expected-samples", "512", "--idle-ms", "50", "--initial-ms", "5000", *rx_cpu],
        text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as worker:
        ready = worker.stderr.readline()
        assert "Listening on UDP port" in ready
        port = ready.split()[-1]
        subprocess.run([BENCH.with_name("pluto-send"), config, "--port", port,
                        "--warmup-ms", "10", "--traffic-samples", "512", *tx_cpu],
                       check=True, timeout=10)
        report, err = worker.communicate(timeout=10)
        assert worker.returncode == 0, err
    assert json.loads(report)["samples"] == 1024
    assert json.loads(report)["writer"] == writer


def test_missing_stream_and_intact_peer(tmp_path):
    run = raw_run(1, 1090000000, 10000, "ci12_packed_le")
    with listen("127.0.0.1", 0) as sink, socket.socket(type=socket.SOCK_DGRAM) as src:
        src.connect(sink.getsockname())
        transmit(src, run, data_paths(run, 1), 256, 128, 0)
        rx = receive(sink, run, 2, tmp_path, expected=256, idle_ms=10)
    result = verify_recording(tmp_path, run, 2, 256, 128, rx["streams"])
    assert result == dict(verified_iq=256, recorded_bytes=1024,
                          startup_lost_samples=200, later_lost_samples=56)
