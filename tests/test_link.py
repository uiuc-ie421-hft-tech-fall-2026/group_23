"""Tests for the shared interfaces (I1-I3) and stream A's sender/receiver."""

import json
import socket
import threading

import numpy as np
import pytest

from pluto_channelizer import receiver, runcfg, sender, sigmf_io, synth
from pluto_channelizer.wire import (HEADER_SIZE, Header, PacketError, SampleFormat, decode_packet,
                                    encode_packet, max_samples, pack_ci12, unpack_ci12)

RUN = runcfg.make_run(7, 98_100_000, [99_100_000, 97_100_000])


# ---- I3 wire format ----

def test_header_is_24_bytes_and_aligned():
    assert HEADER_SIZE == 24
    h = Header(rx_id=1, channel_id=123, run_id=7, seq=0x01020304, first_sample_index=2**40 + 5,
               num_samples=4, sample_format=SampleFormat.CI12, flags=1)
    b = h.pack()
    assert b[:4] == bytes([1, 2, 1, 1])
    assert int.from_bytes(b[4:6], "little") == 123
    assert int.from_bytes(b[6:8], "little") == 4
    assert int.from_bytes(b[8:12], "little") == 7
    assert int.from_bytes(b[12:16], "little") == 0x01020304
    assert int.from_bytes(b[16:24], "little") == 2**40 + 5


def test_ci12_bit_layout():
    # I = 0x123, Q = -1: word 0xFFF123 -> bytes 23 F1 FF
    assert pack_ci12(np.array([[0x123, -1]])) == bytes([0x23, 0xF1, 0xFF])
    edge = np.array([[-2048, 2047], [2047, -2048], [0, 0], [-1, 1]], np.int16)
    assert np.array_equal(unpack_ci12(pack_ci12(edge)), edge)
    with pytest.raises(ValueError):
        pack_ci12(np.array([[2048, 0]]))


@pytest.mark.parametrize("fmt,lim", [(SampleFormat.CI16, 32767), (SampleFormat.CI8, 127), (SampleFormat.CI12, 2047)])
def test_roundtrip(fmt, lim):
    rng = np.random.default_rng(0)
    iq = rng.integers(-lim - 1, lim + 1, (256, 2)).astype(np.int16)
    h = Header(0, 5, 7, 9, 2304, 256, fmt)
    dg = encode_packet(h, iq)
    assert len(dg) == HEADER_SIZE + 256 * fmt.bytes_per_sample
    h2, iq2 = decode_packet(dg)
    assert h2 == h and np.array_equal(iq2, iq)


def test_malformed():
    dg = encode_packet(Header(0, 5, 7, 0, 0, 4), np.zeros((4, 2)))
    for bad, reason in [(dg[:10], "short"), (dg[:-1], "bad_length"),
                        (bytes([2]) + dg[1:], "bad_version"), (dg[:1] + bytes([9]) + dg[2:], "bad_format")]:
        with pytest.raises(PacketError) as e:
            decode_packet(bad)
        assert e.value.reason == reason


def test_mtu_limits():
    assert max_samples(SampleFormat.CI16) == 362
    assert max_samples(SampleFormat.CI12) % 4 == 0
    assert 28 + HEADER_SIZE + 256 * 4 <= 1500


# ---- I2 run.json ----

def test_run_matches_interface_example():
    assert [c["channel_id"] for c in RUN["selected_channels"]] == [5, 123]
    assert RUN["output_sample_rate_hz"] == 400_000
    assert runcfg.validate(RUN) == []


@pytest.mark.parametrize("mutate", [
    lambda r: r["selected_channels"][0].update(center_frequency_hz=99_000_000),
    lambda r: r.update(output_sample_rate_hz=200_000),
    lambda r: r["selected_channels"].append({"channel_id": 5, "center_frequency_hz": 99_100_000}),
    lambda r: r["selected_channels"].append({"channel_id": 64, "center_frequency_hz": 110_900_000}),
    lambda r: r.update(num_bins=128.0),
])
def test_run_rejects(mutate):
    r = json.loads(json.dumps(RUN))
    mutate(r)
    with pytest.raises(ValueError):
        runcfg.validate(r)


def test_off_grid_station():
    with pytest.raises(ValueError):
        runcfg.make_run(1, 98_000_000, [99_100_000])  # even-tenth LO: no bin on 99.1


# ---- I1 SigMF ----

@pytest.mark.parametrize("dt", ["ci16_le", "ci8"])
def test_sigmf_gap_roundtrip(tmp_path, dt):
    g = sigmf_io.global_meta(datatype=dt, sample_rate=400_000, run=RUN, rx_id=1, channel_id=5,
                             sample_bits=12, device={"board": "test"}, recorder="test")
    a = np.arange(200, dtype=np.int16).reshape(100, 2) % 100
    with sigmf_io.Writer(tmp_path / "s", g, 99.1e6) as w:
        w.write(a[:40], 0)
        w.write(a[40:], 50)          # 10 samples lost
    meta = json.loads((tmp_path / "s.sigmf-meta").read_text())
    assert [(c["core:sample_start"], c["core:global_index"]) for c in meta["captures"]] == [(0, 0), (40, 50)]
    assert meta["global"]["plutoch:run"]["run_id"] == 7
    rec = sigmf_io.read(tmp_path / "s")
    assert rec.gaps == [(40, 10)] and len(rec.samples) == 110
    assert np.all(rec.samples[40:50] == 0)
    assert rec.samples[50] == a[40, 0] + 1j * a[40, 1]
    with pytest.raises(ValueError):
        with sigmf_io.Writer(tmp_path / "t", g, 0) as w:
            w.write(a[:10], 20)
            w.write(a[:10], 25)      # overlaps


