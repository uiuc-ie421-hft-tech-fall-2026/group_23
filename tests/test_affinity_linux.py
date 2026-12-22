"""Exercise real Linux scheduler calls on a disposable process, never on a radio."""
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import time

import pytest

pytestmark = pytest.mark.skipif(not hasattr(os, "sched_getaffinity"), reason="Linux scheduler")
ROOT = Path(__file__).resolve().parents[1]

# Only our fixture child is named iiod. The helper receives its PID directly.
DAEMON = """
import os, sys, threading
def busy():
    print(threading.get_native_id(), flush=True)
    while True:
        pass
print('IDLE',flush=True)
for line in sys.stdin:
    threading.Thread(target=busy,daemon=True).start()
"""


def line(proc):
    assert select.select([proc.stdout], [], [], 5)[0], "fixture handshake timeout"
    return proc.stdout.readline().strip()


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        proc.wait(timeout=5)


@pytest.fixture(scope="module")
def helper(tmp_path_factory):
    if not {0, 1}.issubset(os.sched_getaffinity(0)):
        pytest.skip("requires CPUs 0 and 1 in the local cpuset")
    if os.getenv("PLUTO_TEST_ARM_HELPER"):
        return Path(os.environ["PLUTO_TEST_ARM_HELPER"]).resolve()
    exe = tmp_path_factory.mktemp("native") / "guard"
    subprocess.run(["cc", "-O2", "-std=c11", "-Wall", "-Wextra", "-Werror",
                    ROOT / "board/iio_affinity.c", "-o", exe], check=True)
    return exe


@pytest.mark.parametrize("case", ["auto", "cpu1", "eof", "term", "wrong", "idle",
                                  "prior", "exit", "restricted", "timeout", "heartbeat", "limit", "extended"])
def test_guard(tmp_path, helper, case):
    exe = tmp_path / "iiod"
    shutil.copy2(sys.executable, exe)
    daemon = subprocess.Popen([exe, "-u", "-c", DAEMON], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, bufsize=0)
    guard = None
    try:
        assert line(daemon) == b"IDLE"
        os.sched_setaffinity(daemon.pid, {0, 1})
        if case == "prior":
            daemon.stdin.write(b"go\n")
            previous = int(line(daemon))
        policy = "auto" if case == "auto" else "cpu1"
        guard = subprocess.Popen([helper, str(daemon.pid), policy] + (["60"] if case=="extended" else []), stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, bufsize=0)
        assert line(guard) == b"READY 262144"
        if case == "idle":
            assert guard.wait(timeout=5) != 0
            return
        daemon.stdin.write(b"go\n")
        tid = int(line(daemon))
        if case == "restricted":
            os.sched_setaffinity(tid, {0})
            assert guard.wait(timeout=5) != 0
            assert os.sched_getaffinity(tid) == {0}
            return
        assert line(guard).split()[:3] == [b"ACTIVE", policy.encode(), str(tid).encode()]
        assert os.sched_getaffinity(tid) == ({0, 1} if case == "auto" else {1})
        assert os.sched_getaffinity(daemon.pid) == {0, 1}
        if case == "prior":
            assert os.sched_getaffinity(previous) == {0, 1}
        if case == "eof":
            guard.stdin.close()
        elif case == "term":
            guard.terminate()
        elif case == "extended":
            for _ in range(14):
                time.sleep(4)
                guard.stdin.write(b"K")
                assert line(guard) == b"ALIVE"
                assert os.sched_getaffinity(tid) == {1}
            time.sleep(4)
            guard.stdin.write(b"R")
        elif case in ("heartbeat", "limit"):
            for _ in range(4 if case == "heartbeat" else 8):
                if case == "heartbeat":
                    time.sleep(3.2)  # Total exceeds the original 12-second timeout.
                guard.stdin.write(b"K")
                assert line(guard) == b"ALIVE"
                assert os.sched_getaffinity(tid) == {1}
            guard.stdin.write(b"R" if case == "heartbeat" else b"K")
        elif case != "timeout":
            if case == "exit":
                stop(daemon)
            guard.stdin.write(b"x" if case == "wrong" else b"R")
        status = guard.wait(timeout=16 if case == "timeout" else 5)
        assert (status == 0) == (case in ("auto", "cpu1", "prior", "heartbeat", "extended"))
        if case != "exit":
            assert os.sched_getaffinity(tid) == {0, 1}
    finally:
        if guard is not None:
            stop(guard)
        stop(daemon)
