#!/bin/sh
# Paste this entire file on hft02 from the directory containing iperf3-armv7.
(
set -eu
python3 - <<'PY'
import csv, hashlib, json, os, secrets, shutil, signal, subprocess, sys, tempfile, time
from pathlib import Path

plan = [(128, False), (256, False), (16, True), (128, True)]
digest = "076332ed6bfeb25b48aeadbec11a64f28347b9b75d62be867837651b845319e1"
if os.uname().nodename.split('.')[0] != "hft02" or not os.isatty(2):
    sys.exit("Run interactively on hft02.")
if not all(shutil.which(tool) for tool in ("ssh", "iperf3")):
    sys.exit("Need ssh and iperf3 on hft02.")
path = Path("iperf3-armv7")
if not path.is_file() or path.stat().st_size != 182796:
    sys.exit("Run in the directory containing the original iperf3-armv7.")
binary = path.read_bytes()
if hashlib.sha256(binary).hexdigest() != digest:
    sys.exit("Unexpected executable. Stopping.")
print("Pluto+ -> hft02, CPU 1, four uncapped 3 s TCP trials. This can saturate Ethernet.")
print("Normal 128/256 KiB, then zero-copy 16/128 KiB. Ctrl-C stops the sweep.")
print("Only in a coordinated exclusive test window. Type GO to proceed.", flush=True)
with open('/dev/tty') as tty:
    if tty.readline().strip() != "GO":
        sys.exit("Cancelled.")

command = r"""
set -eu
[ "$(hostname)" = pluto ] && [ "$(uname -m)" = armv7l ] || exit 1
grep -q ' /tmp tmpfs ' /proc/mounts || exit 1
umask 077
d=$(mktemp -d /tmp/oviyan-iperf.XXXXXX)
trap 'rm -f "$d/iperf3"; rmdir "$d"' EXIT
trap 'exit 1' HUP TERM INT
head -c 182796 > "$d/iperf3"
echo "HASH  $d/iperf3" | sha256sum -c - >&2
chmod 700 "$d/iperf3"
export TMPDIR="$d"
check_buffers() {
    found=no
    for dev in /sys/bus/iio/devices/iio:device*; do
        for f in "$dev"/buffer/enable "$dev"/buffer[0-9]*/enable; do
            [ -e "$f" ] || continue
            [ "$(cat "$f")" = 0 ] || { echo "Buffer busy or unreadable: $f" >&2; exit 1; }
            if [ "$(cat "$dev/name")" = cf-ad9361-lpc ]; then found=yes; fi
        done
    done
    [ "$found" = yes ] || { echo "Cannot check RX buffer." >&2; exit 1; }
}
counter() {
    n=$(cat "/sys/class/net/eth0/statistics/${1}_bytes") || exit 1
    case "$n" in ''|*[!0-9]*) exit 1;; esac
    echo "$n"
}
trial() {
    port=$1
    shift
    check_buffers
    tx=$(counter tx)
    rx=$(counter rx)
    sleep 2
    t=$(counter tx)
    r=$(counter rx)
    for delta in "$((t-tx))" "$((r-rx))"; do
        [ "$delta" -ge 0 ] && [ "$delta" -lt 100000 ] || {
            echo "Traffic detected or counter reset. Stopping." >&2
            exit 1
        }
    done
    check_buffers
    echo "READY $port"
    read -r token
    [ "$token" = "SEND $port" ] || exit 1
    check_buffers
    grep '^cpu' /proc/stat
    "$d/iperf3" -c 10.30.200.52 -B 10.30.200.47 -p "$port" -t 3 -b 0 -A 1 --connect-timeout 2500 -J "$@" </dev/null
    echo
    grep '^cpu' /proc/stat
    echo "DONE $port"
}
""".replace("HASH", digest)
ports = secrets.SystemRandom().sample(range(52000, 60000), len(plan))
for i, ((size, zero), port) in enumerate(zip(plan, ports)):
    if i:
        command += 'read -r token\n[ "$token" = NEXT ] || exit 1\nsleep 2\n'
    command += f"trial {port} -l {size}K" + (" -Z" if zero else "") + "\n"

def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

def timeout(*_):
    raise TimeoutError("Timed out waiting for the board.")

def measure(board, port, stem):
    signal.alarm(12)
    if board.stdout.readline().strip() != f"READY {port}".encode():
        sys.exit("Board preflight failed. Stopping.")
    with (out / (stem + "-host.json")).open("wb") as host, (out / (stem + "-board.log")).open("wb") as raw:
        server = subprocess.Popen(["iperf3", "-s", "-1", "-B", "10.30.200.52", "-p", str(port), "-J"], stdout=host)
        try:
            time.sleep(.5)
            if server.poll() is not None:
                sys.exit("Receiver failed to start.")
            board.stdin.write(f"SEND {port}\n".encode())
            board.stdin.flush()
            payload, samples = [], {}
            signal.alarm(12)
            while True:
                line = board.stdout.readline()
                if not line:
                    sys.exit(f"Board stopped. See {raw.name}")
                if line.strip() == f"DONE {port}".encode():
                    break
                raw.write(line)
                if line.startswith(b"cpu"):
                    cpu, *values = line.decode().split()
                    samples.setdefault(cpu, []).append(list(map(int, values[:8])))
                else:
                    payload.append(line)
            if server.wait(timeout=4):
                sys.exit(f"Receiver failed. See {host.name}")
        finally:
            signal.alarm(0)
            stop(server)
    # Some ARM builds emit non-UTF8 bytes in the congestion algorithm name.
    client = json.loads(b"".join(payload).decode(errors="replace"))
    receiver = json.loads(Path(host.name).read_text(errors="replace"))
    if "error" in client or "error" in receiver:
        sys.exit(client.get("error") or receiver.get("error"))
    if receiver["start"]["connected"][0]["remote_host"] != "10.30.200.47":
        sys.exit("Unexpected sender. Stopping.")
    sent = client["end"]["sum_sent"]
    got = receiver["end"]["sum_received"]
    if min(sent["seconds"], got["seconds"]) < 2.9 or got["bytes"] <= 0:
        sys.exit("Incomplete measurement.")
    row = dict(tx_mbps=round(sent["bits_per_second"]/1e6, 2),
               rx_mbps=round(got["bits_per_second"]/1e6, 2), retransmits=sent["retransmits"])
    for cpu in ("cpu", "cpu0", "cpu1"):
        a, b = samples[cpu]
        diff = [y-x for x, y in zip(a, b)]
        total = sum(diff)
        busy = sum(diff[:3]) + sum(diff[5:7])
        for label, ticks in (("busy", busy), ("softirq", diff[6]), ("idle", diff[3])):
            row[f"{cpu}_{label}_pct"] = round(100*ticks/total, 1) if total > 0 and min(diff) >= 0 else "NA"
    return row

def run():
    board = subprocess.Popen(["ssh", "-T", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=8",
                              "root@10.30.200.47", command], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        signal.alarm(90)
        board.stdin.write(binary)
        board.stdin.flush()
        with (out / "results.csv").open("w", newline="") as f:
            for i, ((size, zero), port) in enumerate(zip(plan, ports), 1):
                mode = "zero-copy" if zero else "normal"
                print(f"[{i}/{len(plan)}] {size} KiB {mode}  Checking board...", flush=True)
                if i > 1:
                    board.stdin.write(b"NEXT\n")
                    board.stdin.flush()
                stats = measure(board, port, f"{i}-{size}K-{mode}")
                row = dict(run=i, block_kib=size, mode=mode, **stats)
                if i == 1:
                    writer = csv.DictWriter(f, fieldnames=list(row))
                    writer.writeheader()
                writer.writerow(row)
                f.flush()
                print("  TX {tx_mbps}  RX {rx_mbps} Mb/s  Retr {retransmits}  CPU0 {cpu0_busy_pct}%  CPU1 {cpu1_busy_pct}%".format(**row), flush=True)
        if board.wait(timeout=5):
            sys.exit("Check SSH and board cleanup.")
    finally:
        signal.alarm(0)
        try:
            board.stdin.close()
        except BrokenPipeError:
            pass
        try:
            board.wait(timeout=5)
        except subprocess.TimeoutExpired:
            stop(board)
        board.stdout.close()

out = Path(tempfile.mkdtemp(prefix="pluto-tcp-", dir=".")).resolve()
print("Saving results in", out, flush=True)
signal.signal(signal.SIGALRM, timeout)
signal.signal(signal.SIGTERM, timeout)
signal.signal(signal.SIGHUP, timeout)
try:
    run()
except KeyboardInterrupt:
    sys.exit("Cancelled. No more trials.")
except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, IndexError) as exc:
    sys.exit(f"Stopped. {exc}")
print("Complete.", out / "results.csv")
PY
)