# ---- A1 synthetic scenes ----

def test_wideband_station_lands_at_its_offset():
    st = synth.Station(99_100_000, audio_hz=(1000.0,), deviation_hz=5e3)
    sc = synth.Scene([st], synth.Receiver(0, noise_dbfs=-80), 25.6e6, 98.1e6)
    x = sc.next(1 << 16)
    f = np.fft.fftfreq(len(x), 1 / 25.6e6)
    assert abs(f[np.argmax(np.abs(np.fft.fft(x)))] - 1e6) < 10e3
    # blocks join seamlessly
    sc2 = synth.Scene([st], synth.Receiver(0, noise_dbfs=-200), 25.6e6, 98.1e6)
    whole = sc2.next(2000)
    sc3 = synth.Scene([st], synth.Receiver(0, noise_dbfs=-200), 25.6e6, 98.1e6)
    assert np.allclose(np.concatenate([sc3.next(700), sc3.next(1300)]), whole, atol=1e-6)


def test_surveillance_echo_delay():
    st = [synth.Station(99_100_000)]
    rxs = synth.default_receivers(RUN, synth.Echo(delay_s=40e-6, doppler_hz=0.0, level_db=0.0))
    fs = 400_000
    ref = synth.Scene(st, rxs[0], fs, 99.1e6).next(1 << 14)
    surv = synth.Scene(st, rxs[1], fs, 99.1e6).next(1 << 14)
    xc = np.fft.ifft(np.fft.fft(surv) * np.conj(np.fft.fft(ref)))
    lags = np.abs(xc[1:100])                     # skip the zero-lag direct path
    assert np.argmax(lags) + 1 == round(40e-6 * fs)


def test_write_recordings(tmp_path):
    paths = synth.write_recordings(tmp_path, RUN, [synth.Station(99_100_000)], synth.default_receivers(RUN),
                                   seconds=0.01, wideband=False, channels=True)
    assert sorted(p.name for p in paths) == sorted(
        f"run7_rx{r}_ch{c}.sigmf-meta" for r in (0, 1) for c in (5, 123))
    rec = sigmf_io.read(paths[0])
    assert len(rec.samples) == 4000 and rec.meta["global"]["plutoch:device"]["board"] == "synthetic"
    assert np.abs(rec.samples).max() <= 2048


# ---- A2 receiver ----

def test_receiver_counts_loss_and_reordering():
    pk = [dg for _, h, _, dg in sender.packets(RUN, 0.01, drop={(1, 5, 3)}) if dg is not None]
    r = receiver.Receiver(RUN)
    for dg in pk:
        r.feed(dg)
    r.feed(pk[0])                      # duplicate
    r.feed(b"junk")
    rep = r.report()
    s = {(x["rx_id"], x["channel_id"]): x for x in rep["streams"]}
    assert rep["lost_packets"] == 1 and rep["lost_samples"] == 256
    assert s[1, 5]["losses"] == [{"seq_first": 3, "packets": 1, "index_first": 768, "samples": 256}]
    assert s[0, 5]["late_or_dup"] == 1 and rep["malformed"] == {"short": 1}


def test_replay_pool_keeps_accounting():
    full = list(sender.packets(RUN, 0.01, pool=None))
    pooled = list(sender.packets(RUN, 0.01, pool=2))
    assert [h for _, h, _, _ in pooled] == [h for _, h, _, _ in full]
    assert all(a[3] == b[3] for a, b in zip(full[:8], pooled[:8]))  # first pool packets are fresh
    r = receiver.Receiver(RUN)
    for *_, dg in pooled:
        r.feed(dg)
    assert r.report()["lost_packets"] == 0 and r.report()["malformed"] == {}


def test_seq_wraps():
    r = receiver.Receiver(RUN)
    z = np.zeros((4, 2))
    for i, seq in enumerate([2**32 - 2, 2**32 - 1, 0, 1]):
        r.feed(encode_packet(Header(0, 5, 7, seq, 4 * i, 4), z))
    assert r.report()["lost_packets"] == 0 and r.report()["streams"][0]["packets"] == 4


@pytest.mark.parametrize("fmt", [SampleFormat.CI16, SampleFormat.CI12, SampleFormat.CI8])
def test_team_handoff_over_udp(tmp_path, fmt):
    """docs/interfaces.md first team test: two RX, one packet dropped from rx 1."""
    sock = receiver.open_socket("127.0.0.1", 0)
    port = sock.getsockname()[1]
    rx = receiver.Receiver(RUN, tmp_path)
    result = {}
    t = threading.Thread(target=lambda: result.update(receiver.serve(sock, rx, seconds=10, idle_timeout=0.5)))
    t.start()
    sent = list(sender.packets(RUN, 0.02, fmt=fmt, drop={(1, 5, 3)}))
    out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    for _, _, _, dg in sent:
        if dg is not None:
            out.sendto(dg, ("127.0.0.1", port))
    t.join()
    sock.close()

    assert result["lost_packets"] == 1 and result["malformed"] == {}
    rec = sigmf_io.read(tmp_path / "run7_rx1_ch5")
    assert rec.gaps == [(768, 256)]
    assert np.all(rec.samples[768:1024] == 0)
    want = np.concatenate([iq for _, h, iq, _ in sent if (h.rx_id, h.channel_id) == (1, 5)])
    got = np.stack([rec.samples.real, rec.samples.imag], -1)
    keep = np.r_[0:768, 1024:len(want)]
    assert np.array_equal(got[keep], want[keep])
    assert sigmf_io.read(tmp_path / "run7_rx0_ch5").gaps == []
