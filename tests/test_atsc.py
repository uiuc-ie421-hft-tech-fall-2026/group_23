import numpy as np
import pytest

from pluto_channelizer import atsc, bistatic

FS = 8e6
PILOT = -2.69e6          # RF 23 captured at 527 MHz


def ser(dec, sym):
    for off in range(0, 3 * atsc.SEG):
        L = min(len(dec), len(sym) - off)
        e = np.mean(dec[:L] != sym[off:off + L])
        if e < 0.3:
            return e
    return 1.0


def test_pilot_frequency():
    assert atsc.pilot_frequency(23) == pytest.approx(524.309e6, abs=1e3)
    assert atsc.pilot_frequency(14) == pytest.approx(470.309e6, abs=1e3)


def test_find_pilot():
    x, _ = atsc.channel_capture(300, FS, PILOT + 1234.0, snr_db=25)
    assert atsc.find_pilot(x, FS, PILOT) == pytest.approx(PILOT + 1234.0, abs=5)


def test_demodulate_clean_with_clock_offset():
    x, sym = atsc.channel_capture(400, FS, PILOT, snr_db=30, clock_ppm=3.0)
    _, dec, info = atsc.demodulate(x, FS, atsc.find_pilot(x, FS, PILOT))
    assert info["clock_ppm"] == pytest.approx(3.0, abs=0.2)
    assert ser(dec, sym) < 1e-4


def test_reconstruction_cancels_direct_path():
    x, sym = atsc.channel_capture(400, FS, PILOT, snr_db=30)
    y, _ = atsc.channel_capture(400, FS, PILOT, snr_db=300)
    clean, info = atsc.reconstruct(x, FS, atsc.find_pilot(x, FS, PILOT))
    assert info["coherence"] > 0.99
    s = slice(len(x) // 2, len(x) // 2 + 50_000)
    res = bistatic.eca(np.roll(clean, -16)[s], y[s], taps=40)
    assert 10 * np.log10(np.mean(abs(y[s]) ** 2) / np.mean(abs(res) ** 2)) > 30


def _ofdm(n_out, fs, nfft=8192, cp=1024, seed=0):
    rng = np.random.default_rng(seed)
    used = int(nfft * 0.84)
    sym = []
    while sum(len(s) for s in sym) * fs / atsc.OFDM_FS < n_out + 1000:
        X = np.zeros(nfft, complex)
        k = np.r_[1:used // 2 + 1, nfft - used // 2:nfft]
        X[k] = (rng.choice([-1, 1], len(k)) + 1j * rng.choice([-1, 1], len(k)))
        t = np.fft.ifft(X)
        sym.append(np.r_[t[-cp:], t])
    from scipy import signal
    y = signal.resample_poly(np.concatenate(sym), 125, 108)        # 6.912 -> 8 MS/s
    return y[:n_out]


def test_standard_signature_tells_vsb_from_ofdm():
    from scipy import signal
    x, _ = atsc.channel_capture(1500, FS, PILOT, snr_db=20)
    part = signal.resample_poly(x, 3, 10)                           # 2.4 MS/s, like the first capture
    v = atsc.standard_signature(part, 2.4e6)
    assert v["verdict"].startswith("ATSC 1.0"), v
    o = _ofdm(len(x), FS)
    o += 0.1 * np.std(o) * (np.random.default_rng(1).normal(size=len(o)))
    w = atsc.standard_signature(signal.resample_poly(o, 3, 10), 2.4e6)
    assert w["verdict"].startswith("ATSC 3.0"), w
    assert atsc.tone_prominence(x, FS, PILOT) > 15 and atsc.tone_prominence(o, FS, PILOT) < 15   # noise max over +-5 kHz ~ 10 dB
    # full channel in view: the pilot tone must be notched or it masks the sync statistic
    full = atsc.standard_signature(x, FS, tones_hz=(atsc.find_pilot(x, FS, PILOT),))
    assert full["verdict"].startswith("ATSC 1.0"), full


def test_channel_filter_removes_neighbour():
    x, _ = atsc.channel_capture(200, FS, PILOT, snr_db=300)
    t = np.arange(len(x)) / FS
    tone = 3.0 * np.exp(2j * np.pi * 3.6e6 * t)                    # inside RF 24, outside RF 23
    y = atsc.channel_filter(x + tone, FS, PILOT)
    resid = y - atsc.channel_filter(x, FS, PILOT)
    assert np.mean(abs(resid) ** 2) < 1e-4 * np.mean(abs(tone) ** 2)


def test_field_sync_pn511_matches_standard_head():
    # A/53 Table 4.2 / GNU Radio atsc_pnXXX: PN511 begins 0000 0001 0111 1111 1100 1010
    bits = (atsc.PN511[:24] > 0).astype(int)
    assert "".join(map(str, bits)) == "000000010111111111001010"
    assert len(atsc.PN511) == 511 and abs(atsc.PN511.sum()) == 5   # m-sequence: 256 ones, 255 zeros


def test_adaptive_equalizer_tracks_fading_echo():
    fs = 8e6
    ech = ((0.3e-6, 3, 0.6), (2e-6, -2, 0.4), (8e-6, 1, 0.25))     # strong, slowly fading multipath
    x, sym = atsc.channel_capture(1000, fs, -2.69e6, snr_db=25, echoes=ech, clock_ppm=1.0)
    pil = atsc.find_pilot(x, fs, -2.69e6)
    _, dec, info = atsc.demodulate_adaptive(x, fs, pil)
    assert info["field_sync_contrast"] > 20
    assert info["decided_fraction"] > 0.8
    idx = np.flatnonzero(info["decided"])
    idx = idx[idx < len(sym) - 3 * atsc.SEG]
    sers = [np.mean(dec[idx] != sym[o + idx]) for o in range(36 * atsc.SEG, 38 * atsc.SEG)]  # symbol 0 = first field sync
    assert min(sers) < 0.01
