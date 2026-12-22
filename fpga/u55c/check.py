"""Compare a simulated AXI stream or an XRT transfer with the fixed-point model."""

import argparse
from pathlib import Path
import struct
import subprocess
import tempfile

import numpy as np

from pluto_channelizer.pfb_fixed import BINS, HOP, channelize_fixed

FPGA = Path(__file__).resolve().parents[1]
RECORD = struct.Struct("<hhIQ")
ORDER = [int(f"{k:07b}"[::-1], 2) for k in range(BINS)]


def tones():
    phase = 2 * np.pi * 5 * np.arange(4096) / BINS
    x = 900 * np.exp(1j * phase) + 450 * np.exp(-1j * phase)
    return np.rint(np.column_stack((x.real, x.imag))).astype(np.int16)


def make_job(iq, bins):
    if not len(iq) or len(iq) % HOP:
        raise ValueError("Expected one or more complete 64-sample hops")
    if not bins or len(set(bins)) != len(bins) or any(k not in range(BINS) for k in bins):
        raise ValueError("Choose distinct bins from 0 to 127")
    mask = sum(1 << k for k in bins)
    job = mask.to_bytes(16, "little") + iq.astype("<i2").tobytes()
    golden = channelize_fixed(iq)
    selected = [k for k in ORDER if k in bins]
    records = [RECORD.pack(*golden[k, frame], k, frame)
               for frame in range(len(iq) // HOP) for k in selected]
    return job, records


def simulate(tmp):
    rng = np.random.default_rng(55)
    jobs = [
        make_job(tones(), [5, 123]),
        make_job(np.zeros((HOP, 2), dtype=np.int16), [0]),
        make_job(rng.integers(-32768, 32768, (HOP * 40, 2), dtype=np.int16), range(BINS)),
        make_job(rng.integers(-32768, 32768, (HOP * 33, 2), dtype=np.int16), [1, 5, 64, 126]),
    ]
    src, dst, exe = tmp / "jobs.hex", tmp / "out.hex", tmp / "sim.vvp"
    expected = []
    words = 0
    with src.open("w", encoding="ascii") as f:
        for job, records in jobs:
            for i, (word,) in enumerate(struct.iter_unpack("<I", job)):
                f.write(f"{int((i + 1) * 4 == len(job))}{word:08x}\n")
                words += 1
            for i, record in enumerate(records):
                expected.append((int(i + 1 == len(records)) << 128) | int.from_bytes(record, "little"))
    subprocess.run([
        "iverilog", "-g2012", "-s", "tb_pfb_stream", "-o", exe,
        "pfb_fft_stage.sv", "pfb_channelizer.sv", "u55c/pfb_stream.v", "u55c/tb_pfb_stream.sv",
    ], cwd=FPGA, check=True)
    subprocess.run(["vvp", exe, f"+INPUT={src}", f"+OUTPUT={dst}", f"+N={words}"],
                   cwd=FPGA, check=True, timeout=90)
    actual = dst.read_text().splitlines()
    if len(actual) != len(expected):
        raise RuntimeError(f"Received {len(actual)} of {len(expected)} records")
    for i, (received, wanted) in enumerate(zip(actual, expected, strict=True)):
        if int(received, 16) != wanted:
            raise RuntimeError(f"Record {i} including TLAST was {received}, expected {wanted:033x}")
    print(f"PASS  {len(jobs)} consecutive RTL jobs, {len(expected)} exact records including TLAST")


def run_xrt(tmp, args):
    if args.iq:
        if args.iq.stat().st_size % (HOP * 4):
            raise ValueError("Input must contain complete hops of interleaved little-endian int16 I/Q")
        iq = np.fromfile(args.iq, dtype="<i2").reshape(-1, 2)
    else:
        iq = tones()
    job, records = make_job(iq, args.bins)
    src, dst = tmp / "input.job", tmp / "output.records"
    src.write_bytes(job)
    subprocess.run([args.host.resolve(), str(args.device), args.xclbin.resolve(), src, dst], check=True)
    actual = dst.read_bytes()
    if len(actual) != len(records) * RECORD.size:
        raise RuntimeError(f"Unexpected output length of {len(actual)} bytes")
    for i, wanted in enumerate(records):
        got = actual[i * RECORD.size:(i + 1) * RECORD.size]
        if got != wanted:
            raise RuntimeError(f"Record {i} was {RECORD.unpack(got)}, expected {RECORD.unpack(wanted)}")
    print(f"PASS  {len(iq)} samples, {len(records)} exact XRT output records")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    commands.add_parser("sim", help="exercise consecutive captures in Icarus Verilog")
    hw = commands.add_parser("xrt", help="load an xclbin on the specified XRT device")
    hw.add_argument("--host", required=True, type=Path)
    hw.add_argument("--xclbin", required=True, type=Path)
    hw.add_argument("--device", required=True, type=int)
    hw.add_argument("--iq", type=Path, help="short raw ci16_le clip, defaults to two synthetic tones")
    hw.add_argument("--bins", type=int, nargs="+", default=[5, 123])
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
        if args.mode == "sim":
            simulate(Path(directory))
        else:
            run_xrt(Path(directory), args)
