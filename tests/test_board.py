"""Host harness checks and optional test using Analog Devices' native emulator."""

import json
import os
from pathlib import Path
import shutil
import socket
import subprocess

import numpy as np
import pytest

from pluto_channelizer.capture import capture
from pluto_channelizer.config import Run, recording
from pluto_channelizer.sigmf_io import stem, read_iq

BOARD = Path(__file__).parents[1] / "board"


def test_scripts(tmp_path):
    for script in BOARD.glob("*.sh"):
        subprocess.run(["sh", "-n", script], check=True)
    env = dict(os.environ, PATH=str(tmp_path) + os.pathsep + os.environ["PATH"])
    for name in ["iperf3", "pluto-capture"]:
        command = tmp_path / name
        command.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        command.chmod(0o755)
    net = tmp_path / "net"
    subprocess.run(["sh", BOARD / "benchmark_network.sh", "example", net], env=env, check=True)
    assert "-R" in (net / "board-to-host.json").read_text().splitlines()
    assert "-R" not in (net / "host-to-board.json").read_text().splitlines()
    for mode in ("record", "discard"):
        out = tmp_path / f"{mode} sweep"
        subprocess.run(["sh", BOARD / "benchmark_capture.sh", "ip:example", "1090000000",
                        "8000000", "11", out, mode], check=True,
                       env=dict(env, CHECK_OVERFLOW=str(int(mode == "record"))))
        files = sorted(out.glob("*.json"))
        assert len(files) == 6
        for index, path in enumerate(files):
            args = path.read_text().splitlines()
            assert ("--check-overflow" in args) == (mode == "record")
            assert int(args[args.index("--run-id") + 1]) == index + 11
            assert int(args[args.index("--receivers") + 1]) == index // 3 + 1
            assert int(args[args.index("--samples") + 1]) % int(args[args.index("--buffer-size") + 1]) == 0
            if mode == "record":
                assert args[args.index("--output") + 1] == str(path.with_suffix(""))
            else:
                assert "--discard" in args and "--output" not in args


@pytest.fixture(params=[1, 2])
def emulated_capture(tmp_path, request):
    receivers = request.param
    xml = os.getenv("PLUTO_EMU_XML")
    if not xml:
        pytest.skip("set PLUTO_EMU_XML to libiio's fmcomms2.xml and enable the emu backend")
    import adi

    config = shutil.copyfile(xml, tmp_path / "device.xml")
    index = np.arange(32768) % 2048
    reference = np.column_stack([index, -index, 500 - index, index // 2])[:, :2*receivers]
    reference.astype("<i2").tofile(tmp_path / "cf-ad9361-lpc_buf0.bin")
    dest = tmp_path / "recording"
    with adi.ad9361(uri=f"emu:{config}") as radio:
        capture(radio, dest, run_id=1, frequency=1090000000, rate=8000000,
                samples=2051, buffer_size=1024, receivers=receivers, gain=50)
    return dest, receivers, reference[:2051]


def test_libiio_emulator(emulated_capture):
    dest, receivers, reference = emulated_capture
    for rx in range(receivers):
        iq, meta = read_iq(stem(dest, rx, 0))
        np.testing.assert_array_equal(iq, reference[:, 2*rx:2*rx + 2])
        assert meta["global"]["pluto:receiver"]["gain_db"] == 50
    assert json.loads((dest / "stats.json").read_text())["overflow_intervals"] is None


def test_emulated_recording_over_udp(emulated_capture, tmp_path):
    pytest.importorskip("pluto_channelizer._stream")
    from pluto_channelizer.stream import listen, receive, replay_paths, transmit

    src, receivers, reference = emulated_capture
    run = Run.load(src / "run.json")
    paths, size = replay_paths(run, receivers, src)
    dst = tmp_path / "replayed"
    with listen("127.0.0.1", 0) as sink, socket.socket(type=socket.SOCK_DGRAM) as tx:
        tx.connect(sink.getsockname())
        transmit(tx, run, paths, size, mbps=0)
        with recording(dst, run) as directory:
            stats = receive(sink, run, receivers, directory, expected=size, idle_ms=20)
    assert stats["samples"] == receivers * len(reference)
    for rx in range(receivers):
        iq, _ = read_iq(stem(dst, rx, 0))
        np.testing.assert_array_equal(iq, reference[:, 2*rx:2*rx + 2])
