import numpy as np
import pytest

from pluto_channelizer import bistatic, runcfg, synth

FS = 400_000
RUN = runcfg.make_run(7, 98_100_000, [99_100_000])


def scene(echo, n=100_000, seed=0):
    st = [synth.Station.noise_like(99_100_000, seed=seed)]
    rxs = synth.default_receivers(RUN, echo)
    return (synth.Scene(st, rxs[0], FS, 99.1e6, seed).next(n),
            synth.Scene(st, rxs[1], FS, 99.1e6, seed).next(n))


def test_noise_like_audio_has_flat_ambiguity():
    ref, _ = scene(synth.Echo())
    c = bistatic.caf(ref, ref, FS, 40, 400)
    db = c.db()
    i0, j0 = 0, np.argmin(np.abs(c.doppler_hz))
    # main lobe: ~7 delay samples to -30 dB (137 kHz occupied in 400 kS/s)
    assert db[8:].max() < -28                    # no tone-induced sidelobes beyond it
    assert np.delete(db, np.s_[j0 - 2:j0 + 3], axis=1).max() < -22   # nor off zero Doppler


@pytest.mark.parametrize("delay_us,doppler", [(50.0, 120.0), (102.5, -237.0), (20.0, 40.0)])
def test_eca_then_caf_finds_the_target(delay_us, doppler):
    ref, surv = scene(synth.Echo(delay_us * 1e-6, doppler, -40.0))
    clean = bistatic.eca(ref, surv, 32, batch=20_000)
    # direct path at -20 dB relative to ref is cancelled down to echo + noise
    assert 10 * np.log10(np.mean(abs(surv) ** 2) / np.mean(abs(clean) ** 2)) > 15
    c = bistatic.caf(ref, clean, FS, 60, 400)
    tau, fd, snr = c.peak()
    assert abs(tau - delay_us * 1e-6) <= 0.5 / FS          # nearest delay bin (fractional delays allowed)
    assert abs(fd - doppler) <= 2 * FS / (2 * (FS // 800)) / (len(ref) // (FS // 800))
    assert snr > 30
    hits = bistatic.detections(c)
    assert hits and abs(hits[0]["doppler_hz"] - doppler) < 10


def test_without_eca_direct_path_dominates():
    ref, surv = scene(synth.Echo(50e-6, 120.0, -40.0))
    tau, fd, _ = bistatic.caf(ref, surv, FS, 60, 400).peak()
    assert tau == 0 and fd == 0


def test_load_pair_aligns_by_index(tmp_path):
    rxs = synth.default_receivers(RUN)
    paths = synth.write_recordings(tmp_path, RUN, [synth.Station(99_100_000)], rxs, 0.01, False, True)
    ref, surv, fs, info = bistatic.load_pair(paths[0], paths[1])
    assert fs == FS and len(ref) == len(surv) == 4000 and info["frequency"] == 99_100_000
    with pytest.raises(ValueError):
        other = synth.write_recordings(tmp_path / "o", runcfg.make_run(8, 98_100_000, [99_100_000]),
                                       [synth.Station(99_100_000)], rxs, 0.01, False, True)
        bistatic.load_pair(paths[0], other[1])
