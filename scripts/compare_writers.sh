#!/bin/sh
# Run from the repo root on hft02 with the existing .venv. Localhost only.
set -eu
export PATH="$PWD/.venv/bin:$PATH"
test -x .venv/bin/pluto-bench || { echo "Run from the repo root after installing Section A tools."; exit 1; }
tx=${TX_CPU:-1}
rx=${RX_CPU:-2}
writer=${WRITER_CPU:-3}
mkdir -p captures
python - "$tx" "$rx" "$writer" <<'PY'
import os, shutil, sys
cpus = set(map(int, sys.argv[1:]))
if len(cpus) != 3 or not cpus <= os.sched_getaffinity(0):
    sys.exit("Select three distinct allowed CPUs via TX_CPU, RX_CPU and WRITER_CPU.")
if shutil.disk_usage("captures").free < 2_000_000_000:
    sys.exit("Allow 2 GB free for the temporary 1.5 GB trial and reports.")
PY
nice -n 10 cmake -S host/cpp -B build -DPython_EXECUTABLE="$PWD/.venv/bin/python" -DCMAKE_BUILD_TYPE=Release
nice -n 10 cmake --build build --parallel 1
nice -n 10 python -m pytest -q
out="captures/writers-$(date +%Y%m%d-%H%M%S)-$$"
nice -n 10 pluto-bench "$out" --record --writer both --ring-mib 16 --writer-cpu "$writer" \
  --msps 12.5 --encodings ci12_packed_le --receivers 2 --blocks 480 --strategies poll \
  --warmup-ms 50 --tx-cpu "$tx" --rx-cpu "$rx" --seconds 15 --repeat 2 --fresh-process \
  --trace-stride 1
python - "$out/results.csv" <<'PY'
import csv, sys
with open(sys.argv[1]) as f:
    rows = list(csv.DictReader(f))
assert [row["writer"] for row in rows] == ["sync", "async", "async", "sync"]
print("Run Writer TX_Mbps RX_Mbps LostPkt SockDrop LostIQ  Invalid RXgap_ms Write_ms Stalls Peak_KiB VerifiedIQ")
for r in rows:
    assert int(r["lost_samples"]) + int(r["verified_iq"]) == 375_000_000
    print(f"{r['run_id']:>3} {r['writer']:6} {float(r['sent_mbps']):7.2f} {float(r['received_mbps']):7.2f} "
          f"{r['lost_packets']:>7} {r['socket_drops'] or '-':>8} {r['lost_samples']:>7} {r['invalid']:>7} "
          f"{float(r['max_rx_pause_ms']):8.3f} {float(r['max_write_ms']):8.3f} {r['write_stalls']:>6} "
          f"{int(r['ring_peak_bytes']) / 1024:8.1f} {r['verified_iq']:>10}")
print(sys.argv[1])
PY
