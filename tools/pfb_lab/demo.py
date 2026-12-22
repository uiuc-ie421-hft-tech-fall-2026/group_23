"""Reproduce the two-tone result and analyze the measured Pluto power table."""
import csv
from pathlib import Path
import runpy
import sys
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "host"))
from pluto_channelizer.pfb_fixed import channelize_fixed


def main():
    checker = runpy.run_path(str(ROOT / "fpga/u55c/check.py"))
    iq = checker["tones"]()
    out = channelize_fixed(iq)
    print(f"Two-tone test   {len(iq):,} inputs, {out.shape[1]} frames")
    for k, expected in [(5, 900), (123, 450)]:
        settled = out[k, 32:, :]
        np.testing.assert_array_equal(settled, np.tile([expected, 0], (len(settled), 1)))
        print(f"Bin {k:3}   I = {expected}, Q = 0   PASS")
    with (ROOT / "docs/pfb_results/power.csv").open(newline="") as f:
        power = {int(r["bin"]):float(r["mean_i2_plus_q2_counts_squared"]) for r in csv.DictReader(f)}
    if set(power) != set(range(128)) or min(power.values()) <= 0:
        raise ValueError("Expected 128 positive measured powers")
    diff = {k:10*np.log10(power[k]/power[128-k]) for k in range(1,64)}
    top, runner = sorted(diff, key=lambda k: abs(diff[k]), reverse=True)[:2]
    print(f"Pluto spectrum   {len(diff)} mirrored pairs")
    print(f"Bins {top} and {128-top}   {diff[top]:+.2f} dB at +/-{top*15.625:g} kHz")
    print(f"Largest remaining absolute difference   {abs(diff[runner]):.3f} dB")


if __name__ == "__main__":
    main()
