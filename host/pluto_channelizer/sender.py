"""Fake I3 sender: stands in for the board's packetizer (B7) until it exists.

Streams every (receiver, selected channel) of a run.json as UDP datagrams,
with synthetic samples from synth.py, paced in real time or as fast as
possible. --drop removes chosen packets so the receiver's loss accounting
can be checked.
"""

from __future__ import annotations

import argparse
import socket
import time
from collections.abc import Iterator
from pathlib import Path

import numpy as np

from . import runcfg, synth
from .wire import DEFAULT_PORT, HEADER_SIZE, Header, SampleFormat, encode_packet, max_samples


def to_format(iq12: np.ndarray, fmt: SampleFormat) -> np.ndarray:
    """12-bit-range int16 samples -> values that fit fmt (ci8 drops 4 LSBs, rounded)."""
    if fmt is SampleFormat.CI8:
        return np.clip(np.floor(iq12 / 16 + 0.5), -128, 127).astype(np.int16)
    return iq12


def packets(run: dict, seconds: float, fmt: SampleFormat = SampleFormat.CI16,
            samples_per_packet: int = 256, seed: int = 0,
            drop: set[tuple[int, int, int]] = frozenset(), pool: int | None = None,
            ) -> Iterator[tuple[float, Header, np.ndarray, bytes | None]]:
    """Yield (stream time in s, header, samples, datagram or None if dropped), round-robin.

    With pool=N only the first N packets of each stream are synthesized; later
    packets replay those payloads under new headers, which is fast enough to
    load a real link (the samples repeat, the seq/index accounting doesn't).
    """
    if fmt is SampleFormat.CI12 and samples_per_packet % 4:
        raise ValueError("ci12 needs samples_per_packet divisible by 4")
    stations = [synth.Station(c["center_frequency_hz"]) for c in run["selected_channels"]]
    scenes = synth.channel_scenes(run, stations, synth.default_receivers(run), seed)
    rate = run["output_sample_rate_hz"]
    n_pkts = int(seconds * rate) // samples_per_packet
    cache: dict = {}
    for seq in range(n_pkts):
        idx = seq * samples_per_packet
        for (rx, ch), scene in scenes.items():
            h = Header(rx, ch, run["run_id"], seq, idx, samples_per_packet, fmt)
            if pool and seq >= pool:
                iq, payload = cache[rx, ch, seq % pool]
                dg = h.pack() + payload
            else:
                iq = to_format(synth.quantize(scene.next(samples_per_packet)), fmt)
                dg = encode_packet(h, iq)
                if pool:
                    cache[rx, ch, seq] = iq, dg[HEADER_SIZE:]
            yield idx / rate, h, iq, (None if (rx, ch, seq) in drop else dg)


def send(run: dict, dest: tuple[str, int], seconds: float, realtime: bool = True, **kw) -> dict:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 << 20)
    sent = dropped = 0
    t0 = time.perf_counter()
    for t, _, _, dg in packets(run, seconds, **kw):
        if realtime and (wait := t0 + t - time.perf_counter()) > 0:
            time.sleep(wait)
        if dg is None:
            dropped += 1
            continue
        sock.sendto(dg, dest)
        sent += 1
    sock.close()
    return {"sent": sent, "dropped_on_purpose": dropped, "wall_s": time.perf_counter() - t0}


def parse_drop(s: str) -> tuple[int, int, int]:
    rx, ch, seq = (int(v) for v in s.split(":"))
    return rx, ch, seq


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Send a synthetic channelized run as I3 UDP packets.")
    ap.add_argument("--run", type=Path, help="run.json (default: LO 98.1, 99.1 + 97.1 MHz, 2 RX)")
    ap.add_argument("--dest", default=f"127.0.0.1:{DEFAULT_PORT}", help="host:port")
    ap.add_argument("--seconds", type=float, default=1.0)
    ap.add_argument("--format", choices=["ci16", "ci8", "ci12"], default="ci16")
    ap.add_argument("--samples", type=int, default=256, help="samples per packet")
    ap.add_argument("--mtu", type=int, default=1500)
    ap.add_argument("--max-rate", action="store_true", help="don't pace; send as fast as possible")
    ap.add_argument("--drop", action="append", default=[], metavar="RX:CH:SEQ",
                    help="skip this packet (repeatable)")
    ap.add_argument("--pool", type=int, default=None, metavar="N",
                    help="synthesize N packets per stream, then replay them (for link stress tests)")
    ap.add_argument("--write-run", type=Path, help="save the run.json used, for pluto-recv --run")
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args(argv)

    run = runcfg.load(a.run) if a.run else runcfg.make_run(1, 98_100_000, [99_100_000, 97_100_000])
    if a.write_run:
        runcfg.save(run, a.write_run)
    fmt = SampleFormat[a.format.upper()]
    if a.samples > (lim := max_samples(fmt, a.mtu)):
        ap.error(f"{a.samples} {a.format} samples don't fit MTU {a.mtu} (max {lim})")
    host, port = a.dest.rsplit(":", 1)
    stats = send(run, (host, int(port)), a.seconds, realtime=not a.max_rate, fmt=fmt,
                 samples_per_packet=a.samples, seed=a.seed, pool=a.pool, drop={parse_drop(d) for d in a.drop})
    print(stats)


if __name__ == "__main__":
    main()
