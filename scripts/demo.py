"""Replay two synthetic FM stations, lose one packet, and verify all four outputs."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import numpy as np

from pluto_channelizer.sigmf_io import read_iq, stem

ROOT = Path(__file__).resolve().parents[1]
BIN = Path(sys.executable).parent


def demo(root):
    src, dst = root / "in", root / "out"
    config = src / "run.json"
    subprocess.run([BIN / "pluto-generate", src, "--config", ROOT / "docs/examples/fm/run.json",
                    "--samples", "1024", "--fm", "0", "--delay", "7", "--noise", "1"], check=True)
    print("Generated two FM stations per receiver. Dropping packet 1 on RX 1, bin 5.")
    with subprocess.Popen([BIN / "pluto-receive", config, "--port", "0", "--output", dst,
                           "--expected-samples", "1024", "--idle-ms", "250"],
                          text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as listener:
        try:
            message = listener.stderr.readline()
            if not message.startswith("Listening on UDP port "):
                raise RuntimeError(message + listener.stderr.read())
            port = message.split()[-1]
            subprocess.run([BIN / "pluto-send", config, "--port", port, "--drop", "1", "5", "1",
                            "--mbps", "5"], stdout=subprocess.DEVNULL, check=True)
            stdout, stderr = listener.communicate(timeout=5)
            if listener.returncode:
                raise RuntimeError(stderr)
        finally:
            if listener.poll() is None:
                listener.terminate()
    report = json.loads(stdout)
    if report != json.loads((dst / "stats.json").read_text()):
        raise RuntimeError("receiver statistics disagree with saved report")
    print("Stream        Saved IQ   Missing IQ   Missing packets")
    for rx in (0, 1):
        for k in (5, 123):
            expected, _ = read_iq(stem(src, rx, k))
            actual, meta = read_iq(stem(dst, rx, k))
            name = stem(dst, rx, k).name
            stats = report["streams"][name]
            lost = int((rx, k) == (1, 5))
            if lost:
                expected = np.concatenate([expected[:256], expected[512:]])
                if meta["captures"][1]["core:global_index"] != 512:
                    raise RuntimeError("gap missing from SigMF")
            print(f"{name:12}  {len(actual):8}   {stats['missing_samples']:10}   {stats['missing_packets']:15}")
            if (not np.array_equal(actual, expected) or stats["missing_packets"] != lost
                    or stats["missing_samples"] != 256 * lost):
                raise RuntimeError(f"unexpected samples or loss in {name}")
    print(f"Verified every retained IQ pair. Open {dst / 'stats.json'} for the counters.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", type=Path, help="new directory (default captures/demo-...)")
    root = parser.parse_args().output
    if root is None:
        parent = ROOT / "captures"
        parent.mkdir(exist_ok=True)
        root = Path(tempfile.mkdtemp(dir=parent, prefix="demo-"))
    else:
        root.mkdir(parents=True)
    demo(root)
