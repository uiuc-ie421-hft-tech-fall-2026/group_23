"""Run the pasteable hft02 script entirely offline, including its board shell."""
import csv
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/pluto_iio_check.sh"

# Stand in for libiio 0.x. Each capture gets a new process and a fresh channel mask.
FAKE_IIO = """
import os
from pathlib import Path
from unittest.mock import Mock
lib = Mock()
events = Path("events")
def record(event):
    with events.open("a") as f:
        print(event, file=f)
def attr(ch, name, ptr):
    case = os.environ["CASE"]
    bw = 7000000 if case in ("go7", "baseline7", "bw_drift", "mixed") else 1920000
    if case == "bw_drift" and Path("trial2").exists():
        bw = 1920000
    hz = {b"frequency": 1574919998, b"rf_bandwidth": bw}
    if case.startswith("sweep"):
        hz[b"rf_bandwidth"] = 7000000
        hz[b"sampling_frequency"] = int(Path("iio:device0/in_voltage_sampling_frequency").read_text())
    ptr._obj.value = hz.get(name, 2000000)
    return 0
buffer_case = os.environ["CASE"].startswith("sweep_buffers")
length_file = Path("iio:device4/buffer/length")
mark_file = length_file.with_name("watermark")
def create(dev, length, cyclic):
    assert not cyclic
    if buffer_case:
        assert length in (65536, 131072, 262144, 524288)
        assert length_file.read_text().strip() == "262144"
        length_file.write_text(str(length))
        if mark_file.exists():
            mark_file.write_text(str(length))
    else:
        assert length == 262144
    record("open " + str(lib.iio_channel_enable.call_count))
    if Path("pid").exists():
        Path("active").touch()
    return True
def refill(buf):
    if guarded:
        time.sleep(0.0002 if buffer_case or "long" in os.environ["CASE"] else 0.002)
    if os.environ["CASE"] in ("sweep_short", "sweep_buffers_short"):
        return 1
    if os.environ["CASE"] == "short" and Path("closing").exists():
        return 1
    return n * sample_size()
def destroy(buf):
    record("close")
    if os.environ["CASE"] == "sweep_buffers_diag":
        for file in ("snmp", "netstat"):
            p=Path(file)
            p.write_text(p.read_text().replace(" 1 10", " 1 11").replace(" 10 1", " 11 1"))
    if os.environ["CASE"] == "sweep_buffers_drift":
        length_file.write_text("99999")
    Path("closing").touch()
    Path("active").unlink(missing_ok=True)
def sample_size():
    return 2 * lib.iio_channel_enable.call_count
lib.iio_context_set_timeout.return_value = 0
lib.iio_channel_attr_read_longlong.side_effect = attr
lib.iio_device_get_sample_size.side_effect = lambda _: sample_size()
lib.iio_device_create_buffer.side_effect = create
lib.iio_buffer_refill.side_effect = refill
lib.iio_buffer_destroy.side_effect = destroy
import itertools
ticks = itertools.count()
clock = Path("iio:device0/in_voltage_sampling_frequency")
hz = int(clock.read_text()) if clock.exists() else 2000000
factor = 1.25 if policy == "auto" else 1
def timestamp():
    i = next(ticks)
    return i * n * factor / hz + (0.207 if os.environ["CASE"] == "sweep_buffers_diag" and i>50 else 0)
time.monotonic = timestamp
"""

FAKE_GUARD = b"""#!/bin/bash
echo 'READY 262144'
if [ "$CASE" = sweep_no_worker ]; then exit 1; fi
echo "ACTIVE $2 777 1234 48"
while read -r -n 1 answer; do
    [ "$answer" = K ] || break
    [ "$CASE" != sweep_long_fail ] || exit 1
    echo ALIVE
done
[ "$answer" = R ] || exit 1
if [ "$CASE" = sweep_bad_restore ] && [ "$2" = cpu1 ]; then exit 1; fi
echo 'RESTORED 0-1'
"""


