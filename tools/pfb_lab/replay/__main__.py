"""Analyze a pluto_rx.py directory. The default mode only runs the CPU model."""
import argparse
import array
import csv
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile, BadZipFile

from pfb_reference import N, HOP, FIRST_FULL, RECORD, ORDER, frames, read_tables, check_tones
from spectrum import plot

IMAGE = "e954611e90436adf710538417b71ea56345c77454ef626ae9ebe028482d12458"


def load_capture(folder):
    meta = json.loads((folder / "rx.json").read_text(encoding="utf-8"))
    if not isinstance(meta, dict) or meta.get("format") != "headerless interleaved little-endian int16 I,Q" or (
        meta.get("channels") != ["voltage0", "voltage1"] or meta.get("scan_format") != "le:S12/16>>0"
    ):
        raise ValueError("Expected the first signed 12-in-16 I/Q pair from pluto_rx.py")
    for key in ("sample_rate_hz", "rx_lo_hz", "bytes", "complex_samples"):
        if type(meta.get(key)) is not int or meta[key] <= 0:
            raise ValueError(f"Invalid {key} in rx.json")
    size = (folder / "rx.ci16").stat().st_size
    if size != meta["bytes"] or size != 4 * meta["complex_samples"] or size % (4 * HOP):
        raise ValueError("Capture length or hop alignment differs from metadata")
    if size < 2048 * 4 or size > 64 * 1024 * 1024:
        raise ValueError("Use a short capture of 2,048 samples to 64 MiB")
    raw = (folder / "rx.ci16").read_bytes()
    if len(raw) != size:
        raise ValueError("Capture changed during read")
    samples = array.array("h", raw)
    if sys.byteorder != "little":
        samples.byteswap()
    if min(samples) < -2048 or max(samples) > 2047:
        raise ValueError("Samples exceed signed 12-bit range. Check the source format.")
    return raw, meta


def prepare(folder, raw, meta, tables):
    count = len(raw) // (HOP * 4)
    rate = meta["sample_rate_hz"]
    lo = meta["rx_lo_hz"]
    print(f"{len(raw)//4:,} input samples at {rate:,} S/s. LO {lo:,} Hz.")
    print(f"{N} bins spaced {rate/N:,.3f} Hz. Output {rate/HOP:,.3f} S/s per bin.")
    print(f"CPU model, {count:,} frames. Generating all output records ...", flush=True)
    with (folder / "capture.job").open("xb") as job:
        job.write(b"\xff" * 16)  # 128 bins selected
        job.write(raw)
    energy = [0] * N
    with (folder / "expected.records").open("xb") as output:
        for number, row in enumerate(frames(raw, tables)):
            for k, (i, q) in zip(ORDER, row):
                output.write(RECORD.pack(i, q, k, number))
                if number >= FIRST_FULL:
                    energy[k] += i*i + q*q
            if (number + 1) % 8192 == 0:
                print(f"  {number+1:,} / {count:,} frames", flush=True)
        if output.tell() != count * N * RECORD.size:
            raise ValueError("Incomplete CPU reference")
    power = [v / (count - FIRST_FULL) for v in energy]
    with (folder / "power.csv").open("x", newline="") as f:
        text = csv.writer(f)
        text.writerow(["bin", "offset_hz", "nominal_rf_hz", "mean_i2_plus_q2_counts_squared"])
        for b in range(-64, 64):
            offset = b * rate / N
            text.writerow([b % N, offset, lo + offset, power[b % N]])
    plot(folder / "spectrum.svg", power, rate, lo, count - FIRST_FULL)
    if max(power) > 0:
        print("Highest mean output powers (uncalibrated, DC included)")
        for k in sorted(range(N), key=power.__getitem__, reverse=True)[:5]:
            offset = (k if k < 64 else k - 128) * rate / N
            print(f"  bin {k:3d}   {offset/1e3:+11.4f} kHz   {power[k]:.5g} counts^2")
    else:
        print("All settled outputs rounded to zero.")
    print(f"CPU complete. {count*N:,} reference records, power.csv and spectrum.svg.", flush=True)
    return dict(input_sha256=hashlib.sha256(raw).hexdigest(), input_samples=len(raw)//4,
                input_rate_hz=rate, lo_hz=lo, channels=N, bins_hz=rate/N,
                per_channel_rate_hz=rate/HOP, frames=count, records=count*N,
                first_frame_for_power=FIRST_FULL, record_struct="<hhIQ", hardware_checked=False)


def check_image(card, digest_expected, save_to=None):
    with ZipFile(card) as archive:
        if archive.getinfo("pfb.xclbin").file_size > 512*1024*1024:
            raise ValueError("Unexpected image size")
        digest = hashlib.sha256()
        with archive.open("pfb.xclbin") as image:
            for chunk in iter(lambda: image.read(1024*1024), b""):
                digest.update(chunk)
                if save_to is not None:
                    save_to.write(chunk)
        if digest.hexdigest() != digest_expected or archive.read("image.sha256").decode().strip() != digest_expected:
            raise ValueError("Card image differs from the expected digest. No card accessed.")
    print(f"Image matches expected digest {digest_expected[:12]}.", flush=True)


