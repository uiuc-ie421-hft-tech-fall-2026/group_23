"""Measure narrow spectral features, and optionally search for civil GPS L1 C/A offline."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("folder", type=Path, help="directory containing rx.ci16 and rx.json from pluto_rx.py")
    args.add_argument("--gps", action="store_true", help="also screen GPS L1 C/A PRNs 1-32 using two 20 ms blocks")
    opts = args.parse_args()
    folder = opts.folder.resolve(strict=True)
    meta = json.loads((folder / "rx.json").read_text(encoding="utf-8"))
    path = folder / "rx.ci16"
    if not isinstance(meta, dict) or (
        meta.get("format") != "headerless interleaved little-endian int16 I,Q" or
        meta.get("scan_format") != "le:S12/16>>0" or
        meta.get("channels") != ["voltage0", "voltage1"]
    ):
        raise ValueError("Expected pluto_rx.py metadata for the first RX pair")
    if meta.get("sample_rate_hz") != 2000000:
        raise ValueError("This diagnostic is designed for the 2 MS/s capture.")
    n, lo = meta.get("complex_samples"), meta.get("rx_lo_hz")
    if type(lo) is not int or lo <= 0 or type(n) is not int or n < 65536 or n > 2**24 or n % 65536:
        raise ValueError("Use a valid LO and a whole number of 65,536-sample slices, up to 64 MiB.")
    if path.stat().st_size != 4*n or meta.get("bytes") != 4*n:
        raise ValueError("File length and metadata disagree.")
    if opts.gps and (n < 80000 or abs(1575420000-lo) >= 1000000):
        raise ValueError("GPS mode needs at least 40 ms with the GPS L1 center in the sampled band.")
    print(f"Reading {n:,} complex samples at 2 MS/s. LO {lo:,} Hz. Offline only.", flush=True)
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="probe-", dir=str(folder)) as tmp:
        env = dict(os.environ, TMPDIR=tmp)
        with zipfile.ZipFile(sys.argv[0]) as pkg:
            (Path(tmp)/"probe.cpp").write_bytes(pkg.read("probe.cpp"))
        subprocess.run(["g++", "-std=c++17", "-O3", "-fno-math-errno", "-ffp-contract=fast",
                        "probe.cpp", "-o", "probe"], cwd=tmp, check=True, env=env)
        subprocess.run(["./probe", str(path), str(n), str(lo), "gps" if opts.gps else "spectral"],
                       cwd=tmp, env=env, check=True)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, zipfile.BadZipFile, subprocess.CalledProcessError) as exc:
        sys.exit(f"Probe stopped. {exc}")
    except KeyboardInterrupt:
        sys.exit("Stopped.")
