#!/bin/sh
# Paste on hft02. CHECK reads metadata only. Live modes need exclusive RX access.
(
set -eu
python3 - <<'PY'
import csv, hashlib, json, os, signal, statistics, subprocess, sys, time
from pathlib import Path
from tempfile import mkdtemp

# Use the existing libiio 0.x runtime on hft02. A child bounds native calls.
worker = r'''
import ctypes as c, json, os, select, sys, time
policy = sys.argv.pop() if sys.argv[-1] in ("auto", "cpu1") else None
guarded = policy is not None
if guarded:
    sys.stdout = sys.stderr  # fd 1 is reserved for the timing handshake.
lib = c.CDLL("libiio.so.0", use_errno=True)
P, S, B, I, L = c.c_void_p, c.c_char_p, c.c_bool, c.c_int, c.c_longlong
def bind(name, ret, *args):
    f = getattr(lib, "iio_" + name)
    f.argtypes, f.restype = args, ret
    return f

connect = bind("create_network_context", P, S)
close = bind("context_destroy", None, P)
timeout = bind("context_set_timeout", I, P, c.c_uint)
device = bind("context_find_device", P, P, S)
channel = bind("device_find_channel", P, P, S, B)
read = bind("channel_attr_read_longlong", I, P, S, c.POINTER(L))
enable = bind("channel_enable", None, P)
size = bind("device_get_sample_size", c.c_ssize_t, P)
create = bind("device_create_buffer", P, P, c.c_size_t, B)
destroy = bind("buffer_destroy", None, P)
refill = bind("buffer_refill", c.c_ssize_t, P)
ctx = connect(b"10.30.200.47")
if not ctx:
    sys.exit(f"Cannot reach iiod (errno {c.get_errno()}).")
try:
    if timeout(ctx, 2000) < 0:
        sys.exit("Cannot set client timeout.")
    adc = device(ctx, b"cf-ad9361-lpc")
    phy = device(ctx, b"ad9361-phy")
    if not adc or not phy:
        sys.exit("Missing ADC or PHY.")
    lanes = [channel(adc, f"voltage{i}".encode(), False) for i in range(4)]
    if not all(lanes):
        sys.exit("Expected four RX scan elements.")
    def attr(ch, name):
        val = L()
        if not ch or read(ch, name, c.byref(val)) < 0:
            sys.exit(f"Cannot read {name.decode()}.")
        return val.value
    rx = channel(phy, b"voltage0", False)
    lo = channel(phy, b"altvoltage0", True)
    def settings():
        return (attr(rx,b"sampling_frequency"), attr(lanes[0],b"sampling_frequency"),
                attr(rx,b"rf_bandwidth"), attr(lo,b"frequency"))
    actual = settings()
    print("PHY Hz, stream Hz, RF BW Hz, LO Hz:", *actual)
    if sys.argv[1] == "CHECK":
        print("IIO metadata read. No buffer opened.")
        sys.exit(0)
    # Check complete observed profiles, then hold the first one across trials.
    mode, length, streams, result, first_bw, target = sys.argv[1:]
    diag = mode in ("STALLS", "FINAL")
    buffers = diag or mode == "BUFFERS"
    final = mode == "FINAL"
    long_run = buffers or mode == "LONG"
    if long_run:
        if streams != "2" or not (policy == "cpu1" or (final and policy == "auto" and length == "262144")):
            sys.exit("Unexpected timed configuration.")
        mode = "SWEEP"
    n, receivers = int(length), int(streams)
    profiles = {(65536, 2000000), (262144, 1920000), (262144, 7000000)}
    phy_rate, stream_rate, bw, tuning = actual
    if buffers:
        if target != "10000000":
            sys.exit("Buffer sweep requires 10 MSPS.")
        profiles = {(v, 7000000) for v in (65536, 131072, 262144, 524288)}
    if (mode not in ("GO", "BASELINE", "SWEEP") or receivers not in (1, 2)
            or (n, bw) not in profiles
            or (phy_rate, stream_rate, tuning) != (int(target), int(target), 1574919998)
            or (mode == "SWEEP" and not buffers and (n, bw) != (262144, 7000000))
            or (first_bw and bw != int(first_bw))):
        sys.exit("Settings differ from the capture snapshot. No capture.")
    for ch in lanes[:2 * receivers]:
        enable(ch)
    stride = 4 * receivers
    if size(adc) != stride:
        sys.exit("Unexpected scan size. No capture.")
    # Exclude the first refill. BASELINE times at least five seconds of samples.
    seconds = 3 if mode == "SWEEP" else 5
    blocks = (2000000 + n - 1) // n if mode == "GO" else 1 + (seconds * stream_rate + n - 1) // n
    opened = time.monotonic()
    buf = create(adc, n, False)
    if not buf:
        sys.exit(f"Cannot open RX buffer (errno {c.get_errno()}).")
    try:
        def take():
            count = refill(buf)
            if count != n * stride:
                sys.exit(f"Refill returned {count}, expected {n*stride}.")

        def drain_until(token):
            # Keep the same live worker throughout selection and restoration.
            while not select.select([0], [], [], 0)[0]:
                take()
            if os.read(0, 1) != token:
                sys.exit("Controller disconnected.")

        if guarded:
            take()
            first_ms = (time.monotonic()-opened)*1000
            drain_until(b"S")
            for _ in range(8):
                take()  # Drain queued blocks before timing both policies.
        stamps = []
        gaps = []
        def wait_ms():
            try:
                with open("/proc/self/schedstat") as f:
                    return int(f.read().split()[1])/1e6
            except (OSError, ValueError, IndexError):
                return None
        heartbeat = 4
        while long_run or len(stamps) < blocks:
            if diag:
                wait = wait_ms()
                start = time.monotonic_ns()
            take()
            stamps.append(time.monotonic())
            if diag and len(stamps)>1 and stamps[-1]-stamps[-2] >= .15:
                refill_ms = (time.monotonic_ns()-start)/1e6
                end = wait_ms()
                gaps.append([round(stamps[-2]-stamps[0],3), round(refill_ms,2),
                             None if None in (wait,end) else round(end-wait,2)])
            if long_run:
                if select.select([0], [], [], 0)[0]:
                    sys.exit("Controller disconnected during timed trial.")
                duration = stamps[-1] - stamps[0]
                if duration >= (60 if final else 30):
                    break
                if duration >= heartbeat:
                    os.write(1, b"PROGRESS\n")
                    heartbeat += 4
        if guarded:
            os.write(1, b"MEASURED\n")
            drain_until(b"C")
        else:
            first_ms = (stamps[0]-opened)*1000
    finally:
        destroy(buf)
    if settings() != actual:
        sys.exit("Radio configuration changed during the test. Discard this result.")
    elapsed = stamps[-1] - stamps[0]
    blocks = len(stamps)
    rate = (blocks-1)*n/elapsed/1e6
    import statistics
    intervals = [(b-a)*1000 for a,b in zip(stamps, stamps[1:])]
    longest = max(intervals)
    if diag:
        with open(result+".gaps","x") as f:
            json.dump(gaps,f)
    print(f"{blocks} full buffers, {blocks*n*stride} bytes discarded. Timing excludes first refill.")
    print(f"{elapsed:.4f} s, {rate:.3f} MSPS/RX, {stride*rate:.2f} MB/s. Continuity unverified.")
    with open(result, "x") as f:
        json.dump(dict(receivers=receivers, requested_hz=int(target), phy_hz=actual[0], stream_hz=actual[1],
            rf_bandwidth_hz=actual[2], lo_hz=actual[3], buffer_samples=n,
            timed_samples_per_rx=(blocks-1)*n, timed_bytes=(blocks-1)*n*stride,
            seconds=elapsed, msps_per_rx=rate, payload_MB_s=rate*stride,
            first_buffer_ms=first_ms, max_refill_interval_ms=longest,
            median_interval_ms=statistics.median(intervals),
            p99_interval_ms=sorted(intervals)[(99*len(intervals)-1)//100],
            stalls_150ms=sum(t >= 150 for t in intervals),
            over_150pct=sum(t > 1500*n/stream_rate for t in intervals)), f)
finally:
    close(ctx)
'''

# Guarded modes stage a temporary executable. Never force-disable a buffer.
remote = r'''
set -eu
fail() { echo "STOP $*"; exit 1; }
expect() {
    value=$(cat "$1") || fail "Cannot read $1"
    [ "$value" = "$2" ] || fail "$1 expected $2, got $value"
}
[ "$(hostname)" = pluto ] && [ "$(uname -m)" = armv7l ] || fail "Unexpected board hostname or architecture"
set -- ${SSH_CONNECTION:-}
[ "$#" = 4 ] || fail "SSH_CONNECTION unavailable or incomplete"
[ "$1" = 10.30.200.52 ] && [ "$3" = 10.30.200.47 ] || fail "Unexpected SSH path $1 to $3"
idle() {
    rx= tx= phy=
    for d in /sys/bus/iio/devices/iio:device*; do
        case "$(cat "$d/name")" in
            ad9361-phy) phy=$d;;
            cf-ad9361-lpc) rx=$d;;
            cf-ad9361-dds-core-lpc) tx=$d;;
        esac
        for f in "$d"/buffer/enable "$d"/buffer[0-9]*/enable; do
            [ -e "$f" ] || continue
            expect "$f" 0
        done
    done
    [ -n "$rx" ] || fail "Missing cf-ad9361-lpc"
    [ -n "$tx" ] || fail "Missing cf-ad9361-dds-core-lpc"
    expect "$tx/buffer/enable" 0
    expect "$rx/buffer/enable" 0
    if [ -z "$length" ]; then
        length=$(cat "$rx/buffer/length") || fail "Cannot read RX length"
        case "$length" in ''|0|*[!0-9]*) fail "Invalid RX length";; esac
        case "$mode:$length" in
            CHECK:*|GO:65536|GO:262144|BASELINE:65536|BASELINE:262144|SWEEP:262144) ;;
            *) fail "Unrecognized RX length $length";;
        esac
    fi
    expect "$rx/buffer/length" "$length"
    for f in "$rx"/scan_elements/*_en; do
        expect "$f" 0
    done
    for i in 0 1 2 3; do
        f=$rx/scan_elements/in_voltage$i
        expect "${f}_en" 0
        expect "${f}_index" "$i"
        expect "${f}_type" 'le:S12/16>>0'
    done
    for f in /proc/net/tcp /proc/net/tcp6; do
        [ -e "$f" ] || continue
        awk '$2 ~ /:76DF$/ && $4 != "0A" && $4 != "06" {exit 1}' "$f" ||
            fail "Possible iiod client or unreadable $f"
    done
    [ -r /proc/net/tcp ] || fail "Cannot check TCP clients"
}
counter() {
    v=$(cat "/sys/class/net/eth0/statistics/${1}_bytes") || exit 1
    case "$v" in ''|*[!0-9]*) exit 1;; esac
    echo "$v"
}
preflight() {
    idle
    a=$(counter tx) || fail "Cannot read eth0 TX bytes"
    b=$(counter rx) || fail "Cannot read eth0 RX bytes"
    sleep 2
    c=$(counter tx) || fail "Cannot recheck eth0 TX bytes"
    d=$(counter rx) || fail "Cannot recheck eth0 RX bytes"
    for n in "$((c-a))" "$((d-b))"; do
        [ "$n" -ge 0 ] && [ "$n" -lt 100000 ] || fail "eth0 traffic or reset. TX $((c-a)), RX $((d-b)) bytes in 2 s"
    done
    idle
}
snapshot() {
    for field in in_voltage_sampling_frequency out_voltage_sampling_frequency \
        in_voltage_rf_bandwidth out_voltage_rf_bandwidth in_out_voltage_filter_fir_en \
        in_voltage_filter_fir_en out_voltage_filter_fir_en ensm_mode trx_rate_governor \
        rx_path_rates tx_path_rates; do
        val=$(cat "$phy/$field") || return 1
        [ -n "$val" ] || return 1
        echo "$field=$val"
    done
    for f in "$phy"/out_altvoltage0*frequency "$rx/in_voltage_sampling_frequency"; do
        val=$(cat "$f") || return 1
        echo "$f=$val"
    done
}
restore_buffer() {
    # libiio may leave the requested length and watermark set after close.
    # Never write through a new client, active scan or unrelated setting.
    for f in /proc/net/tcp /proc/net/tcp6; do
        [ -e "$f" ] || continue
        awk '$2 ~ /:76DF$/ && $4 != "0A" && $4 != "06" {exit 1}' "$f" || return 1
    done
    [ -r /proc/net/tcp ] || return 1
    for f in "$rx"/scan_elements/*_en; do
        [ "$(cat "$f")" = 0 ] || return 1
    done
    lenfile=$rx/buffer/length
    now=$(cat "$lenfile") || return 1
    case "$now" in "$length"|"$requested") ;; *) return 1;; esac
    if [ -n "$water" ]; then
        mark=$(cat "$wm") || return 1
        case "$mark" in "$water"|"$requested") ;; *) return 1;; esac
    fi
    if [ "$now" != "$length" ]; then
        printf '%s\n' "$length" > "$lenfile" || return 1
    fi
    if [ -n "$water" ] && [ "$(cat "$wm")" != "$water" ]; then
        printf '%s\n' "$water" > "$wm" || return 1
        [ "$(cat "$wm")" = "$water" ] || return 1
    fi
    [ "$(cat "$lenfile")" = "$length" ]
}
restore() {
    [ "$armed" = 1 ] || return 0
    # Ignore hangups during recovery.
    trap '' HUP INT TERM PIPE
    for wait_s in 1 2 3; do
        [ "$(cat "$rx/buffer/enable")" = 0 ] && break
        sleep 1
    done
    [ "$(cat "$rx/buffer/enable")" = 0 ] && [ "$(cat "$tx/buffer/enable")" = 0 ] || return 1
    printf '%s\n' "$original" > "$ratefile" || return 1
    after=$(snapshot) || return 1
    [ "$after" = "$before" ] || return 1
    if [ "$buffers" = 1 ]; then restore_buffer || return 1; fi
    armed=0
    trap 'exit 1' HUP INT TERM PIPE
}
cleanup() {
    if [ "$armed" = 1 ]; then
        restore || echo "URGENT: could not verify original clocks or buffer. Recheck board." >&2
    fi
    if [ -n "$workdir" ]; then
        rm -f "$workdir/guard"
        rmdir "$workdir"
    fi
}
prepare_rate() {
    [ -n "$phy" ] || fail "No radio PHY"
    ratefile=$phy/in_voltage_sampling_frequency
    expect "$ratefile" 2000000
    expect "$phy/out_voltage_sampling_frequency" 2000000
    expect "$rx/in_voltage_sampling_frequency" 2000000
    expect "$phy/in_voltage_rf_bandwidth" 7000000
    expect "$phy/out_voltage_rf_bandwidth" 18000000
    expect "$phy/in_out_voltage_filter_fir_en" 1
    expect "$phy/in_voltage_filter_fir_en" 1
    expect "$phy/out_voltage_filter_fir_en" 1
    expect "$phy/ensm_mode" fdd
    expect "$phy/trx_rate_governor" nominal
    for f in "$phy"/out_altvoltage0*frequency; do expect "$f" 1574919998; done
    current=$(snapshot) || fail "Cannot snapshot radio"
    if [ "$trial" = 1 ]; then
        original=$(cat "$ratefile")
        [ "$original" = 2000000 ] || fail "Unexpected starting rate"
        before=$current
        echo "BACKUP"
        echo "$before"
        if [ "$buffers" = 1 ]; then
            echo "rx_length=$length"
            echo "rx_watermark=$water"
        fi
        echo "END"
        read -r -t 8 ack && [ "$ack" = SAVED ] || fail "Backup not confirmed"
    fi
    [ "$current" = "$before" ] || fail "Initial settings changed"
    idle
    [ "$(snapshot)" = "$before" ] || fail "Configuration drift"
    armed=1
    printf '%s\n' "$target" > "$ratefile" || return 1
    [ "$(cat "$ratefile")" = "$target" ] &&
        [ "$(cat "$phy/out_voltage_sampling_frequency")" = "$target" ] &&
        [ "$(cat "$rx/in_voltage_sampling_frequency")" = "$target" ]
}
sample_tasks() {
    # Snapshot active threads, keyed by TID plus start time to avoid ID reuse.
    awk 'NF >= 39 {print "T", $1, $22, $14+$15, $39}' /proc/"$daemon"/task/*/stat &&
    awk '$NF=="eth0" {print "I", "eth0", $2, $3}
         $1=="NET_RX:" {print "I", "netrx", $2, $3}' /proc/interrupts /proc/softirqs
}
if [ "$profile" = 1 ] || [ "$affinity" = 1 ]; then
    daemon=$(pidof iiod) || fail "No iiod"
    case "$daemon" in ''|*[!0-9]*) fail "Expected one iiod process";; esac
fi
armed=0
workdir=
if [ "$mode" = SWEEP ]; then
    trap cleanup EXIT
    trap 'exit 1' HUP INT TERM PIPE
fi
if [ "$affinity" = 1 ]; then
    grep -q ' /tmp tmpfs ' /proc/mounts || fail "Need tmpfs"
    umask 077
    workdir=$(mktemp -d /tmp/oviyan-affinity.XXXXXX)
    echo STAGE
    head -c "$bytes" > "$workdir/guard"
    echo "$digest  $workdir/guard" | sha256sum -c - >&2 || fail "Helper hash mismatch"
    chmod 700 "$workdir/guard"
    set -- $policies
fi
trial=0
for target in $trials; do
    trial=$((trial+1))
    if [ "$trial" != 1 ]; then
        read -r next
        [ "$next" = NEXT ] || exit 1
    fi
    preflight
    if [ "$mode" = SWEEP ]; then
        if [ "$buffers" = 1 ]; then
            requested=$2
            case "$requested" in 65536|131072|262144|524288) ;; *) fail "Invalid length";; esac
            wm=$rx/buffer/watermark
            if [ "$trial" = 1 ]; then
                water=
                if [ -e "$wm" ]; then
                    water=$(cat "$wm") || fail "Cannot read watermark"
                    case "$water" in ''|*[!0-9]*) fail "Invalid watermark";; esac
                fi
            fi
            if [ -n "$water" ]; then expect "$wm" "$water"; fi
        fi
        if ! prepare_rate; then
            restore || fail "RESTORE NOT VERIFIED after rate rejection"
            fail "Rate $target rejected or readback mismatch. Original settings verified."
        fi
    fi
    if [ "$focus" = 1 ]; then
        cpu_start=$(grep '^cpu[01] ' /proc/stat) || fail "CPU counters unavailable"
    fi
    if [ "$diag" = 1 ]; then
        tcpstats() {
            awk '/^Tcp:|^TcpExt:/ {
                if ($2 !~ /^[0-9]/) { for(i=2;i<=NF;i++) key[i]=$i }
                else for(i=2;i<=NF;i++) v[key[i]]=$i
            } END {print "x" v["RetransSegs"],"x" v["TCPTimeouts"],"x" v["TCPLossProbes"]}' /proc/net/snmp /proc/net/netstat 2>/dev/null || :
        }
        net_start=$(tcpstats)
    fi
    if [ "$affinity" = 1 ]; then
        policy=$1
        shift
        if [ "$buffers" = 1 ]; then shift; fi
        if ! "$workdir/guard" "$daemon" "$policy" $extended; then
            echo GUARD_FAILED
        fi
    else
        echo "READY $length"
    fi
    if [ "$profile" = 1 ]; then
        sleep 1
        first=$(sample_tasks) || first=missing
        sleep 1
        last=$(sample_tasks) || last=missing
    fi
    if [ "$mode" = SWEEP ]; then
        read -r -t 18 token || exit 1
    else
        read -r token
    fi
    [ "$token" = DONE ] || exit 1
    if [ "$diag" = 1 ]; then net_end=$(tcpstats); fi
    if [ "$focus" = 1 ]; then cpu_end=$(grep '^cpu[01] ' /proc/stat) || cpu_end=missing; fi
    sleep 1
    restore || fail "RESTORE NOT VERIFIED. Stop and inspect the board."
    idle
    echo IDLE
    if [ "$focus" = 1 ]; then echo $cpu_start $cpu_end; fi
    if [ "$diag" = 1 ]; then echo "$net_start"; echo "$net_end"; fi
    if [ "$profile" = 1 ]; then printf '%s\n' "$first" SECOND "$last" END; fi
done
'''

if os.uname().nodename.split('.')[0] != "hft02" or not os.isatty(2):
    sys.exit("Run interactively on hft02.")
print("CHECK reads metadata only. GO opens dual RX for ~1 s and discards samples.")
print("BASELINE times 1, 2, 2, 1 RX for ~5 s each. No IQ saved.")
print("SWEEP temporarily changes shared RX/TX clocks. 4, 6, 8, 10, 12.5 MSPS, dual then single.")
print("FOCUS uses the same temporary clock changes for 9 dual RX trials at 8/9/10 MSPS.")
print("PROFILE samples IIOD threads and interrupts in 3 dual RX trials at 9 MSPS.")
print("AFFINITY compares auto vs CPU 1 at 9 and 10 MSPS. Temporarily pins one new IIOD thread.")
print("LONG pins a worker to CPU 1 for 8 x 30 s dual RX at 9/10/11/12.5 MSPS. Allow 6 minutes.")
print("BUFFERS tests 4 temporary RX lengths twice at 10 MSPS, CPU 1, 2 RX, 30 s each. Allow 6 minutes.")
print("STALLS profiles TCP and host pauses in three 30 s BUFFERS trials.")
print("FINAL runs 11 x 60 s dual RX at 10 MSPS, varying CPU and buffers. Reserve 13 min.")
print("Live modes require exclusive access. Restore and verify 2 MSPS after each trial.", flush=True)
with open('/dev/tty') as tty:
    mode = tty.readline().strip()
profile = mode == "PROFILE"
diag = mode in ("STALLS", "FINAL")
buffers = diag or mode == "BUFFERS"
long_run = buffers or mode == "LONG"
affinity = mode == "AFFINITY" or long_run
focus = mode == "FOCUS" or profile or affinity
policies = ["auto", "cpu1", "cpu1", "auto", "cpu1", "auto", "auto", "cpu1"]
if long_run:
    policies = ["cpu1"] * 8
sizes = [131072, 262144, 65536, 524288, 524288, 65536, 262144, 131072]
plan = {"CHECK": [0], "GO": [2], "BASELINE": [1, 2, 2, 1], "SWEEP": [2, 1]*5,
        "FOCUS": [2]*9, "PROFILE": [2]*3, "AFFINITY": [2]*8, "LONG": [2]*8, "BUFFERS": [2]*8}.get(mode)
if diag:
    sizes = [131072,262144,131072]
    plan = [2]*3
if mode == "FINAL":
    # Rotate auto, pinned control and larger buffer once per position.
    cases = {"A":("auto",262144),"B":("cpu1",262144),"C":("cpu1",524288),"D":("cpu1",131072)}
    policies,sizes = zip(*(cases[k] for k in "ABCDBCADCAB"))
    plan = [2]*len(sizes)
if not plan:
    sys.exit("Cancelled.")
if affinity:
    digest = "b58446854ce95629c4ced76e5f4ee9976eed0d79555acf6603498b4820a4d1c2"
    binary = Path("iio-affinity-armv7").read_bytes()
    if hashlib.sha256(binary).hexdigest() != digest:
        sys.exit("Unexpected ARM helper. No connection made.")
log = Path(mkdtemp(prefix="pluto-iio-",dir=".")).resolve() / "result.txt"
print("Host log:", log, flush=True)

def interrupted(*_):
    raise SystemExit("Interrupted or timed out. Verify idle state with CHECK before retrying.")

signal.signal(signal.SIGALRM, interrupted)
signal.signal(signal.SIGHUP, interrupted)
signal.signal(signal.SIGTERM, interrupted)
def require_reply(expected, message):
    reply = ssh.stdout.readline().decode(errors="replace").strip()
    if expected == "READY" and reply.startswith("READY ") and reply[6:].isdigit():
        return reply[6:]
    if expected == "READY" or reply != expected:
        reason = reply or f"SSH closed (exit {ssh.wait(timeout=3)}). Check SSH errors above."
        with log.open("a") as f:
            print(message, reason, file=f)
        sys.exit(f"{message} {reason}")

if buffers:
    rates = [10000000]*len(sizes)
elif long_run:
    rates = [9000000, 10000000, 11000000, 12500000, 12500000, 11000000, 10000000, 9000000]
elif affinity:
    rates = [9000000]*4 + [10000000]*4
elif profile:
    rates = [9000000]*3
elif focus:
    rates = [v*1000000 for v in (8,9,10, 9,10,8, 10,8,9)]
elif mode == "SWEEP":
    rates = [hz for hz in (4000000, 6000000, 8000000, 10000000, 12500000) for _ in range(2)]
else:
    rates = [2000000]*len(plan)
operation = "SWEEP" if focus else mode
trials = " ".join(map(str, rates))
remote = f"mode={operation}\nfocus={int(focus)}\nprofile={int(profile)}\nlength=\ntrials='{trials}'\n" + remote
remote = f"extended={'60' if mode=='FINAL' else ''}\ndiag={int(diag)}\naffinity={int(affinity)}\nbuffers={int(buffers)}\n" + remote
if affinity:
    if buffers:
        policies_arg = [f"{p} {n}" for p,n in zip(policies, sizes)]
    else:
        policies_arg = policies
    remote = f"bytes={len(binary)}\ndigest={digest}\npolicies='{' '.join(policies_arg)}'\n" + remote
# Keep SSH exec requests small. Send only the shell program before STAGE.
program = remote.rstrip("\n").encode("ascii")
bootstrap = f'''set -eu
script=$(head -c {len(program)})
[ "${{#script}}" = {len(program)} ] || exit 1
exec sh -c "$script"'''
ssh = subprocess.Popen(["ssh","-T","-o","StrictHostKeyChecking=yes","-o","ConnectTimeout=8",
                        "root@10.30.200.47",bootstrap], stdin=subprocess.PIPE, stdout=subprocess.PIPE)

def send(token):
    ssh.stdin.write(token + b"\n")
    ssh.stdin.flush()

def cpu_load(line):
    values = {}
    for cpu in ("cpu0","cpu1"):
        readings = line.split(cpu+" ")[1:]
        if len(readings) != 2:
            sys.exit("Incomplete CPU counters after restoration.")
        a,b = [list(map(int,r.split()[:8])) for r in readings]
        delta = [y-x for x,y in zip(a,b)]
        total = sum(delta)
        busy = sum(delta[:3]) + sum(delta[5:7])
        values[cpu] = round(100*busy/total,1) if total and min(delta)>=0 else "NA"
    return values

def read_profile(i):
    snapshots = []
    with (log.parent / f"threads-{i}.txt").open("xb") as out:
        for end in (b"SECOND\n", b"END\n"):
            tasks, counters = {}, {}
            for line in ssh.stdout:
                out.write(line)
                if line == end:
                    break
                fields = line.decode().split()
                if fields[0] == "T":
                    _, tid, born, ticks, core = fields
                    tasks[tid, born] = (int(ticks), core)
                elif fields[0] == "I":
                    counters[fields[1]] = tuple(map(int, fields[2:]))
                else:
                    sys.exit("Incomplete profile. Rate restoration already verified.")
            else:
                sys.exit("Missing board profile.")
            snapshots.append((tasks, counters))
    (a, old), (b, new) = snapshots
    work = sorted(((b[k][0]-a[k][0], k[0], a[k][1], b[k][1]) for k in a.keys() & b.keys()), reverse=True)
    active = " ".join(f"{tid}:{ticks}@{x}>{y}" for ticks,tid,x,y in work if ticks > 0)
    data = {"threads": active or "none"}
    for name in ("eth0","netrx"):
        data[name] = "/".join(str(v-u) for u,v in zip(old[name],new[name]))
    return data

def measure_guarded(args, policy, detail):
    # The board snapshots idle tasks before READY. Opening the client now
    # creates the new worker that the helper is allowed to select.
    proc = subprocess.Popen(args + [policy], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=detail)
    active = None
    released = False
    try:
        signal.alarm(10)
        response = ssh.stdout.readline().decode().split()
        if (len(response) != 5 or response[:2] != ["ACTIVE", policy]
                or not all(v.isdigit() for v in response[2:])):
            sys.exit(f"Worker selection failed: {response}")
        active = response
        _, _, tid, born, ticks = active
        print(f"{policy} worker {tid}, start {born}, {ticks} ticks", file=detail, flush=True)
        proc.stdin.write(b"S")
        proc.stdin.flush()
        measured = proc.stdout.readline()
        while long_run and measured == b"PROGRESS\n":
            ssh.stdin.write(b"K")
            ssh.stdin.flush()
            response = ssh.stdout.readline()
            if response != b"ALIVE\n":
                released = response == b"GUARD_FAILED\n"
                sys.exit("Worker guard failed. Check IIOD affinity before retrying.")
            signal.alarm(10)
            measured = proc.stdout.readline()
        ssh.stdin.write(b"R")
        ssh.stdin.flush()
        released = True
        require_reply("RESTORED 0-1", "Worker restoration unverified. Stop and check IIOD.")
        if measured != b"MEASURED\n":
            sys.exit(f"Measurement failed. See {detail.name}")
        proc.stdin.write(b"C")
        proc.stdin.flush()
        rc = proc.wait(timeout=4)
        return rc, dict(policy=policy, worker_tid=tid, worker_start=born, ticks=ticks,
                        original_mask="0-1", measured_mask="1" if policy == "cpu1" else "0-1",
                        restored_mask="0-1")
    finally:
        signal.alarm(0)
        if active and not released:
            # Try to release the mask before closing the live client on cancellation.
            try:
                import select
                ssh.stdin.write(b"R")
                ssh.stdin.flush()
                if select.select([ssh.stdout], [], [], 2)[0]:
                    ssh.stdout.readline()
            except OSError:
                pass
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass
        if proc.poll() is None:
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        proc.stdout.close()

def comparison():
    with (log.parent / "results.csv").open() as f:
        rows = list(csv.DictReader(f))
    if len(rows) != len(plan) or any(r["restored_mask"] != "0-1" for r in rows):
        sys.exit("Incomplete comparison.")
    with (log.parent / "comparison.csv").open("x", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["target_msps_per_rx", "policy", "runs", "median_MB_s",
                         "median_msps_per_rx", "pct_vs_auto", "max_gap_ms", "slow_refills"])
        print("Target  Policy   Runs  MB/s   MSPS/RX  vs auto  MaxGap_ms  Slow")
        for target in sorted(set(rates)):
            for policy in ("auto", "cpu1"):
                group = [r for r in rows if r["policy"] == policy and int(r["requested_hz"]) == target]
                mb = statistics.median(float(r["payload_MB_s"]) for r in group)
                if policy == "auto":
                    base = mb
                delta = 100*(mb/base - 1)
                gap = max(float(r["max_refill_interval_ms"]) for r in group)
                slow = sum(int(r["over_150pct"]) for r in group)
                writer.writerow([target/1e6, policy, len(group), mb, mb/8, delta, gap, slow])
                print(f"{target/1e6:6g}  {policy:6} {len(group):4} {mb:6.2f} {mb/8:8.3f} "
                      f"{delta:+7.2f}% {gap:9.2f} {slow:5}")

def trial(i, receivers, first_bw):
    signal.alarm(90 if i == 1 else 15)
    target = rates[i-1]
    if i > 1:
        send(b"NEXT")
    elif operation == "SWEEP":
        if affinity:
            require_reply("STAGE", "Board cannot stage the verified helper.")
            ssh.stdin.write(binary)
            ssh.stdin.flush()
        require_reply("BACKUP", "Preflight failed before rate change.")
        with (log.parent / "before.txt").open("xb") as backup:
            for line in ssh.stdout:
                if line == b"END\n":
                    break
                backup.write(line)
            else:
                sys.exit("Backup interrupted.")
            backup.flush()
            os.fsync(backup.fileno())
        send(b"SAVED")
    length = require_reply("READY", f"Preflight failed. Trial {i} did not start.")
    if buffers:
        # READY reports the verified idle length. libiio requests the trial length.
        if length != "262144":
            sys.exit("Unexpected starting buffer length.")
        length = str(sizes[i-1])
    signal.alarm(0)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    print(f"[{i}/{len(plan)}] {mode}  {target/1e6:g} MSPS  RX length {length}  Receivers {receivers}", flush=True)
    detail = log.parent / f"trial-{i}.txt"
    result = log.parent / f"trial-{i}.json"
    extra = {}
    try:
        with detail.open("x") as f:
            print(stamp, mode, "RX length", length, file=f, flush=True)
            try:
                args = [sys.executable, "-u", "-c", worker, mode if long_run else operation,
                        length, str(receivers), str(result), first_bw, str(target)]
                if affinity:
                    rc, extra = measure_guarded(args, policies[i-1], f)
                else:
                    rc = subprocess.run(args, stdout=f, stderr=subprocess.STDOUT,
                                        timeout=12 if operation in ("BASELINE", "SWEEP") else 8).returncode
            except subprocess.TimeoutExpired:
                print("IIO timed out.", file=f)
                rc = 1
    finally:
        signal.alarm(12)
        send(b"DONE")
        require_reply("IDLE", "Could not confirm idle state. Stop and check the board.")
        cpu = cpu_load(ssh.stdout.readline().decode()) if focus else {}
        if diag:
            a,b = [ssh.stdout.readline().split() for _ in range(2)]
            for j,k in enumerate(("Retrans","Timeouts","Probes")):
                cpu[k] = "NA"
                if len(a)==len(b)==3 and a[j][1:].isdigit() and b[j][1:].isdigit():
                    d = int(b[j][1:])-int(a[j][1:])
                    if d>=0: cpu[k]=d
        if profile:
            cpu.update(read_profile(i))
        signal.alarm(0)

    report = detail.read_text() + "RX/TX buffers idle, RX length and scan flags match.\n"
    if operation == "SWEEP":
        report += "Verified original 2 MSPS RX/TX and matching clock and RF snapshot.\n"
    with log.open("a") as f:
        f.write(report)
    print(report, end="", flush=True)
    if rc:
        sys.exit("Stopping after failed trial.")
    if receivers:
        row = dict(trial=i, host_utc=stamp, mode=mode, **json.loads(result.read_text()), **cpu, **extra)
        with (log.parent / "results.csv").open("a", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(row))
            if i == 1:
                writer.writeheader()
            writer.writerow(row)
        return str(row["rf_bandwidth_hz"])

try:
    ssh.stdin.write(program)
    ssh.stdin.flush()
    first_bw = ""
    for i, receivers in enumerate(plan, 1):
        first_bw = trial(i, receivers, first_bw)
    if ssh.wait(timeout=3):
        sys.exit("SSH exited with an error. Check the board.")
    if mode != "CHECK":
        print("Completed trials:", log.parent / "results.csv")
    if diag:
        print("Run CPU Samples MB/s P99_ms Max_ms Stalls Retrans Timeouts Probes MaxRefill_ms HostWait_ms")
        for r in csv.DictReader((log.parent/"results.csv").open()):
            gaps=json.loads((log.parent/f"trial-{r['trial']}.json.gaps").read_text())
            print(r["trial"],r["policy"],r["buffer_samples"],round(float(r["payload_MB_s"]),2),
                  round(float(r["p99_interval_ms"]),2),
                  round(float(r["max_refill_interval_ms"]),2),len(gaps),r["Retrans"],r["Timeouts"],r["Probes"],
                  *(max((g[j] for g in gaps if g[j]!=None),default="-") for j in (1,2)))
    elif buffers:
        print("Run Samples MSPS/RX MB/s P50_ms P99_ms Max_ms >=150ms CPU0% CPU1%")
        with (log.parent / "results.csv").open() as f:
            for r in csv.DictReader(f):
                print(r["trial"], r["buffer_samples"], *(round(float(r[k]),3) for k in
                    ("msps_per_rx","payload_MB_s","median_interval_ms","p99_interval_ms","max_refill_interval_ms")),
                    r["stalls_150ms"], r["cpu0"], r["cpu1"])
    elif long_run:
        print("Run Target MSPS/RX MB/s %target P99_ms Max_ms Slow CPU0% CPU1%")
        with (log.parent / "results.csv").open() as f:
            for r in csv.DictReader(f):
                target = int(r["requested_hz"])/1e6
                rate = float(r["msps_per_rx"])
                print(r["trial"], target, round(rate,3), round(float(r["payload_MB_s"]),2),
                      round(100*rate/target,2), round(float(r["p99_interval_ms"]),2),
                      round(float(r["max_refill_interval_ms"]),2), r["over_150pct"], r["cpu0"], r["cpu1"])
    elif affinity:
        comparison()
    elif profile:
        print("MB/s  CPU0% CPU1%  eth0(0/1) NET_RX(0/1) TID:ticks@first>last")
        with (log.parent / "results.csv").open() as f:
            for r in csv.DictReader(f):
                print(round(float(r["payload_MB_s"]),2), r["cpu0"], r["cpu1"], r["eth0"], r["netrx"], r["threads"])
    elif focus:
        print("Target  MSPS/RX  MB/s  Median_ms Max_ms Slow CPU0% CPU1%")
        with (log.parent / "results.csv").open() as f:
            for r in csv.DictReader(f):
                print(int(r["requested_hz"])//1000000, *(round(float(r[k]),3) for k in
                    ("msps_per_rx","payload_MB_s","median_interval_ms","max_refill_interval_ms")),
                    r["over_150pct"], r["cpu0"], r["cpu1"])
except (BrokenPipeError, subprocess.TimeoutExpired):
    sys.exit("SSH interrupted. Verify board state before retrying.")
except KeyboardInterrupt:
    sys.exit("Cancelled. Verify board state before retrying.")
finally:
    signal.alarm(0)
    try:
        ssh.stdin.close()
    except BrokenPipeError:
        pass
    if ssh.poll() is None:
        try:
            ssh.wait(timeout=6)
        except subprocess.TimeoutExpired:
            ssh.terminate()
            try:
                ssh.wait(timeout=2)
            except subprocess.TimeoutExpired:
                ssh.kill()
                ssh.wait()
PY
)
