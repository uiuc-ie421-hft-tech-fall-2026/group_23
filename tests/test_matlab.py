"""Cross-check the MATLAB C3 code against the Python reference (skipped without MATLAB)."""

import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from pluto_channelizer import bistatic, runcfg, sigmf_io, synth

MATLAB = shutil.which("matlab")
pytestmark = pytest.mark.skipif(MATLAB is None, reason="matlab not on PATH")
ROOT = Path(__file__).resolve().parents[1]


def run_matlab(cmd: str, log: Path) -> str:
    # Output goes to a file, not a pipe: MATLAB's ServiceHost daemon inherits the
    # pipe and keeps it open after MATLAB exits, so reading a pipe never sees EOF.
    with open(log, "w") as f:
        p = subprocess.Popen([MATLAB, "-batch", f"addpath('{ROOT / 'matlab' / 'bistatic'}'); {cmd}"],
                             stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT)
        code = p.wait(timeout=300)
    text = log.read_text()
    assert code == 0, text
    return text


def test_matlab_matches_python_reference(tmp_path):
    run = runcfg.make_run(7, 98_100_000, [99_100_000])
    st = [synth.Station.noise_like(99_100_000)]
    rxs = synth.default_receivers(run, synth.Echo(62.5e-6, -180.0, -40.0))
    synth.write_recordings(tmp_path, run, st, rxs, 0.2, wideband=False, channels=True)
    # punch a gap into the surveillance file so the readers' zero-fill is compared too
    base = tmp_path / "run7_rx1_ch5"
    rec = sigmf_io.read(base)
    g = dict(rec.meta["global"])
    iq = np.stack([rec.samples.real, rec.samples.imag], -1)
    with sigmf_io.Writer(tmp_path / "gap_rx1", g, 99_100_000) as w:
        w.write(iq[:30_000], 0)
        w.write(iq[30_256:], 30_256)

    ref, surv, fs, _ = bistatic.load_pair(tmp_path / "run7_rx0_ch5", tmp_path / "gap_rx1")
    clean = bistatic.eca(ref, surv, 16, batch=20_000)
    c = bistatic.caf(ref, clean, fs, 40, 400)

    out = tmp_path / "P.bin"
    text = run_matlab(f"compare_with_python('{tmp_path / 'run7_rx0_ch5'}', '{tmp_path / 'gap_rx1'}', "
                      f"'{out}', 40, 400, 16, 20000)", tmp_path / "matlab.log")
    rows, cols, tau, fd = next(l for l in text.splitlines() if l.startswith("RESULT")).split()[1:]
    P = np.fromfile(out, np.float64).reshape(int(cols), int(rows)).T
    assert P.shape == c.power.shape
    assert np.allclose(P, c.power, rtol=1e-6, atol=1e-9 * c.power.max())
    assert float(tau) == pytest.approx(c.peak()[0]) and float(fd) == pytest.approx(c.peak()[1])
    assert c.peak()[0] == pytest.approx(62.5e-6, abs=0.5 / fs)