def compare(actual, expected):
    size = expected.stat().st_size
    if actual.stat().st_size != size or not size or size % RECORD.size:
        raise ValueError("Wrong length for " + actual.name)
    n = 0
    with actual.open("rb") as a, expected.open("rb") as b:
        while n < size:
            lhs, rhs = a.read(1024*1024), b.read(1024*1024)
            if len(lhs) != len(rhs) or not lhs:
                raise ValueError("Output length changed during comparison")
            if lhs != rhs:
                for j in range(0, len(rhs), RECORD.size):
                    got, want = RECORD.unpack_from(lhs, j), RECORD.unpack_from(rhs, j)
                    if got != want:
                        raise ValueError(f"Mismatch at record {(n+j)//RECORD.size} (I, Q, bin, frame). "
                                         f"Received {got}, expected {want}")
            n += len(rhs)
    return size // RECORD.size


def run_card(bundle, card, device, work, digest_expected):
    if os.getenv("XCL_EMULATION_MODE"):
        raise ValueError("Unset XCL_EMULATION_MODE before using a real U55C")
    sdk = Path(os.getenv("XILINX_XRT", "/opt/xilinx/xrt"))
    if not (sdk / "include/xrt/xrt_hw_context.h").is_file():
        raise ValueError("Check XRT development headers and source /opt/xilinx/xrt/setup.sh")
    print(f"Hardware requested on device {device}. Checking the build and compiling the host.", flush=True)
    with (work / "pfb.xclbin").open("xb") as image:
        check_image(card, digest_expected, image)
    for name in ("host.cpp", "tones.job", "golden.records"):
        (work / name).write_bytes(bundle.read(name))
    env = dict(os.environ, TMPDIR=str(work))
    subprocess.run(["g++", "-std=c++17", "-O2", "-isystem", str(sdk / "include"), "host.cpp",
                    "-L" + str(sdk / "lib"), "-lxrt_coreutil", "-pthread", "-o", "pfb_xrt"],
                   cwd=work, env=env, check=True)
    for name, expected in [("tones", "golden.records"), ("capture", "expected.records")]:
        print(f"Running {name} on the U55C ...", flush=True)
        subprocess.run(["./pfb_xrt", str(device), "pfb.xclbin", name+".job", name+".records"],
                       cwd=work, env=env, check=True)
        total = compare(work / (name+".records"), work / expected)
        print(f"PASS  XRT {name}, {total:,} exact records", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path, help="directory containing rx.json and rx.ci16")
    parser.add_argument("--card", type=Path, help="verify PFB_Card.zip against the hft06 build digest")
    parser.add_argument("--device", type=int, help="also load and test the assigned U55C index, requires --card")
    parser.add_argument("--expected-sha256", default=IMAGE, help="trusted image checksum from the build log for a new build")
    args = parser.parse_args()
    expected = args.expected_sha256.lower()
    if len(expected) != 64 or any(ch not in "0123456789abcdef" for ch in expected):
        parser.error("Expected a 64-digit hexadecimal SHA-256 digest")
    if args.device is not None and (args.device < 0 or not args.card):
        parser.error("Hardware access requires --card and a nonnegative --device")
    os.umask(0o077)
    with ZipFile(sys.argv[0]) as bundle:
        tables = read_tables(bundle)
        check_tones(bundle, tables)
        print("CPU self-test passed. All 128 two-tone records match the Python reference.")
        if args.card and args.device is None:
            check_image(args.card, expected)
        folder = args.capture.resolve(strict=True)
        raw, meta = load_capture(folder)
        needed = len(raw)*9 + 1024*1024
        if args.device is not None:
            with ZipFile(args.card) as card:
                needed += card.getinfo("pfb.xclbin").file_size + 8*len(raw) + 32*1024*1024
        if shutil.disk_usage(folder).free < needed:
            raise ValueError("Insufficient free space in capture directory")
        work = Path(tempfile.mkdtemp(prefix="pfb-", dir=str(folder)))
        print("Output directory", work, flush=True)
        summary = prepare(work, raw, meta, tables)
        path = work / "summary.json"
        path.write_text(json.dumps(summary, indent=2)+"\n")
        if args.device is None:
            print("No FPGA or radio accessed.")
        else:
            run_card(bundle, args.card, args.device, work, expected)
            summary.update(hardware_checked=True, device=args.device, image_sha256=expected)
            path.write_text(json.dumps(summary, indent=2)+"\n")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, BadZipFile, subprocess.CalledProcessError) as e:
        sys.exit(f"Replay stopped. {e}")
    except KeyboardInterrupt:
        sys.exit("Stopped.")
