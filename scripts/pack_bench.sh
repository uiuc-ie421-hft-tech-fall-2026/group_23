#!/bin/sh
# Paste the packaged build on hft02.
(
set -eu
python3 - <<'PY'
import base64, csv, hashlib, lzma, os, statistics, subprocess, sys, tempfile
from pathlib import Path

digest = "72d2ca9e17a90abbd83f86f2649eb39ae22e92ea0bda8f62a3e17b34eab9dd42"
binary = Path("pack-armv7").read_bytes()
if hashlib.sha256(binary).hexdigest() != digest:
    sys.exit("Unexpected executable.")
if os.uname().nodename.split('.')[0] != "hft02" or not os.isatty(2):
    sys.exit("Run interactively on hft02.")
print("Synthetic IQ only. Temporarily loads CPU1 on the Pluto for ~6 s.")
print("During exclusive access only, type PACK to continue.",flush=True)
with open("/dev/tty") as tty:
    if tty.readline().strip() != "PACK":
        sys.exit("Cancelled.")

cmd = r"""
set -eu
fail() { echo "STOP $*" >&2; exit 1; }
[ "$(hostname)" = pluto ] && [ "$(uname -m)" = armv7l ] || fail identity
set -- ${SSH_CONNECTION:-}
[ "$#" = 4 ] && [ "$1" = 10.30.200.52 ] && [ "$3" = 10.30.200.47 ] || fail path
grep -qw neon /proc/cpuinfo && grep -q ' /tmp tmpfs ' /proc/mounts || fail platform
awk '/^MemAvailable:/ {good=$2>65536} END {exit !good}' /proc/meminfo || fail memory
idle() {
    rx=no tx=no
    for dev in /sys/bus/iio/devices/iio:device*; do
        for f in "$dev"/buffer/enable "$dev"/buffer[0-9]*/enable; do
            [ -e "$f" ] || continue
            [ "$(cat "$f")" = 0 ] || fail "buffer busy: $f"
            case "$(cat "$dev/name")" in
                cf-ad9361-lpc) rx=yes;;
                cf-ad9361-dds-core-lpc) tx=yes;;
            esac
        done
    done
    [ "$rx:$tx" = yes:yes ] || fail buffers
    [ -r /proc/net/tcp ] || fail TCP
    for f in /proc/net/tcp /proc/net/tcp6; do
        [ -e "$f" ] || continue
        awk '$2 ~ /:76DF$/ && $4 != "0A" && $4 != "06" {exit 1}' "$f" || fail "IIOD client"
    done
}
idle
umask 077
d=$(mktemp -d /tmp/oviyan-pack.XXXXXX)
trap 'rm -f "$d/pack"; rmdir "$d"' EXIT
trap 'exit 1' HUP INT TERM
head -c SIZE > "$d/pack"
echo "HASH  $d/pack" | sha256sum -c - >&2
chmod 700 "$d/pack"
net=/sys/class/net/eth0/statistics
a=$(cat "$net/tx_bytes")
b=$(cat "$net/rx_bytes")
sleep 2
for n in "$(( $(cat "$net/tx_bytes") - a ))" "$(( $(cat "$net/rx_bytes") - b ))"; do
    [ "$n" -ge 0 ] && [ "$n" -lt 100000 ] || fail traffic
done
idle
"$d/pack" </dev/null
idle
""".replace("SIZE",str(len(binary))).replace("HASH",digest)
try:
    result = subprocess.run(["ssh","-T","-o","StrictHostKeyChecking=yes","-o","ConnectTimeout=8",
                             "root@10.30.200.47",cmd], input=binary, stdout=subprocess.PIPE,
                            timeout=65, check=True)
except (subprocess.CalledProcessError,subprocess.TimeoutExpired) as e:
    sys.exit(f"Benchmark incomplete ({type(e).__name__}). Check errors above.")
methods = ("copy16","simple","scalar","neon")
rows = {}
for line in result.stdout.decode().splitlines():
    r,name,n,wall,cpu = line.split(",")
    n,wall,cpu = map(int,(n,wall,cpu))
    key = int(r),name
    if key in rows or min(n,wall,cpu)<=0 or n%524288 or wall<300000000:
        sys.exit("Invalid measurement.")
    rows[key] = (n,wall,cpu,n*1000/wall,cpu/n)
if set(rows) != {(r,m) for r in range(1,5) for m in methods}:
    sys.exit("Incomplete trial set.")
folder = Path(tempfile.mkdtemp(prefix="pluto-pack-",dir="."))
with (folder/"results.csv").open("x") as f:
    w = csv.writer(f)
    w.writerow(["round","method","pairs","wall_ns","cpu_ns","aggregate_msps","cpu_ns_per_pair"])
    for (r,m),values in rows.items():
        w.writerow([r,m,*values])
print("16 verified trials. Medians. CPU estimates are % of one core for both RX combined.")
print("Method   MSPS_total CPU_ns/IQ CPU@10/RX CPU@12.5/RX")
for m in methods:
    speed,cost = [statistics.median(rows[r,m][i] for r in range(1,5)) for i in (3,4)]
    print(f"{m:8} {speed:10.2f} {cost:9.2f} {2*cost:8.1f}% {2.5*cost:10.1f}%")
print(folder/"results.csv")
PY
)
