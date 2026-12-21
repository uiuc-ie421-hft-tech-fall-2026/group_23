"""A2: host receiver for the I3 stream, with loss and latency accounting.

Tracks every (run, rx, channel) stream separately: packets, samples, lost
packets (seq gaps) and lost samples (index gaps), late/duplicate packets,
malformed datagrams by reason, and arrival lag against the sample clock.
Optionally writes each stream as an I1 SigMF recording, gaps as capture
segments, so C can see exactly which samples are missing.

Arrival lag: for each packet, arrival_time - (first_arrival + elapsed sample
time). Its spread (max - min) is buffering/jitter added between the sample
clock and the socket; absolute latency needs a board-side timestamp.
"""

from __future__ import annotations

import argparse
import json
import socket
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import runcfg, sigmf_io
from .wire import DEFAULT_PORT, FLAG_UPSTREAM_LOSS, VERSION, PacketError, SampleFormat, decode_packet

SEQ_MOD = 1 << 32


@dataclass
class Loss:
    seq_first: int        # first missing seq (None if only the index jumped)
    packets: int
    index_first: int      # first missing sample index
    samples: int


@dataclass
class StreamStats:
    run_id: int
    rx_id: int
    channel_id: int
    packets: int = 0
    samples: int = 0
    lost_packets: int = 0
    lost_samples: int = 0
    late_or_dup: int = 0
    upstream_loss_flags: int = 0
    losses: list[Loss] = field(default_factory=list)
    next_seq: int | None = None
    next_index: int | None = None
    _t_first: float | None = None
    _idx_first: int = 0
    _lags: list[float] = field(default_factory=list)

    def lag_summary(self) -> dict:
        if not self._lags:
            return {}
        lag = np.asarray(self._lags) * 1e6
        lag -= lag.min()
        return {"lag_spread_us": float(lag.max()), "lag_p99_us": float(np.percentile(lag, 99)),
                "lag_mean_us": float(lag.mean())}

    def report(self) -> dict:
        d = {k: v for k, v in vars(self).items() if not k.startswith("_") and k != "losses"}
        d["losses"] = [vars(l) for l in self.losses]
        return d | self.lag_summary()


class Receiver:
    MAX_LAGS = 1_000_000

    def __init__(self, run: dict | None = None, outdir: Path | None = None):
        self.run = run
        self.outdir = outdir
        self.streams: dict[tuple[int, int, int], StreamStats] = {}
        self.writers: dict[tuple[int, int, int], sigmf_io.Writer] = {}
        self.malformed: Counter[str] = Counter()
        self.foreign_run = 0
        self.datagrams = 0
        self.bytes = 0

    def _rate(self, channel_id: int) -> float | None:
        return runcfg.stream_rate(self.run, channel_id) if self.run else None

    def _writer(self, key, fmt: SampleFormat) -> sigmf_io.Writer | None:
        if self.outdir is None:
            return None
        if key not in self.writers:
            run_id, rx, ch = key
            run = self.run if self.run and self.run["run_id"] == run_id else None
            # One recording directory per run (I1): the configured run goes in outdir itself.
            d = self.outdir if run or not self.run else self.outdir / f"run{run_id}"
            if run and not (d / "run.json").exists():
                sigmf_io.write_run(d, run)
            g = sigmf_io.global_meta(
                sample_rate=self._rate(ch) or 0, run_id=run_id, rx_id=rx, channel_id=ch, source="udp",
                recorder=sigmf_io.recorder_id("pluto-recv"), adc_bits=12,
                wire_encoding={SampleFormat.CI16: "ci16_le", SampleFormat.CI8: "ci8",
                               SampleFormat.CI12: "ci12_packed_le"}[fmt],
                wire_version=VERSION, wire_channel_id=ch)
            freq = runcfg.stream_frequency(run, ch) if run else None
            self.writers[key] = sigmf_io.Writer(d / sigmf_io.stream_name(rx, ch), g, freq)
        return self.writers[key]

    def feed(self, datagram: bytes, t_arrival: float | None = None) -> None:
        self.datagrams += 1
        self.bytes += len(datagram)
        try:
            h, iq = decode_packet(datagram)
        except PacketError as e:
            self.malformed[e.reason] += 1
            return
        if self.run and h.run_id != self.run["run_id"]:
            self.foreign_run += 1
        key = h.stream
        st = self.streams.get(key)
        if st is None:
            st = self.streams[key] = StreamStats(*key)
        if st.next_seq is not None:
            gap = (h.seq - st.next_seq) % SEQ_MOD
            if gap >= SEQ_MOD // 2 or h.first_sample_index < st.next_index:
                st.late_or_dup += 1
                return
            missing = h.first_sample_index - st.next_index
            if gap or missing:
                st.lost_packets += gap
                st.lost_samples += missing
                st.losses.append(Loss(st.next_seq if gap else None, gap, st.next_index, missing))
        if h.flags & FLAG_UPSTREAM_LOSS:
            st.upstream_loss_flags += 1
        st.packets += 1
        st.samples += h.num_samples
        st.next_seq = (h.seq + 1) % SEQ_MOD
        st.next_index = h.first_sample_index + h.num_samples
        rate = self._rate(h.channel_id)
        if t_arrival is not None and rate:
            if st._t_first is None:
                st._t_first, st._idx_first = t_arrival, st.next_index
            elif len(st._lags) < self.MAX_LAGS:
                st._lags.append(t_arrival - st._t_first - (st.next_index - st._idx_first) / rate)
        if (w := self._writer(key, h.sample_format)) is not None:
            # ci8 carries the top 8 of 12 bits; files are ci16 in ADC counts (I1), so x16.
            w.write(iq.astype(np.int32) * 16 if h.sample_format is SampleFormat.CI8 else iq, h.first_sample_index)

    def close(self) -> None:
        for (_, rx, ch), w in self.writers.items():
            s = self.streams.get((w.meta["global"]["pluto:run_id"], rx, ch))
            if s is not None:
                w.meta["global"]["pluto:upstream_loss_flags"] = s.upstream_loss_flags
            w.close()

    def report(self) -> dict:
        return {"datagrams": self.datagrams, "bytes": self.bytes, "malformed": dict(self.malformed),
                "foreign_run": self.foreign_run,
                "lost_packets": sum(s.lost_packets for s in self.streams.values()),
                "lost_samples": sum(s.lost_samples for s in self.streams.values()),
                "streams": [s.report() for s in sorted(self.streams.values(),
                                                        key=lambda s: (s.run_id, s.rx_id, s.channel_id))]}


