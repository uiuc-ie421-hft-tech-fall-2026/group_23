"""Exercise the packaged RTL under backpressure, with no FPGA or XRT dependency."""
from pathlib import Path
import struct
import subprocess

job = Path("tones.job").read_bytes()
golden = Path("golden.records").read_bytes()
words = list(struct.iter_unpack("<I", job))
with open("input.hex", "w") as f:
    for i, (word,) in enumerate(words):
        f.write(f"{int(i + 1 == len(words))}{word:08x}\n")
subprocess.run(["iverilog", "-g2012", "-s", "tb_pfb_stream", "-o", "sim.vvp",
                "pfb_device.sv", "pfb_stream.v", "tb_pfb_stream.sv"], check=True)
subprocess.run(["vvp", "sim.vvp", "+INPUT=input.hex", "+OUTPUT=output.hex", f"+N={len(words)}"],
               check=True, timeout=90)
actual = Path("output.hex").read_text().splitlines()
if len(actual) != 128 or len(golden) != 128 * 16:
    raise SystemExit(f"Expected 128 records, found {len(actual)}")
for i, line in enumerate(actual):
    expected = int.from_bytes(golden[i*16:(i+1)*16], "little") | (int(i == 127) << 128)
    if int(line, 16) != expected:
        raise SystemExit(f"Mismatch at record {i} including TLAST, got {line}, expected {expected:033x}")
print("PASS  packaged RTL matched all 128 two-tone records and TLAST")
