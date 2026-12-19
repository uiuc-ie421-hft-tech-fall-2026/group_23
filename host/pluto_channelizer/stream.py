"""UDP replay and recording. Python handles file metadata, C++ handles packets."""

import argparse
import json
import socket
import sys
import time
from pathlib import Path

from .config import WIDTH, Run, recording
from .sigmf_io import read_iq, stem, write_meta

try:
    from . import _stream
except ImportError as exc:
    raise ImportError("Build the native module first (README, Section A)") from exc

NO_FAULT = ("none", 0, 0, 0)


def data_paths(run, receivers, directory=None):
    return {key: str(stem(directory, *key).with_suffix(".sigmf-data")) if directory else ""
            for key in run.streams(receivers)}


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
                or any(c["core:frequency"] != run.channels[k] for c in captures)):
            raise ValueError(f"metadata disagrees with run.json for {path}")
        if (not captures or captures[0]["core:sample_start"] != 0
                or any(c.get("core:global_index", c["core:sample_start"]) != c["core:sample_start"]
                       for c in captures) or fields.get("pluto:missing_samples", 0)):
            raise ValueError("replay requires continuous input starting at zero")
        if fields.get("pluto:capture", {}).get("overflow_intervals"):
            raise ValueError("recorded radio overflow has an unknown gap position")
    if len(counts) != 1 or 0 in counts:
        raise ValueError("all streams must have equal nonzero sample counts")
    return paths, counts.pop()


def transmit(sock, run, paths, samples, block=256, mbps=None, fault=NO_FAULT, stride=0):
    if mbps is None:
        mbps = run.rate * len(paths) * WIDTH[run.encoding] * 8 / 1e6
    action, rx, k, seq = fault
    if action != "none" and ((rx, k) not in paths or seq < 0
                             or (seq + int(action == "reorder")) * block >= samples):
        raise ValueError("fault target outside recording")
    start = time.thread_time()
    tx = _stream.send(sock.fileno(), run.id, paths, run.encoding, samples, block,
                      mbps, fault, stride)
    tx["cpu_s"] = time.thread_time() - start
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


def receive(sock, run, receivers, directory=None, expected=0, initial_ms=10000,
            idle_ms=500, stride=0, strategy="drain"):
    paths = data_paths(run, receivers, directory)
    start = time.thread_time()
    result = _stream.receive(sock.fileno(), run.id, paths, run.encoding, initial_ms,
                             idle_ms, expected, stride, strategy == "drain")
    result["cpu_s"] = time.thread_time() - start
    result["buffer_bytes"] = sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)
    if not result["datagrams"]:
        raise TimeoutError(f"no matching packets, malformed={result['malformed']}, "
                           f"foreign={result['foreign']}")
    counts = result.pop("streams")
    result["streams"] = {}
    total = 0
    for (rx, k), stats in counts.items():
        segments = stats.pop("segments")
        total += stats["samples"]
        result["streams"][f"rx{rx}_ch{k:03d}"] = stats
        if directory is not None:
            write_meta(directory, run, rx, k, source="udp", segments=segments,
                       missing_samples=stats["missing_samples"], expected_samples=expected or None)
    result["samples"] = total
    duration = result["seconds"]
    result["received_mbps"] = 8e-6 * total * WIDTH[run.encoding] / duration if duration else None
    result["aggregate_msps"] = 1e-6 * total / duration if duration else None
    return result


def common(p):
    p.add_argument("--port", type=int, default=5000)
    p.add_argument("--receivers", type=int, choices=(1, 2), default=2)


def send_main():
    p = argparse.ArgumentParser(description="Replay continuous SigMF streams or generate test traffic")
    common(p)
    p.add_argument("config", type=Path, help="run.json, next to the recordings for replay")
    p.add_argument("--destination", default="127.0.0.1")
    p.add_argument("--traffic-samples", type=int, help="generate this many test pairs per stream")
    p.add_argument("--mbps", type=float, help="aggregate IQ payload target, 0 for unlimited")
    p.add_argument("--packet-samples", type=int, default=256)
    faults = p.add_mutually_exclusive_group()
    for name in ("drop", "duplicate", "reorder"):
        faults.add_argument("--" + name, nargs=3, type=int, metavar=("RX", "CHANNEL", "SEQ"))
    a = p.parse_args()
    run = Run.load(a.config)
    if a.traffic_samples is not None:
        paths, samples = data_paths(run, a.receivers), a.traffic_samples
    else:
        paths, samples = replay_paths(run, a.receivers, a.config.parent)
    fault = next(((name, *getattr(a, name)) for name in ("drop", "duplicate", "reorder")
                  if getattr(a, name)), NO_FAULT)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((a.destination, a.port))
        report = transmit(sock, run, paths, samples, a.packet_samples, a.mbps, fault)
    report.pop("trace")
    print(json.dumps(report, indent=2))


def receive_main():
    p = argparse.ArgumentParser(description="Receive I3 over IPv4 until an idle timeout")
    common(p)
    p.add_argument("config", type=Path)
    p.add_argument("--bind", default="127.0.0.1")
    p.add_argument("--output", type=Path, help="new recording directory, omit to discard")
    p.add_argument("--expected-samples", type=int, default=0, help="per stream, counts tail loss")
    p.add_argument("--buffer-bytes", type=int)
    p.add_argument("--strategy", choices=("poll", "drain"), default="drain")
    p.add_argument("--initial-ms", type=int, default=10000)
    p.add_argument("--idle-ms", type=int, default=500)
    a = p.parse_args()
    run = Run.load(a.config)
    with listen(a.bind, a.port, a.buffer_bytes) as sock:
        def record(directory):
            print(f"Listening on UDP port {sock.getsockname()[1]}", file=sys.stderr, flush=True)
            result = receive(sock, run, a.receivers, directory, a.expected_samples,
                             a.initial_ms, a.idle_ms, strategy=a.strategy)
            result.pop("trace")
            return json.dumps(result, indent=2)

        if a.output:
            with recording(a.output, run) as directory:
                report = record(directory)
                (directory / "stats.json").write_text(report + "\n")
        else:
            report = record(None)
    print(report)