def udp_rcvbuf_errors() -> int | None:
    """Kernel-side UDP drops (socket buffer full), from /proc/net/snmp."""
    try:
        lines = [l.split() for l in Path("/proc/net/snmp").read_text().splitlines() if l.startswith("Udp:")]
        return int(lines[1][lines[0].index("RcvbufErrors")])
    except (OSError, ValueError, IndexError):
        return None


def open_socket(bind: str = "0.0.0.0", port: int = DEFAULT_PORT, rcvbuf: int = 32 << 20) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
    sock.bind((bind, port))
    return sock


def serve(sock: socket.socket, rx: Receiver, seconds: float | None = None,
          idle_timeout: float | None = 2.0, progress=None) -> dict:
    """Receive until seconds elapse or idle_timeout passes with no packet (after the first)."""
    buf = bytearray(65536)
    kernel0 = udp_rcvbuf_errors()
    t_start = last = time.monotonic()
    next_progress = t_start + 1
    sock.settimeout(0.2)
    try:
        while True:
            now = time.monotonic()
            if seconds is not None and now - t_start >= seconds:
                break
            if idle_timeout is not None and rx.datagrams and now - last >= idle_timeout:
                break
            if progress and now >= next_progress:
                progress(rx)
                next_progress = now + 1
            try:
                n = sock.recv_into(buf)
            except TimeoutError:
                continue
            last = time.monotonic()
            rx.feed(bytes(buf[:n]), last)
    finally:
        rx.close()
    rep = rx.report()
    if kernel0 is not None and (k1 := udp_rcvbuf_errors()) is not None:
        rep["kernel_rcvbuf_errors"] = k1 - kernel0  # system-wide, not only this socket
    return rep


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Receive I3 UDP streams; count loss and lag; record SigMF.")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--bind", default="0.0.0.0")
    ap.add_argument("--run", type=Path, help="run.json (I2), for sample rates and metadata")
    ap.add_argument("--out", type=Path, help="write one SigMF recording per stream here")
    ap.add_argument("--seconds", type=float)
    ap.add_argument("--idle", type=float, default=2.0, help="stop after this long without packets")
    ap.add_argument("--json", action="store_true", help="print the full report as JSON")
    a = ap.parse_args(argv)

    rx = Receiver(runcfg.load(a.run) if a.run else None, a.out)
    if not a.run:
        print("no --run: sample rates unknown, so no lag stats and sample_rate 0 in recordings")
    sock = open_socket(a.bind, a.port)
    print(f"listening on {a.bind}:{a.port}")

    def progress(r: Receiver):
        print(f"{r.datagrams} pkts  {r.bytes / 1e6:.1f} MB  lost {sum(s.lost_packets for s in r.streams.values())}"
              f"  malformed {sum(r.malformed.values())}", flush=True)

    rep = serve(sock, rx, a.seconds, a.idle, progress)
    if a.json:
        print(json.dumps(rep, indent=2))
        return
    print(f"datagrams {rep['datagrams']}  lost packets {rep['lost_packets']}  lost samples "
          f"{rep['lost_samples']}  malformed {rep['malformed']}  kernel drops {rep.get('kernel_rcvbuf_errors')}")
    for s in rep["streams"]:
        print(f"  run {s['run_id']} rx {s['rx_id']} ch {s['channel_id']}: {s['packets']} pkts, "
              f"lost {s['lost_packets']} pkts / {s['lost_samples']} samples, late {s['late_or_dup']}, "
              + (f"lag spread {s['lag_spread_us']:.0f} us, p99 {s['lag_p99_us']:.0f} us" if "lag_spread_us" in s else "lag n/a"))
        for l in s["losses"]:
            print(f"    missing seq {l['seq_first']}+{l['packets']}, samples "
                  f"[{l['index_first']}, {l['index_first'] + l['samples']})")


if __name__ == "__main__":
    main()
