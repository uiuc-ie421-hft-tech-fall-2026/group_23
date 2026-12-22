"""Reproducible loopback load sweep. All reported rates are IQ payload only."""

import argparse
import csv
import itertools
import json
import math
import multiprocessing
import os
import platform
import select
import socket
import sys
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import nullcontext
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from .bench_recording import STARTUP_MS, verify_recording
from .bench_report import write_report
from .config import WIDTH, raw_run, recording
from .stream import (WIRE_VERSION, _stream, affinity, check_cpu, check_writer, data_paths,
                     listen, receive, transmit, writer_mask, writer_options)


def _receiver(cpu, *args, **kwargs):
    with affinity(cpu):
        return receive(*args, **kwargs)


def _wait_for_probe(sink, future):
    # The marker was queued before starting the only reader. Once it disappears,
    # the C++ receiver has opened any output files and entered recv().
    deadline = time.monotonic() + 2
    while select.select([sink], [], [], 0)[0]:
        if future.done():
            future.result()
            raise RuntimeError("receiver exited before consuming the probe")
        if time.monotonic() > deadline:
            raise TimeoutError("receiver did not consume the loopback probe")
        time.sleep(.0001)


def _socket_drops(sock):
    """Read only this trial's Linux UDP counter after the timed loops."""
    if sys.platform == "linux":
        try:
            inode = str(os.fstat(sock.fileno()).st_ino)
            with open("/proc/self/net/udp") as table:
                for line in table:
                    fields = line.split()
                    if len(fields) >= 13 and fields[9] == inode:
                        return int(fields[-1])
        except (OSError, ValueError):
            pass
    return None


