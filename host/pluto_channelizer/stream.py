"""UDP replay and recording. Python handles file metadata, C++ handles packets."""

import argparse
import json
import os
import socket
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from .config import WIDTH, Run, recording
from .sigmf_io import read_iq, stem, write_meta

try:
    from . import _stream
except ImportError as exc:
    raise ImportError("Build the native module first (README, Section A)") from exc

NO_FAULT = ("none", 0, 0, 0)
DEFAULT_PORT = 50000
WIRE_VERSION = _stream.WIRE_VERSION


def check_cpu(cpu):
    if cpu is None:
        return
    if not hasattr(os, "sched_setaffinity") or not hasattr(os, "sched_getaffinity"):
        raise ValueError("CPU pinning requires Linux, omit the CPU options on this host")
    allowed = os.sched_getaffinity(0)
    if cpu not in allowed:
        raise ValueError(f"CPU {cpu} unavailable, allowed CPUs are {sorted(allowed)}")


@contextmanager
def affinity(cpu):
    """Pin only the calling thread and restore its mask, even on failure."""
    if cpu is None:
        yield
        return
    check_cpu(cpu)
    original = os.sched_getaffinity(0)
    os.sched_setaffinity(0, {cpu})
    try:
        yield
    finally:
        os.sched_setaffinity(0, original)


def data_paths(run, receivers, directory=None):
    return {key: str(stem(directory, *key).with_suffix(".sigmf-data")) if directory else ""
            for key in run.streams(receivers)}


def wire_paths(run, paths):
    return {(rx, run.wire_channel(k)): path for (rx, k), path in paths.items()}


def replay_paths(run, receivers, directory):
    paths = data_paths(run, receivers, directory)
    counts = set()
    for (rx, k), path in paths.items():
        iq, meta = read_iq(path)
        counts.add(len(iq))
        fields = meta["global"]
        captures = meta["captures"]
        if (fields["core:sample_rate"] != run.rate or fields["pluto:run_id"] != run.id
                or fields["pluto:rx_id"] != rx or fields["pluto:channel_id"] != k
                or fields.get("pluto:wire_encoding", run.encoding) != run.encoding
                or fields.get("pluto:wire_channel_id", run.wire_channel(k)) != run.wire_channel(k)
                or any(c["core:frequency"] != run.channels[k] for c in captures)):
            raise ValueError(f"metadata disagrees with run.json for {path}")
        if (not captures or captures[0]["core:sample_start"] != 0
                or any(c.get("core:global_index", c["core:sample_start"]) != c["core:sample_start"]
                       for c in captures) or fields.get("pluto:missing_samples", 0)
                or fields.get("pluto:upstream_loss_flags", 0)):
            raise ValueError("replay requires continuous input starting at zero")
        if fields.get("pluto:capture", {}).get("overflow_intervals"):
            raise ValueError("recorded radio overflow has an unknown gap position")
    if len(counts) != 1 or 0 in counts:
        raise ValueError("all streams must have equal nonzero sample counts")
    return paths, counts.pop()


def transmit(sock, run, paths, samples, block=256, mbps=None, fault=NO_FAULT, stride=0,
             wire_version=WIRE_VERSION, mtu=1500):
    if mbps is None:
        mbps = run.rate * len(paths) * WIDTH[run.encoding] * 8 / 1e6
    action, rx, k, seq = fault
    needs_next = action in ("reorder", "upstream-loss")
    if action != "none" and ((rx, k) not in paths or seq < 0
                             or (seq + int(needs_next)) * block >= samples):
        raise ValueError("fault target outside recording")
    fault = (action, rx, run.wire_channel(k), seq)
    start = time.thread_time()
    tx = _stream.send(sock.fileno(), run.id, wire_paths(run, paths), run.encoding, samples,
                      block, mbps, fault, stride, wire_version, mtu)
    tx["cpu_s"] = time.thread_time() - start
    tx["wire_version"] = wire_version
    tx["wire_encoding"] = run.encoding
    tx["target_mbps"] = mbps
    tx["sent_mbps"] = 8e-6 * tx["payload_bytes"] / max(tx["seconds"], 1e-9)
    return tx