def start_fixture(tmp_path, request):
    # Used only with the optional real ARM package, against a private daemon.
    exe = tmp_path / "iiod"
    shutil.copy2(sys.executable, exe)
    daemon = subprocess.Popen([exe, "-c", """
import os, threading, time
os.sched_setaffinity(0, {0, 1})
def busy():
    while os.path.exists("active"):
        pass
while True:
    if os.path.exists("active"):
        t = threading.Thread(target=busy)
        t.start()
        t.join()
    time.sleep(.005)
"""], cwd=tmp_path)
    def finish():
        daemon.terminate()
        daemon.wait(timeout=4)
    request.addfinalizer(finish)
    (tmp_path / "pid").write_text(str(daemon.pid))


@pytest.mark.parametrize("case", ["baseline", "check", "busy", "short", "traffic", "drift",
                                  "go7", "baseline7", "bw_drift", "mixed",
                                  "sweep", "sweep_short", "sweep_reject", "sweep_eof",
                                  "sweep_changed", "sweep_busy", "sweep_focus", "sweep_profile",
                                  "sweep_affinity", "sweep_long", "sweep_long_fail", "sweep_bad_restore", "sweep_no_worker",
                                  "sweep_buffers", "sweep_buffers_short", "sweep_buffers_drift", "sweep_buffers_eof",
                                  "sweep_buffers_diag", "sweep_buffers_final"])
