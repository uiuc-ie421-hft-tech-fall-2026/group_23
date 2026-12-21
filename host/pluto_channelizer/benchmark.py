"""Reproducible loopback load sweep. All reported rates are IQ payload only."""

import argparse
import csv
import itertools
import json
import math
import platform
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from .config import WIDTH, raw_run
from .stream import WIRE_VERSION, _stream, data_paths, listen, receive, transmit


def loopback(run, receivers, samples, block, mbps, buffer_bytes=None, stride=32, strategy="drain"):
    """Correlate sparse monotonic timestamps from two threads in the same process."""
    if run.encoding == "ci12_packed_le":
        # Synthetic load only. Real replays must never silently trim or pad data.
        samples += -samples % 4
    with listen("127.0.0.1", 0, buffer_bytes) as sink, socket.socket(
            socket.AF_INET, socket.SOCK_DGRAM) as source, ThreadPoolExecutor(1) as worker:
        source.connect(sink.getsockname())
        gap_ms = 1e-3 * block * WIDTH[run.encoding] * 8 / mbps
        idle = max(150, math.ceil(5 * gap_ms))
        future = worker.submit(receive, sink, run, receivers, expected=samples,
                               initial_ms=2000, idle_ms=idle, stride=stride, strategy=strategy)
        tx = transmit(source, run, data_paths(run, receivers), samples, block, mbps, stride=stride)
        rx = future.result()
    sent = {(r, k, offset): ns for r, k, offset, ns in tx["trace"]}
    latency = [(ns - sent[r, k, offset]) / 1000 for r, k, offset, ns in rx["trace"]]
    duration = max(tx["seconds"], rx["seconds"])
    stats = list(rx["streams"].values())
    return dict(
        run_id=run.id, wire_version=WIRE_VERSION, encoding=run.encoding, receivers=receivers,
        packet_samples=block, samples_per_rx=samples, strategy=strategy,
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
        invalid=rx["malformed"] + rx["foreign"] + sum(s["invalid"] for s in stats),
        tx_cpu_pct=100 * tx["cpu_s"] / duration, rx_cpu_pct=100 * rx["cpu_s"] / duration,
        latency_count=len(latency),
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


def plot(rows, path, fixed_samples=False):
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt

    fig, axes = plt.subplots(2, 2, figsize=(11, 8), layout="constrained")
    metrics = [("received_mbps", "Received payload (Mb/s)"), ("lost_samples", "Missing IQ pairs (millions)"),
               ("p99_us", "99th percentile latency (ms)"), ("rx_cpu_pct", "Receiver CPU (% of core)")]
    target, xlabel = "target_mbps", "Target payload (Mb/s)"
    if fixed_samples:
        target, xlabel = "target_msps_per_rx", "Target per receiver (MSPS)"
        metrics[0] = ("min_rx_msps", "Slower receiver (MSPS)")
    groups = {}
    for row in rows:
        key = (row["encoding"], row["receivers"], row["packet_samples"], row["strategy"])
        groups.setdefault(key, []).append(row)
    scale = {"lost_samples": 1e6, "p99_us": 1000}
    colors = {}
    for ax, (field, label) in zip(axes.flat, metrics):
        for (fmt, count, block, strategy), group in groups.items():
            by_rate = {}
            for row in group:
                if row[field] is not None:
                    by_rate.setdefault(row[target], []).append(row[field])
            rates = sorted(by_rate)
            medians = [np.median(by_rate[r]) / scale.get(field, 1) for r in rates]
            color = colors.setdefault((fmt, count, block), f"C{len(colors) % 10}")
            ax.plot(rates, medians, "--x" if strategy == "poll" else "-o", color=color,
                    label=f"{fmt}, {count} RX, {block} pairs, {strategy}")
        ax.set(xlabel=xlabel, ylabel=label)
        ax.set_ylim(bottom=0)
        ax.grid(alpha=.2)
    fig.legend(*axes[0, 0].get_legend_handles_labels(), loc="outside lower center",
               ncols=min(3, len(groups)), fontsize=8)
    fig.suptitle("UDP loopback · median per target · synthetic samples · no disk writes")
    fig.savefig(path, dpi=150)
    plt.close(fig)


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
    p.add_argument("--strategies", choices=("poll", "drain"), nargs="+", default=["drain"])
    p.add_argument("--plot", action="store_true")
    a = p.parse_args()
    if not a.msps and not a.rates:
        a.rates = [100, 400, 600, 800]
    rates = a.msps or a.rates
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
    a.output.mkdir(parents=True)
    environment = {"platform": platform.platform(), "python": platform.python_version(),
                   "mode": "loopback", "wire_version": WIRE_VERSION,
                   "header_bytes": _stream.HEADER_SIZE, "options": vars(a)}
    (a.output / "environment.json").write_text(json.dumps(environment, default=str, indent=2))
    codecs = [codec_bench(fmt) for fmt in a.encodings]
    (a.output / "codecs.json").write_text(json.dumps(codecs, indent=2))
    rows = []
    sweep = itertools.product(range(a.repeat), a.receivers, a.blocks, rates, a.encodings, a.strategies)
    with (a.output / "results.csv").open("w", newline="") as file:
        for index, (_, count, block, target, fmt, strategy) in enumerate(sweep, start=1):
            mbps = target * 8 * WIDTH[fmt] * count if a.msps else target
            rate = max(1, round(mbps * 1e6 / (8 * WIDTH[fmt] * count)))
            run = raw_run(index, 1_090_000_000, rate, fmt)
            row = loopback(run, count, max(1, round(rate * a.seconds)), block, mbps,
                           a.buffer_bytes, strategy=strategy)
            if not rows:
                writer = csv.DictWriter(file, fieldnames=row.keys())
                writer.writeheader()
            rows.append(row)
            writer.writerow(row)
            file.flush()
            print(f"{strategy} {fmt} {count} RX {block} pairs, target {mbps:g} Mb/s, "
                  f"received {row['received_mbps']:.1f} Mb/s, lost {row['lost_samples']} pairs")
    if a.plot:
        plot(rows, a.output / "loopback.png", fixed_samples=bool(a.msps))