def listen(address, port, buffer_bytes=None):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        if buffer_bytes:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, buffer_bytes)
        sock.bind((address, port))
        return sock
    except Exception:
        sock.close()
        raise


def writer_options(parser, *, compare=False):
    parser.add_argument("--writer", choices=("sync", "async", "both") if compare else ("sync", "async"),
                        default="sync", help="SigMF write mode (default sync)")
    parser.add_argument("--ring-mib", type=int, help="total async ring storage in MiB (default 16)")
    parser.add_argument("--writer-cpu", type=int, help="Linux CPU for the async writer thread")


def check_writer(writer, recording, ring_mib, writer_cpu):
    if writer == "sync":
        if ring_mib is not None or writer_cpu is not None:
            raise ValueError("--ring-mib and --writer-cpu require an async writer")
        return
    if writer not in ("async", "both") or not recording:
        raise ValueError("async writer requires recording")
    if ring_mib is not None and not 1 <= ring_mib <= 256:
        raise ValueError("--ring-mib must be between 1 and 256")
    check_cpu(writer_cpu)


def writer_mask(writer, writer_cpu, rx_cpu):
    # A thread inherits its creator's mask. Save the original before RX is pinned.
    if writer_cpu is not None:
        return [writer_cpu]
    if writer == "async" and rx_cpu is not None:
        return sorted(os.sched_getaffinity(0))
    return []


def receive(sock, run, receivers, directory=None, expected=0, initial_ms=10000,
            idle_ms=500, stride=0, strategy="drain", wire_version=WIRE_VERSION, *, block=0,
            writer="sync", ring_mib=None, writer_cpus=(), ready_callback=None):
    """Use block only to size the timing trace. Zero means unknown packet size."""
    if writer not in ("sync", "async"):
        raise ValueError("choose sync or async for one recording")
    check_writer(writer, directory is not None, ring_mib, None)
    paths = data_paths(run, receivers, directory)
    start = time.thread_time()
    result = _stream.receive(sock.fileno(), run.id, wire_paths(run, paths), run.encoding,
                             initial_ms, idle_ms, expected, stride, strategy == "drain", wire_version,
                             block, (ring_mib or 16) if writer == "async" else 0, writer_cpus,
                             ready_callback)
    result["writer"] = writer if directory is not None else "none"
    result["cpu_s"] = time.thread_time() - start
    result["wire_version"] = wire_version
    result["wire_encoding"] = run.encoding
    result["buffer_bytes"] = sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)
    if not result["datagrams"]:
        raise TimeoutError(f"no matching packets, malformed={result['malformed']}, "
                           f"foreign={result['foreign']}, format_mismatches={result['format_mismatches']}, "
                           f"version_mismatches={result['version_mismatches']}")
    counts = result.pop("streams")
    result["streams"] = {}
    total = 0
    for rx, k in paths:
        stats = counts[rx, run.wire_channel(k)]
        segments = stats.pop("segments")
        total += stats["samples"]
        result["streams"][f"rx{rx}_ch{k:03d}"] = stats
        if directory is not None:
            write_meta(directory, run, rx, k, source="udp", segments=segments,
                       wire_version=wire_version, wire_channel_id=run.wire_channel(k),
                       upstream_loss_flags=stats["upstream_loss_flags"],
                       missing_samples=stats["missing_samples"], expected_samples=expected or None)
    if directory is not None and result["written_bytes"] != 4 * total:
        raise RuntimeError("incomplete SigMF write")
    result["samples"] = total
    duration = result["seconds"]
    result["received_mbps"] = 8e-6 * total * WIDTH[run.encoding] / duration if duration else None
    result["aggregate_msps"] = 1e-6 * total / duration if duration else None
    return result


def common(p):
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--wire-version", type=int, choices=(1, 2), default=WIRE_VERSION,
                   help="24-byte I3 header, 2 by default or 1 for Adi's draft")
    p.add_argument("--receivers", type=int, choices=(1, 2), default=2)


