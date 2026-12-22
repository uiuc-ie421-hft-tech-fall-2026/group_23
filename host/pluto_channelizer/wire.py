"""I3 wire format: one UDP datagram = 24-byte header + samples of one stream.

See docs/interfaces.md (I3). Samples are handled as int16 arrays shaped
(n, 2) holding I then Q, the same layout as the fixed-point PFB model.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum

import numpy as np

VERSION = 2   # same 24-byte layout as the v1 draft; 2 is what the team tools send (docs/interfaces.md)
WIDEBAND = 0xFFFF  # channel_id of an unchannelized stream
HEADER = struct.Struct("<BBBBHHIIQ")
HEADER_SIZE = HEADER.size  # 24
FLAG_UPSTREAM_LOSS = 0x01
DEFAULT_PORT = 50000
UDP_IPV4_OVERHEAD = 20 + 8


class SampleFormat(IntEnum):
    CI16 = 0
    CI8 = 1
    CI12 = 2

    @property
    def bytes_per_sample(self) -> int:
        return {SampleFormat.CI16: 4, SampleFormat.CI8: 2, SampleFormat.CI12: 3}[self]

    @property
    def bits(self) -> int:
        return {SampleFormat.CI16: 16, SampleFormat.CI8: 8, SampleFormat.CI12: 12}[self]


class PacketError(ValueError):
    """A datagram that doesn't follow I3. `reason` is a short counter name."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


@dataclass(frozen=True)
class Header:
    rx_id: int
    channel_id: int
    run_id: int
    seq: int
    first_sample_index: int
    num_samples: int
    sample_format: SampleFormat = SampleFormat.CI16
    flags: int = 0
    version: int = VERSION

    def pack(self) -> bytes:
        return HEADER.pack(self.version, self.sample_format, self.rx_id, self.flags,
                           self.channel_id, self.num_samples, self.run_id, self.seq,
                           self.first_sample_index)

    @property
    def stream(self) -> tuple[int, int, int]:
        return (self.run_id, self.rx_id, self.channel_id)


def max_samples(fmt: SampleFormat, mtu: int = 1500) -> int:
    """Largest num_samples that fits one datagram on a path with this MTU."""
    n = (mtu - UDP_IPV4_OVERHEAD - HEADER_SIZE) // fmt.bytes_per_sample
    return n - n % 4 if fmt is SampleFormat.CI12 else n


def _as_iq(samples) -> np.ndarray:
    a = np.asarray(samples)
    if np.iscomplexobj(a):
        a = np.stack([a.real, a.imag], axis=-1)
    if a.ndim != 2 or a.shape[1] != 2:
        raise ValueError("samples must be complex (n,) or I/Q (n, 2)")
    return a


def pack_ci12(iq: np.ndarray) -> bytes:
    """(n, 2) ints in [-2048, 2047] -> 3 bytes per sample (I in bits 0-11, Q in 12-23)."""
    iq = np.asarray(iq, dtype=np.int32)
    if iq.size and (iq.min() < -2048 or iq.max() > 2047):
        raise ValueError("ci12 samples must be in [-2048, 2047]")
    word = (iq[:, 0] & 0xFFF) | ((iq[:, 1] & 0xFFF) << 12)
    out = np.empty((len(iq), 3), np.uint8)
    out[:, 0] = word & 0xFF
    out[:, 1] = (word >> 8) & 0xFF
    out[:, 2] = (word >> 16) & 0xFF
    return out.tobytes()


def unpack_ci12(buf: bytes) -> np.ndarray:
    b = np.frombuffer(buf, np.uint8).reshape(-1, 3).astype(np.int32)
    word = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
    iq = np.stack([word & 0xFFF, (word >> 12) & 0xFFF], axis=-1)
    iq -= (iq & 0x800) << 1  # sign-extend 12 -> 32 bits
    return iq.astype(np.int16)


def encode_samples(samples, fmt: SampleFormat) -> bytes:
    """Encode integer-valued samples. Values must already fit the format."""
    iq = np.rint(_as_iq(samples)).astype(np.int32)
    if fmt is SampleFormat.CI12:
        return pack_ci12(iq)
    dtype, lim = (np.dtype("<i2"), 32767) if fmt is SampleFormat.CI16 else (np.dtype("i1"), 127)
    if iq.size and (iq.min() < -lim - 1 or iq.max() > lim):
        raise ValueError(f"samples out of range for {fmt.name}")
    return iq.astype(dtype).tobytes()


def decode_samples(buf: bytes, fmt: SampleFormat) -> np.ndarray:
    """Payload bytes -> int16 (n, 2)."""
    if fmt is SampleFormat.CI12:
        return unpack_ci12(buf)
    dtype = np.dtype("<i2") if fmt is SampleFormat.CI16 else np.dtype("i1")
    return np.frombuffer(buf, dtype).reshape(-1, 2).astype(np.int16)


def encode_packet(header: Header, samples) -> bytes:
    iq = _as_iq(samples)
    if len(iq) != header.num_samples:
        raise ValueError("num_samples doesn't match the samples given")
    if header.sample_format is SampleFormat.CI12 and len(iq) % 4:
        raise ValueError("ci12 packets carry a multiple of 4 samples")
    return header.pack() + encode_samples(iq, header.sample_format)


def decode_packet(datagram: bytes) -> tuple[Header, np.ndarray]:
    """Parse one datagram. Raises PacketError (with .reason) if it isn't valid I3."""
    if len(datagram) < HEADER_SIZE:
        raise PacketError("short", f"{len(datagram)} bytes")
    version, fmt, rx, flags, ch, n, run, seq, idx = HEADER.unpack_from(datagram)
    if version != VERSION:
        raise PacketError("bad_version", str(version))
    if flags & ~FLAG_UPSTREAM_LOSS:
        raise PacketError("bad_flags", hex(flags))
    if n == 0:
        raise PacketError("bad_length", "num_samples must be positive")
    try:
        fmt = SampleFormat(fmt)
    except ValueError:
        raise PacketError("bad_format", str(fmt)) from None
    payload = memoryview(datagram)[HEADER_SIZE:]
    if len(payload) != n * fmt.bytes_per_sample:
        raise PacketError("bad_length", f"{len(payload)} bytes for {n} {fmt.name} samples")
    if fmt is SampleFormat.CI12 and n % 4:
        raise PacketError("bad_length", "ci12 count not a multiple of 4")
    h = Header(rx, ch, run, seq, idx, n, fmt, flags, version)
    return h, decode_samples(bytes(payload), fmt)