def loopback(run, receivers, samples, block, mbps, buffer_bytes=None, stride=32, strategy="drain",
             *, warmup_ms=None, tx_cpu=None, rx_cpu=None, directory=None,
             writer="sync", ring_mib=None, writer_cpu=None):
    """One synthetic trial. A directory enables recording and must already exist."""
    check_writer(writer, directory is not None, ring_mib, writer_cpu)
    mask = writer_mask(writer, writer_cpu, rx_cpu)
    if run.encoding == "ci12_packed_le":
        # Synthetic load only. Real replays must never silently trim or pad data.
        samples += -samples % 4
    # Reject oversized trials before opening sockets or starting a waiting receiver.
    _stream.trace_slots(samples, block, receivers * len(run.channels), stride)
    if warmup_ms is not None and warmup_ms < 0:
        raise ValueError("warmup must be nonnegative")
    if directory is not None and warmup_ms is None:
        warmup_ms = 50
    probe = warmup_ms is not None
    with listen("127.0.0.1", 0, buffer_bytes) as sink, socket.socket(
            socket.AF_INET, socket.SOCK_DGRAM) as source, ThreadPoolExecutor(1) as worker:
        source.connect(sink.getsockname())
        gap_ms = 1e-3 * block * WIDTH[run.encoding] * 8 / mbps
        idle = max(150, math.ceil(5 * gap_ms))
        if probe:
            # One valid packet with a different ID. Never part of IQ, timing or loss.
            marker = raw_run(run.id ^ 1, 1_090_000_000, run.rate, run.encoding)
            transmit(source, marker, data_paths(marker, 1), 4, block=4, mbps=0)
            if not select.select([sink], [], [], 1)[0]:
                raise TimeoutError("loopback probe did not arrive")
        # Start the worker before pinning the sender so it inherits the original mask.
        future = worker.submit(_receiver, rx_cpu, sink, run, receivers, directory, expected=samples,
                               initial_ms=2000 + (warmup_ms or 0), idle_ms=idle,
                               stride=stride, strategy=strategy, block=block,
                               writer=writer, ring_mib=ring_mib, writer_cpus=mask)
        with affinity(tx_cpu):
            if probe:
                _wait_for_probe(sink, future)
                if warmup_ms:
                    time.sleep(warmup_ms / 1000)
            tx = transmit(source, run, data_paths(run, receivers), samples, block, mbps, stride=stride)
        rx = future.result()
        socket_drops = _socket_drops(sink)
    if tx["trace_omitted"] or rx["trace_omitted"]:
        raise RuntimeError("incomplete latency trace, increase --trace-stride")
    if probe and not rx["foreign"]:
        raise RuntimeError("receiver did not identify the loopback probe")
    verification = dict(verified_iq=None, recorded_bytes=None,
                        startup_lost_samples=None, later_lost_samples=None)
    if directory is not None:
        verification = verify_recording(directory, run, receivers, samples, block, rx["streams"])
    sent = {(r, k, offset): ns for r, k, offset, ns in tx["trace"]}
    latency = [(ns - sent[r, k, offset]) / 1000 for r, k, offset, ns in rx["trace"]]
    first_us = None
    if latency and tx["trace"][0][:3] == rx["trace"][0][:3]:
        first_us = latency[0]
    duration = max(tx["seconds"], rx["seconds"])
    stats = list(rx["streams"].values())
    return dict(
        run_id=run.id, wire_version=WIRE_VERSION, encoding=run.encoding, receivers=receivers,
        mode="record" if directory is not None else "discard", warmup_ms=warmup_ms,
        writer=rx["writer"], writer_cpu=writer_cpu, writer_cpu_pct=100 * rx["writer_cpu_s"] / duration,
        ring_bytes_per_stream=rx["ring_bytes_per_stream"], ring_peak_bytes=rx["ring_peak_bytes"],
        socket_drops=socket_drops, max_rx_pause_ms=rx["max_rx_pause_ms"],
        write_calls=rx["write_calls"], write_stalls=rx["write_stalls"], max_write_ms=rx["max_write_ms"],
        tx_cpu=tx_cpu, rx_cpu=rx_cpu, startup_ms=STARTUP_MS if directory is not None else None,
        **verification, packet_samples=block, samples_per_rx=samples, strategy=strategy,
        buffer_bytes=rx["buffer_bytes"], target_mbps=mbps, seconds=duration,
        target_msps_per_rx=run.rate / 1e6,
        sent_mbps=8e-6 * tx["payload_bytes"] / duration,
        received_mbps=8e-6 * rx["samples"] * WIDTH[run.encoding] / duration,
        aggregate_msps=1e-6 * rx["samples"] / duration,
        min_rx_msps=1e-6 * min(s["samples"] for s in stats) / duration,
        lost_packets=tx["packets"] - sum(s["packets"] for s in stats),
        lost_samples=samples * len(stats) - rx["samples"],
        duplicates=sum(s["duplicates"] for s in stats),
        reordered=sum(s["reordered"] for s in stats),
        invalid=rx["malformed"] + rx["foreign"] - int(probe) + sum(s["invalid"] for s in stats),
        tx_cpu_pct=100 * tx["cpu_s"] / duration, rx_cpu_pct=100 * rx["cpu_s"] / duration,
        trace_stride=stride, tx_trace_reserved=tx["trace_reserved"],
        rx_trace_reserved=rx["trace_reserved"], latency_count=len(latency), first_us=first_us,
        p50_us=float(np.median(latency)) if latency else None,
        p99_us=float(np.percentile(latency, 99)) if latency else None,
    )


def codec_bench(encoding, repeats=32):
    raw = np.random.default_rng(421).integers(-2048, 2048, (131072, 2), dtype="<i2")
    data = raw.tobytes()
    packed = _stream.transcode(data, encoding, False)
    restored = _stream.transcode(packed, encoding, True)
    error = raw.astype(float) - np.frombuffer(restored, "<i2").reshape(raw.shape)
    result = {"encoding": encoding, "bytes_per_iq": WIDTH[encoding],
              "rmse_counts": float(np.sqrt(np.mean(error ** 2))),
              "max_error_counts": int(np.abs(error).max())}
    for name, source, decode in [("pack", data, False), ("unpack", packed, True)]:
        start = time.perf_counter()
        for _ in range(repeats):
            _stream.transcode(source, encoding, decode)
        result[name + "_msps"] = len(raw) * repeats * 1e-6 / (time.perf_counter() - start)
    return result


def _trial(output, record, keep, run, *args, **kwargs):
    """Limit temporary storage to one trial. Only publish verified files."""
    if not record:
        return loopback(run, *args, **kwargs)
    root = output / "recordings"
    storage = nullcontext(root) if keep else TemporaryDirectory(dir=output, prefix=".trial-")
    with storage as parent:
        with recording(Path(parent) / f"run-{run.id:04d}", run) as directory:
            row = loopback(run, *args, **kwargs, directory=directory)
            (directory / "stats.json").write_text(json.dumps(row, indent=2) + "\n")
    return row


