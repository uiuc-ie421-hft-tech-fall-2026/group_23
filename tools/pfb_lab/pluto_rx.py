#!/usr/bin/env python3
"""Check the lab Pluto from a lab host with Python 3, using the libiio 0.24 IIOD protocol.

Default: read context and rates only. --capture: briefly use the RX DMA buffer
when the SDR is available. Never set attributes or open a TX device.
"""
import argparse
import datetime
import json
import os
from pathlib import Path
import re
import socket
import struct
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

ADDRESS = (os.environ.get("PFB_RADIO"), 30431)
STORAGE = Path(os.environ["PFB_WORK"]) if os.environ.get("PFB_WORK") else None
BLOCK = 65536  # complex samples
COUNT = 32 * BLOCK
MASK = "00000003"  # voltage0 = I, voltage1 = Q
FORMAT = "le:S12/16>>0"


class IIOD:
    """Small subset of the text protocol. Never mix raw socket and buffered reads."""
    def __init__(self, sock, reader):
        self.sock = sock
        self.reader = reader
        self.op = "connect"

    def send(self, command):
        self.op = command.split()[0]
        self.sock.sendall(command.encode("ascii") + b"\r\n")

    def number(self):
        line = self.reader.readline(32)
        if not re.fullmatch(rb"-?[0-9]{1,10}\r?\n", line):
            raise ValueError(f"{self.op}: missing or invalid IIOD response {line!r}")
        number = int(line)
        if number < 0:
            raise OSError(-number, f"{self.op}: {os.strerror(-number)}")
        return number

    def exact(self, count):
        data = self.reader.read(count)
        if len(data) != count:
            raise ValueError(f"{self.op}: short read ({len(data)} of {count} bytes)")
        return data

    def query(self, command):
        self.send(command)
        size = self.number()
        if size > 4 * 1024 * 1024:
            raise ValueError(f"{self.op}: excessive response size")
        data = self.exact(size)
        if self.exact(1) != b"\n":
            raise ValueError(f"{self.op}: missing final newline")
        # The v0.24 local backend counts the terminating NUL in sysfs values.
        return data.rstrip(b"\x00")

    def control(self, command):
        self.send(command)
        if self.number() != 0:
            raise ValueError(f"{self.op}: unexpected IIOD status")

    def receive(self, device):
        # One finite request. The first chunk alone carries a channel mask.
        goal = COUNT * 4
        data = bytearray()
        self.control(f"OPEN {device} {BLOCK} {MASK}")
        started = datetime.datetime.now(datetime.timezone.utc).isoformat()
        t0 = time.monotonic()
        self.send(f"READBUF {device} {goal}")
        while len(data) < goal:
            size = self.number()
            if size == 0 or size % 4 or size > goal - len(data):
                raise ValueError(f"READBUF: invalid chunk of {size} bytes after {len(data)} bytes")
            if not data:
                actual = self.reader.readline(32)
                if actual != MASK.encode() + b"\n":
                    raise ValueError(f"RX mask {actual!r} differs from {MASK}. Check shared SDR usage.")
            data.extend(self.exact(size))
        elapsed = time.monotonic() - t0
        self.control(f"CLOSE {device}")
        # On a framing error the caller closes the socket to release the buffer.
        return data, started, elapsed


def get_device(ctx, name):
    dev = ctx.find(f"device[@name='{name}']")
    if dev is None or not re.fullmatch(r"iio:device[0-9]+", dev.get("id", "")):
        raise ValueError(f"Missing or invalid {name} device")
    return dev


