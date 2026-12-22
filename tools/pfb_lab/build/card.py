"""Compile the host and compare one PFB job on the assigned U55C with Python results."""
import argparse
import hashlib
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import zipfile

GROUP = Path(os.environ["PFB_WORK"]) if os.environ.get("PFB_WORK") else None
RECORD = struct.Struct("<hhIQ")


def compare(actual, golden):
    if len(actual) != len(golden):
        sys.exit(f"Wrong length, got {len(actual)} bytes and expected {len(golden)}")
    for i, (a, b) in enumerate(zip(RECORD.iter_unpack(actual), RECORD.iter_unpack(golden))):
        if a != b:
            sys.exit(f"Mismatch at record {i} (I, Q, bin, frame), got {a} and expected {b}")
    print(f"PASS  4096 complex samples, {len(golden)//RECORD.size} exact output records")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["host", "run"], help="host only compiles. run also programs the device")
    p.add_argument("--device", type=int, help="XRT device index assigned by the lab")
    args = p.parse_args()
    if args.action == "run" and (args.device is None or args.device < 0):
        p.error("Supply --device with the assigned nonnegative XRT device index.")
    if GROUP is None or not GROUP.is_dir():
        sys.exit("Set PFB_WORK to an existing writable data directory.")
    sdk = Path(os.environ.get("XILINX_XRT", "/opt/xilinx/xrt"))
    if not (sdk / "include/xrt/xrt_hw_context.h").exists():
        sys.exit("Check the XRT development headers and source /opt/xilinx/xrt/setup.sh")
    os.umask(0o077)
    work = Path(tempfile.mkdtemp(prefix=f"pfb-{os.getuid()}-", dir=GROUP))
    print(f"Results  {work}", flush=True)
    env = os.environ.copy()
    env["TMPDIR"] = str(work)
    with zipfile.ZipFile(sys.argv[0]) as z:
        (work / "host.cpp").write_bytes(z.read("host.cpp"))
        subprocess.run(["g++", "-std=c++17", "-O2", "-Wall", "-Wextra",
                        "-isystem", str(sdk / "include"), "host.cpp", "-L" + str(sdk / "lib"),
                        "-lxrt_coreutil", "-pthread", "-o", "pfb_xrt"], cwd=work, env=env, check=True)
        print("Host compiled.", flush=True)
        if args.action == "host":
            return
        if env.get("XCL_EMULATION_MODE"):
            sys.exit("Unset XCL_EMULATION_MODE for a real card run")
        digest = hashlib.sha256()
        with z.open("pfb.xclbin") as data, (work / "pfb.xclbin").open("xb") as output:
            for block in iter(lambda: data.read(1024 * 1024), b""):
                digest.update(block)
                output.write(block)
        if digest.hexdigest() != z.read("image.sha256").decode().strip():
            sys.exit("Image checksum mismatch")
        (work / "tones.job").write_bytes(z.read("tones.job"))
        golden = z.read("golden.records")
        if len(golden) != 128 * RECORD.size:
            sys.exit("Unexpected reference data")
    subprocess.run(["./pfb_xrt", str(args.device), "pfb.xclbin", "tones.job", "output.records"],
                   check=True, cwd=work, env=env)
    compare((work / "output.records").read_bytes(), golden)


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.CalledProcessError, zipfile.BadZipFile) as e:
        sys.exit(str(e))