def test_fixed_rate_sweep(tmp_path, case, request):
    def put(path, value):
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"{value}\n")

    rx = "iio:device4"
    for dev, name in [(rx, "cf-ad9361-lpc"), ("iio:device3", "cf-ad9361-dds-core-lpc")]:
        put(f"{dev}/name", name)
        put(f"{dev}/buffer/enable", 0)
    put(f"{rx}/buffer/length", 65536 if case == "mixed" else 262144)
    for i in range(4):
        prefix = f"{rx}/scan_elements/in_voltage{i}"
        put(prefix + "_en", 0)
        put(prefix + "_index", i)
        put(prefix + "_type", "le:S12/16>>0")
    put("tcp", "0: 0100007F:76DF 00000000:0000 0A")
    put("tx_bytes", 100)
    put("rx_bytes", 100)
    (tmp_path / "events").touch()
    sweep = case.startswith("sweep")
    if sweep:
        put("iio:device0/name", "ad9361-phy")
        clock = tmp_path / "iio:device0/in_voltage_sampling_frequency"
        put(clock, 2000000)
        for path in ["iio:device0/out_voltage_sampling_frequency", rx + "/in_voltage_sampling_frequency"]:
            (tmp_path / path).symlink_to(clock)
        for field, value in dict(in_voltage_rf_bandwidth=7000000, out_voltage_rf_bandwidth=18000000,
                                 in_voltage_filter_fir_en=1, out_voltage_filter_fir_en=1,
                                 in_out_voltage_filter_fir_en=1, rx_path_rates="RX", tx_path_rates="TX",
                                 out_altvoltage0_RX_LO_frequency=1574919998, ensm_mode="fdd",
                                 trx_rate_governor="nominal").items():
            put("iio:device0/" + field, value)
        if case == "sweep_reject":
            (tmp_path / rx / "in_voltage_sampling_frequency").unlink()
            put(rx + "/in_voltage_sampling_frequency", 2000000)
        if case == "sweep_changed":
            put("iio:device0/in_voltage_rf_bandwidth", 1920000)
    put("answer", "SWEEP" if sweep else {"check": "CHECK", "go7": "GO"}.get(case, "BASELINE"))
    buffers = case.startswith("sweep_buffers")
    affinity = buffers or case in ("sweep_affinity", "sweep_long", "sweep_long_fail", "sweep_bad_restore", "sweep_no_worker")
    if case in ("sweep_focus", "sweep_profile") or affinity:
        put("answer", "LONG" if case.startswith("sweep_long") else "AFFINITY" if affinity else case.split("_")[1].upper())
        put("start", "cpu0 1 0 0 1 0 0 0 0\ncpu1 1 0 0 1 0 0 0 0")
        put("end", "cpu0 1 0 0 4 0 0 1 0\ncpu1 4 0 0 2 0 0 0 0")
    if buffers:
        put("answer", "BUFFERS")
        if case != "sweep_buffers_short":
            put(rx + "/buffer/watermark", 1)
        if case in ("sweep_buffers_diag", "sweep_buffers_final"):
            put("answer", "FINAL" if case.endswith("final") else "STALLS")
            put("snmp","Tcp: RtoAlgorithm RetransSegs\nTcp: 1 10")
            put("netstat","TcpExt: TCPTimeouts TCPLossProbes\nTcpExt: 10 1")
    put("local-shell", """#!/bin/sh
export SSH_CONNECTION='10.30.200.52 1234 10.30.200.47 22'
for cmd do :; done
[ "${#cmd}" -lt 1024 ] || exit 255
exec bash -c "$cmd"
""")
    (tmp_path / "local-shell").chmod(0o700)

    script = SCRIPT.read_text()
    replacements = {
        '["ssh",': '["./local-shell",',
        'exec sh -c "$script"': 'exec bash -c "$script"',
        'c.CDLL("libiio.so.0", use_errno=True)': "None\n" + FAKE_IIO,
        "os.uname().nodename.split('.')[0]": '"hft02"',
        "os.isatty(2)": "True", "open('/dev/tty')": "open('answer')",
        "$(hostname)": "pluto", "$(uname -m)": "armv7l",
        "/sys/bus/iio/devices/": "./", "/sys/class/net/eth0/statistics/": "./",
        "/proc/net/": "./", "sleep 1": "true",
        "sleep 2": """case "$CASE-$trial" in
            traffic-2) echo 200000 > tx_bytes;;
            busy-2) echo 1 > iio:device4/buffer/enable;;
            sweep_busy-2) echo 1 > iio:device4/buffer/enable;;
            drift-2) echo 65536 > iio:device4/buffer/length;;
            bw_drift-2) touch trial2;;
        esac""",
    }
    if case in ("sweep_eof", "sweep_buffers_eof"):
        replacements['read -r -t 18 token'] = 'read -r -t 18 token </dev/null'
    if case == "sweep_profile":
        replacements["pidof iiod"] = "echo 161"
        replacements['/proc/"$daemon"/task/*/stat'] = 'tasks/$phase'
        replacements["/proc/interrupts /proc/softirqs"] = "irq/$phase"
        for phase, ticks, core in (("first", 10, 0), ("last", 73, 1)):
            replacements[f"{phase}=$(sample_tasks)"] = f"phase={phase}; {phase}=$(sample_tasks)"
            fields = ["0"] * 39
            fields[0], fields[13], fields[38] = "555", str(ticks), str(core)
            put("tasks/" + phase, " ".join(fields))
            put("irq/" + phase, f"36: {ticks} 0 GIC eth0\nNET_RX: {ticks*2} 0")
    if affinity:
        replacements.update({"grep -q ' /tmp tmpfs ' /proc/mounts": "true",
                             "/tmp/oviyan-affinity.": "./oviyan-affinity.",
                             "pidof iiod": "echo 161"})
        if not shutil.which("sha256sum"):
            replacements["sha256sum -c -"] = "shasum -a 256 -c -"
        if case in ("sweep_affinity", "sweep_long", "sweep_buffers", "sweep_buffers_final") and os.getenv("PLUTO_TEST_ARM_HELPER"):
            start_fixture(tmp_path, request)
            replacements["pidof iiod"] = "cat pid"
            script = Path(os.environ["PLUTO_TEST_ARM_HELPER"]).resolve().with_name("pluto-affinity.sh").read_text()
        else:
            (tmp_path / "iio-affinity-armv7").write_bytes(FAKE_GUARD)
            digest = script.split('digest = "')[1].split('"')[0]
            replacements[digest] = hashlib.sha256(FAKE_GUARD).hexdigest()
    if case in ("sweep_focus", "sweep_profile") or affinity:
        for phase in ("start", "end"):
            replacements[f"cpu_{phase}=$(grep '^cpu[01] ' /proc/stat)"] = f"cpu_{phase}=$(cat {phase})"
    for original, fake in replacements.items():
        assert original in script
        script = script.replace(original, fake)
    assert "libiio.so.0" not in script and '"ssh"' not in script
    run = subprocess.run(["sh"], cwd=tmp_path, input=script, env=dict(os.environ, CASE=case),
                         timeout=120, capture_output=True, text=True)
    success = case in ("baseline", "check", "go7", "baseline7", "sweep", "sweep_focus",
                       "sweep_profile", "sweep_affinity", "sweep_long", "sweep_buffers", "sweep_buffers_diag", "sweep_buffers_final")
    assert (run.returncode == 0) == success, (run.stdout, run.stderr)
    events = (tmp_path / "events").read_text().splitlines()
    folder, = tmp_path.glob("pluto-iio-*")
    if sweep:
        assert clock.read_text().strip() == "2000000"
        if case == "sweep_changed":
            assert not events and not (folder / "before.txt").exists()
            return
        assert "in_voltage_sampling_frequency=2000000" in (folder / "before.txt").read_text()
        if affinity:
            assert not list(tmp_path.glob("oviyan-affinity.*"))
            assert (folder / "comparison.csv").exists() == (case == "sweep_affinity")
            if case == "sweep_buffers_final":
                with (folder / "results.csv").open() as f:
                    rows = list(csv.DictReader(f))
                assert len(rows) == 11
                assert [r["policy"] for r in rows] == ["auto" if i in (1,7,10) else "cpu1" for i in range(1,12)]
                assert [int(r["buffer_samples"])//1024 for r in rows] == [256,256,512,128,256,512,256,128,512,256,256]
                assert all(60 <= float(r["seconds"]) < 60.06 and r["restored_mask"]=="0-1"
                           and r["requested_hz"]=="10000000" and r["Timeouts"]=="0" for r in rows)
                assert (tmp_path / rx / "buffer/length").read_text().strip()=="262144"
                assert (tmp_path / rx / "buffer/watermark").read_text().strip()=="1"
                assert "MaxRefill_ms" in run.stdout
                return
            if case == "sweep_buffers_diag":
                with (folder/"results.csv").open() as f:
                    rows = list(csv.DictReader(f))
                assert [r["Timeouts"] for r in rows] == ["1","0","0"]
                assert rows[0]["Retrans"] == "1" and rows[0]["Probes"] == "0"
                assert all(r["stalls_150ms"] == "1" for r in rows)
                assert "MaxRefill_ms" in run.stdout
                return
            if buffers:
                assert "rx_length=262144" in (folder / "before.txt").read_text()
                actual = (tmp_path / rx / "buffer/length").read_text().strip()
                if case == "sweep_buffers_drift":
                    assert actual == "99999" and "RESTORE NOT VERIFIED" in run.stderr
                else:
                    assert actual == "262144"
                    if case != "sweep_buffers_short":
                        assert (tmp_path / rx / "buffer/watermark").read_text().strip() == "1"
                if not success:
                    assert events == ["open 4", "close"]
                    assert not (folder / "results.csv").exists()
                    return
            if case == "sweep_long_fail":
                assert "Worker guard failed" in run.stderr
                assert events == ["open 4", "close"]
            if case in ("sweep_no_worker", "sweep_long_fail"):
                assert not (folder / "results.csv").exists()
                return
            with (folder / "results.csv").open() as f:
                rows = list(csv.DictReader(f))
            if buffers:
                assert ">=150ms" in run.stdout
                assert [int(r["buffer_samples"])//1024 for r in rows] == [128,256,64,512,512,64,256,128]
                for r in rows:
                    assert r["policy"] == "cpu1" and r["restored_mask"] == "0-1"
                    assert r["requested_hz"] == "10000000" and r["receivers"] == "2"
                    assert 30 <= float(r["seconds"]) < 30.053
                    assert float(r["payload_MB_s"]) == pytest.approx(80)
                    assert float(r["p99_interval_ms"]) == pytest.approx(int(r["buffer_samples"])/10000)
                    assert r["stalls_150ms"] == "0"
                return
            if case == "sweep_long":
                targets = [9, 10, 11, 12.5, 12.5, 11, 10, 9]
                assert [int(r["requested_hz"])/1e6 for r in rows] == targets
                for r, target in zip(rows, targets):
                    assert r["policy"] == "cpu1" and r["restored_mask"] == "0-1"
                    assert 30 <= float(r["seconds"]) < 30.04
                    assert float(r["msps_per_rx"]) == pytest.approx(target)
                    assert float(r["p99_interval_ms"]) == pytest.approx(262.144/target)
                    assert int(r["timed_bytes"]) == int(r["timed_samples_per_rx"]) * 8
                return
            if case == "sweep_bad_restore":
                assert len(rows) == 1 and "restoration unverified" in run.stderr
                return
            assert [r["policy"] for r in rows] == ["auto","cpu1","cpu1","auto","cpu1","auto","auto","cpu1"]
            assert all(r["restored_mask"] == "0-1" for r in rows)
            with (folder / "comparison.csv").open() as f:
                summary = list(csv.DictReader(f))
            assert [float(r["pct_vs_auto"]) for r in summary] == pytest.approx([0,25,0,25])
            return
        if case in ("sweep_short", "sweep_reject", "sweep_eof"):
            assert not (folder / "results.csv").exists()
            if case == "sweep_short":
                assert events == ["open 4", "close"]
            if case == "sweep_reject":
                assert "Original settings verified" in run.stderr
            return
        with (folder / "results.csv").open() as f:
            rows = list(csv.DictReader(f))
        expected = [(hz, rx) for hz in (4, 6, 8, 10, 12.5) for rx in (2, 1)]
        if case == "sweep_profile":
            expected = [(9, 2)] * 3
            assert run.stdout.count("63/0 126/0 555:63@0>1") == 3
        if case == "sweep_focus":
            expected = [(hz, 2) for hz in (8, 9, 10, 9, 10, 8, 10, 8, 9)]
            assert all((r["cpu0"], r["cpu1"]) == ("25.0","75.0") for r in rows)
            assert all(r["over_150pct"] == "0" for r in rows)
        if case == "sweep_busy":
            expected = expected[:1]
        assert [(float(r["requested_hz"])/1e6, int(r["receivers"])) for r in rows] == expected
        assert run.stdout.count("Verified original 2 MSPS") == len(rows)
        for r, (hz, count) in zip(rows, expected):
            assert float(r["payload_MB_s"]) == pytest.approx(hz * count * 4)
        return
    if case in ("check", "mixed"):
        assert not events and not (folder / "results.csv").exists()
        if case == "mixed":
            assert "No capture" in run.stdout
        return
    with (folder / "results.csv").open() as f:
        rows = list(csv.DictReader(f))
    expected = {"go7": [2], "baseline": [1, 2, 2, 1], "baseline7": [1, 2, 2, 1]}.get(case, [1])
    assert [int(r["receivers"]) for r in rows] == expected
    attempts = [2 * rx for rx in expected] + ([4] if case == "short" else [])
    assert events == [event for lanes in attempts for event in (f"open {lanes}", "close")]
    for r in rows:
        receivers = int(r["receivers"])
        samples = (7 if case == "go7" else 39) * 262144
        assert int(r["rf_bandwidth_hz"]) == (7000000 if case in ("go7", "baseline7", "bw_drift") else 1920000)
        assert int(r["timed_samples_per_rx"]) == samples
        assert int(r["timed_bytes"]) == samples * receivers * 4
        assert float(r["msps_per_rx"]) == pytest.approx(2)
        assert float(r["payload_MB_s"]) == pytest.approx(8 * receivers)