def inspect(client):
    ctx = ET.fromstring(client.query("PRINT"))
    if ctx.tag != "context":
        raise ValueError("Expected an IIO context")
    attrs = {e.get("name"): e.get("value") for e in ctx.findall("context-attribute")}
    print("Network IIO OK.", attrs.get("hw_model", "Pluto"), attrs.get("fw_version", ""))
    rx = get_device(ctx, "cf-ad9361-lpc")
    device = rx.get("id")
    phy = get_device(ctx, "ad9361-phy").get("id")
    channels = [c for c in rx.findall("channel") if c.find("scan-element") is not None]
    channels.sort(key=lambda c: int(c.find("scan-element").get("index", "-1")))
    if not 2 <= len(channels) <= 32:
        raise ValueError("Unexpected number of RX scan elements")
    for i, channel in enumerate(channels[:2]):
        scan = channel.find("scan-element")
        if (channel.get("type"), channel.get("id"), scan.get("index"), scan.get("format")) != (
                "input", f"voltage{i}", str(i), FORMAT):
            raise ValueError(f"Unexpected RX layout at index {i}: {channel.get('id')} {scan.attrib}")
    rate = int(client.query(f"READ {device} INPUT voltage0 sampling_frequency"))
    lo = int(client.query(f"READ {phy} OUTPUT altvoltage0 frequency"))
    if rate <= 0 or lo <= 0:
        raise ValueError("Invalid RX rate or LO")
    print(f"RX {device} voltage0/1, {FORMAT}. Rate {rate:,} samples/s. LO {lo:,} Hz.")
    print(f"Expected payload for one I/Q pair at this setting: {4*rate/1e6:.3f} MB/s.")
    return dict(host=ADDRESS[0], model=attrs.get("hw_model"), firmware=attrs.get("fw_version"),
                device=device, rx_lo_hz=lo, sample_rate_hz=rate, scan_format=FORMAT,
                channels=["voltage0", "voltage1"], format="headerless interleaved little-endian int16 I,Q")


def save(data, meta, started, elapsed):
    # Compute statistics after timing. Never silently normalize unexpected samples.
    low, high = [32767, 32767], [-32768, -32768]
    for pair in struct.iter_unpack("<hh", data):
        for k, v in enumerate(pair):
            if v < low[k]:
                low[k] = v
            if v > high[k]:
                high[k] = v
    speed = len(data) / elapsed / 1e6
    print(f"Received {len(data):,} bytes ({len(data)//4:,} complex samples) in {elapsed:.3f} s.")
    print(f"Observed RX payload {speed:.3f} MB/s. This short test cannot establish peak speed or continuity.")
    print(f"I range [{low[0]}, {high[0]}], Q range [{low[1]}, {high[1]}].")
    if any(a == b for a, b in zip(low, high)):
        print("WARNING: At least one component was constant. Check the input before using these samples.")
    if min(low) < -2048 or max(high) > 2047:
        print("WARNING: Values outside the signed 12-bit range. Check alignment before using the file.")
    meta.update(request_utc=started, bytes=len(data), complex_samples=len(data)//4,
                receive_seconds=elapsed, payload_MB_s=speed, min_iq=low, max_iq=high)
    directory = Path(tempfile.mkdtemp(prefix="pluto-rx-", dir=str(STORAGE)))
    print("Capture directory", directory)
    (directory / "rx.ci16").write_bytes(data)
    (directory / "rx.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")


def run(capture):
    if not ADDRESS[0]:
        raise ValueError("Set PFB_RADIO to the assigned Pluto hostname or IP.")
    if capture and STORAGE is None:
        raise ValueError("Set PFB_WORK to a writable lab data directory.")
    print(f"Checking IIOD at {ADDRESS[0]}:{ADDRESS[1]} ...", flush=True)
    with socket.create_connection(ADDRESS, timeout=5) as sock, sock.makefile("rb") as reader:
        client = IIOD(sock, reader)
        meta = inspect(client)
        if not capture:
            print("Metadata only. No sample buffer opened.")
            return
        if not STORAGE.is_dir() or not os.access(STORAGE, os.W_OK | os.X_OK):
            raise OSError(f"Cannot write to {STORAGE}. Check PFB_WORK and permissions.")
        print("Opening the first RX pair for one short capture ...", flush=True)
        data, started, elapsed = client.receive(meta["device"])
    save(data, meta, started, elapsed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", action="store_true", help="receive 8 MiB on an available SDR")
    try:
        run(parser.parse_args().capture)
    except (OSError, ValueError, ET.ParseError) as exc:
        sys.exit(f"Check failed: {exc}")
    except KeyboardInterrupt:
        sys.exit("Stopped.")