def send_main():
    p = argparse.ArgumentParser(description="Replay continuous SigMF streams or generate test traffic")
    common(p)
    p.add_argument("config", type=Path, help="run.json, next to the recordings for replay")
    p.add_argument("--destination", default="127.0.0.1")
    p.add_argument("--tx-cpu", type=int, help="Linux CPU number for the sender")
    p.add_argument("--warmup-ms", type=int, default=0, help="pause once before sending")
    p.add_argument("--traffic-samples", type=int, help="generate this many test pairs per stream")
    p.add_argument("--mbps", type=float, help="aggregate IQ payload target, 0 for unlimited")
    p.add_argument("--packet-samples", type=int, default=256)
    p.add_argument("--mtu", type=int, default=1500, help="IPv4 path MTU in bytes")
    faults = p.add_mutually_exclusive_group()
    fault_names = ("drop", "duplicate", "reorder", "upstream-loss")
    for name in fault_names:
        faults.add_argument("--" + name, dest=name, nargs=3, type=int,
                            metavar=("RX", "CHANNEL", "SEQ"))
    a = p.parse_args()
    if a.warmup_ms < 0:
        p.error("--warmup-ms must be nonnegative")
    run = Run.load(a.config)
    if a.traffic_samples is not None:
        paths, samples = data_paths(run, a.receivers), a.traffic_samples
    else:
        paths, samples = replay_paths(run, a.receivers, a.config.parent)
    fault = next(((name, *getattr(a, name)) for name in fault_names
                  if getattr(a, name)), NO_FAULT)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((a.destination, a.port))
        try:
            with affinity(a.tx_cpu):
                if a.warmup_ms:
                    time.sleep(a.warmup_ms / 1000)
                report = transmit(sock, run, paths, samples, a.packet_samples, a.mbps, fault,
                                  wire_version=a.wire_version, mtu=a.mtu)
        except ValueError as exc:
            p.error(str(exc))
    report.pop("trace")
    print(json.dumps(report, indent=2))


def receive_main():
    p = argparse.ArgumentParser(description="Receive I3 over IPv4 until an idle timeout")
    common(p)
    p.add_argument("config", type=Path)
    p.add_argument("--bind", default="127.0.0.1")
    p.add_argument("--rx-cpu", type=int, help="Linux CPU number for the receiver")
    writer_options(p)
    p.add_argument("--output", type=Path, help="new recording directory, omit to discard")
    p.add_argument("--expected-samples", type=int, default=0, help="per stream, counts tail loss")
    p.add_argument("--buffer-bytes", type=int)
    p.add_argument("--strategy", choices=("poll", "drain"), default="drain")
    p.add_argument("--initial-ms", type=int, default=10000)
    p.add_argument("--idle-ms", type=int, default=500)
    a = p.parse_args()
    run = Run.load(a.config)
    try:
        check_cpu(a.rx_cpu)
        check_writer(a.writer, a.output is not None, a.ring_mib, a.writer_cpu)
        mask = writer_mask(a.writer, a.writer_cpu, a.rx_cpu)
    except ValueError as exc:
        p.error(str(exc))
    with affinity(a.rx_cpu), listen(a.bind, a.port, a.buffer_bytes) as sock:
        def record(directory):
            def ready():
                print(f"Listening on UDP port {sock.getsockname()[1]}", file=sys.stderr, flush=True)
            result = receive(sock, run, a.receivers, directory, a.expected_samples,
                             a.initial_ms, a.idle_ms, strategy=a.strategy, wire_version=a.wire_version,
                             writer=a.writer, ring_mib=a.ring_mib, writer_cpus=mask, ready_callback=ready)
            result["writer_cpu"] = a.writer_cpu
            result.pop("trace")
            return json.dumps(result, indent=2)

        if a.output:
            with recording(a.output, run) as directory:
                report = record(directory)
                (directory / "stats.json").write_text(report + "\n")
        else:
            report = record(None)
    print(report)