def _sweep(a, rates):
    placements = [(a.tx_cpu, a.rx_cpu, a.writer_cpu)]
    if a.compare_auto:
        placements.insert(0, (None, None, None))
    modes = ("sync", "async") if a.writer == "both" else (a.writer,)
    variants = list(itertools.product(a.warmup_ms, placements, modes))
    for repeat in range(a.repeat):
        for case in itertools.product(a.receivers, a.blocks, rates, a.encodings, a.strategies):
            # Alternate order so a single variant doesn't always go first.
            for variant in (reversed(variants) if repeat % 2 else variants):
                yield *case, *variant


def _workload(target, fixed_msps, count, fmt, seconds):
    mbps = target * 8 * WIDTH[fmt] * count if fixed_msps else target
    rate = max(1, round(mbps * 1e6 / (8 * WIDTH[fmt] * count)))
    return mbps, rate, max(1, round(rate * seconds))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path, help="new benchmark directory")
    targets = p.add_mutually_exclusive_group()
    targets.add_argument("--rates", type=float, nargs="+", help="aggregate IQ payload in Mb/s")
    targets.add_argument("--msps", type=float, nargs="+", help="complex MSPS per receiver")
    p.add_argument("--encodings", choices=WIDTH, nargs="+", default=list(WIDTH))
    p.add_argument("--receivers", type=int, choices=(1, 2), nargs="+", default=[2])
    p.add_argument("--blocks", type=int, nargs="+", default=[256])
    p.add_argument("--seconds", type=float, default=1)
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--buffer-bytes", type=int)
    p.add_argument("--trace-stride", type=int, default=32,
                   help="time every Nth packet per stream (up to 1,048,576 timestamps per side)")
    p.add_argument("--strategies", choices=("poll", "drain"), nargs="+", default=["drain"])
    p.add_argument("--warmup-ms", type=int, nargs="+",
                   help="pause after receiver probe, once per trial (record default 50 ms)")
    p.add_argument("--tx-cpu", type=int, help="Linux sender CPU number")
    p.add_argument("--rx-cpu", type=int, help="Linux receiver CPU number")
    p.add_argument("--compare-auto", action="store_true", help="also test without pinning")
    writer_options(p, compare=True)
    p.add_argument("--record", action="store_true", help="write and verify SigMF on each trial")
    p.add_argument("--keep-recordings", action="store_true", help="retain verified files with --record")
    p.add_argument("--fresh-process", action="store_true", help="start a new Python process per trial")
    p.add_argument("--plot", action=argparse.BooleanOptionalAction,
                   help="generate comparison plots (automatic with the plot extra)")
    a = p.parse_args()
    if not a.msps and not a.rates:
        a.rates = [100, 400, 600, 800]
    rates = a.msps or a.rates
    if not 1 <= a.trace_stride < 2**32:
        p.error("--trace-stride must be a positive 32-bit integer")
    if a.buffer_bytes is not None and not 0 < a.buffer_bytes < 2**31:
        p.error("--buffer-bytes must be a positive signed 32-bit integer")
    if a.keep_recordings and not a.record:
        p.error("--keep-recordings requires --record")
    if a.compare_auto and a.tx_cpu is None and a.rx_cpu is None:
        p.error("--compare-auto requires --tx-cpu or --rx-cpu")
    try:
        check_writer(a.writer, a.record, a.ring_mib, a.writer_cpu)
        check_cpu(a.tx_cpu)
        check_cpu(a.rx_cpu)
    except ValueError as exc:
        p.error(str(exc))
    if a.warmup_ms is None:
        a.warmup_ms = [50] if a.record else [None]
    elif any(not 0 <= ms <= 2**31 - 1 - 2000 for ms in a.warmup_ms):
        p.error("--warmup-ms must be nonnegative and fit the receiver timeout")
    if a.plot is None:
        a.plot = find_spec("matplotlib") is not None
    elif a.plot and find_spec("matplotlib") is None:
        p.error("--plot needs matplotlib, install the plot extra")
    if (any(rate <= 0 or not math.isfinite(rate) for rate in rates)
            or not math.isfinite(a.seconds) or a.seconds <= 0 or a.repeat < 1
            or any(b < 1 for b in a.blocks)):
        p.error("use positive rates, durations, repetitions and IQ pairs per packet")
    if "ci12_packed_le" in a.encodings and any(b % 4 for b in a.blocks):
        p.error("packed ci12 requires a multiple of 4 IQ pairs per packet")
    for fmt in a.encodings:
        limit = _stream.max_samples(fmt, 1500)
        if any(b > limit for b in a.blocks):
            p.error(f"MTU 1500 allows up to {limit} IQ pairs per packet for {fmt}")
        # Check the largest trace in each case before creating a partial sweep.
        for count in a.receivers:
            try:
                _, _, samples = _workload(max(rates), bool(a.msps), count, fmt, a.seconds)
                _stream.trace_slots(samples, min(a.blocks), count, a.trace_stride)
            except ValueError as exc:
                p.error(str(exc))
            except (TypeError, OverflowError):
                p.error("sample count is too large, shorten the trial or reduce the rate")
    if a.output.exists():
        p.error("choose a new output directory")
    a.output.mkdir(parents=True)
    environment = {"platform": platform.platform(), "python": platform.python_version(),
                   "mode": "loopback", "wire_version": WIRE_VERSION,
                   "header_bytes": _stream.HEADER_SIZE, "options": vars(a),
                   "argv": sys.argv[1:], "trace_stride": a.trace_stride,
                   "allowed_cpus": sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None}
    (a.output / "environment.json").write_text(json.dumps(environment, default=str, indent=2))
    codecs = [codec_bench(fmt) for fmt in a.encodings]
    (a.output / "codecs.json").write_text(json.dumps(codecs, indent=2))
    rows = []
    with (a.output / "results.csv").open("w", newline="") as file:
        for index, case in enumerate(_sweep(a, rates), start=1):
            count, block, target, fmt, strategy, warmup, (tx_cpu, rx_cpu, writer_cpu), mode = case
            mbps, rate, samples = _workload(target, bool(a.msps), count, fmt, a.seconds)
            run = raw_run(index, 1_090_000_000, rate, fmt)
            args = (a.output, a.record, a.keep_recordings, run, count, samples, block, mbps, a.buffer_bytes)
            options = dict(strategy=strategy, warmup_ms=warmup, tx_cpu=tx_cpu, rx_cpu=rx_cpu,
                           stride=a.trace_stride, writer=mode,
                           ring_mib=a.ring_mib if mode == "async" else None,
                           writer_cpu=writer_cpu if mode == "async" else None)
            if a.fresh_process:
                with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as pool:
                    row = pool.submit(_trial, *args, **options).result()
            else:
                row = _trial(*args, **options)
            if not rows:
                writer = csv.DictWriter(file, fieldnames=row.keys())
                writer.writeheader()
            rows.append(row)
            writer.writerow(row)
            file.flush()
            placement = "/".join("auto" if cpu is None else str(cpu) for cpu in (tx_cpu, rx_cpu))
            lead = "no probe" if warmup is None else f"{warmup} ms lead"
            print(f"Run {index} {row['writer']} {strategy} {fmt} {count} RX {block} pairs, {lead}, CPU {placement}, "
                  f"target {mbps:g} Mb/s, "
                  f"received {row['received_mbps']:.1f} Mb/s, lost {row['lost_samples']} pairs",
                  flush=True)
            if a.record:
                queue = (f"peak ring {row['ring_peak_bytes']}/{row['ring_bytes_per_stream']} bytes, "
                         if mode == "async" else "")
                print(f"  Longest RX interval {row['max_rx_pause_ms']:.3f} ms, {queue}"
                      f"{row['write_stalls']} writes >= 1 ms, longest {row['max_write_ms']:.3f} ms")
                print(f"  Verified {row['verified_iq']} IQ pairs, missing in first {STARTUP_MS} ms "
                      f"{row['startup_lost_samples']}, later {row['later_lost_samples']}", flush=True)
    write_report(rows, a.output, environment, fixed_samples=bool(a.msps))
    print(f"Report saved to {a.output / 'report.md'}")
