import numpy as np
import pytest

from pluto_channelizer import adsb


@pytest.mark.parametrize("hexmsg, fields", [
    ("8D4840D6202CC371C32CE0576098", {"callsign": "KLM1023"}),
    ("8D40621D58C382D690C8AC2863A7", {"alt_ft": 38000.0, "odd": 0, "lat_cpr": 93000, "lon_cpr": 51372}),
    ("8D485020994409940838175B284F", {"v_east_kt": -8, "v_north_kt": -159, "vrate_fpm": -832}),
])
def test_known_messages(hexmsg, fields):
    m = adsb.parse(int(hexmsg, 16))
    assert m is not None and m.fields == fields


def test_crc_rejects_bit_error():
    b = int("8D4840D6202CC371C32CE0576098", 16)
    assert adsb.parse(b ^ (1 << 40)) is None


def test_known_global_position():
    # textbook pair: even 8D40621D58C382D690C8AC2863A7, odd 8D40621D58C386435CC412692AD6 -> 52.2572, 3.9194
    e = adsb.parse(int("8D40621D58C382D690C8AC2863A7", 16)).fields
    o = adsb.parse(int("8D40621D58C386435CC412692AD6", 16)).fields
    lat, lon = adsb.cpr_global((e["lat_cpr"], e["lon_cpr"]), (o["lat_cpr"], o["lon_cpr"]), latest_odd=False)
    assert lat == pytest.approx(52.2572, abs=1e-3) and lon == pytest.approx(3.9194, abs=1e-3)


@pytest.mark.parametrize("lat, lon", [(41.97, -87.90), (40.11, -88.23)])
def test_cpr_round_trip(lat, lon):
    for odd in (0, 1):
        y, x = adsb.cpr_encode(lat, lon, odd)
        la, lo = adsb.cpr_local(y, x, odd, 41.88, -87.63)
        assert la == pytest.approx(lat, abs=1e-4) and lo == pytest.approx(lon, abs=1e-4)


def test_demodulate_synthetic_capture():
    fs, icao = 6e6, 0xA1B2C3
    msgs = [(0.0010, adsb.encode_callsign(icao, "UAL123"), 4.0),
            (0.0030, adsb.encode_position(icao, 41.95, -87.80, 4500, 0), 4.0),
            (0.0052, adsb.encode_position(icao, 41.951, -87.801, 4475, 1), 3.5),
            (0.0071, adsb.encode_velocity(icao, -150, -60, -704), 3.5)]
    x = adsb.modulate(msgs, int(0.01 * fs), fs)
    out = adsb.demodulate(x, fs)
    assert [m.tc for m in out] == [4, 11, 11, 19]
    ac = adsb.tracks(out, 41.88, -87.63)[icao]
    assert ac.callsign == "UAL123" and ac.velocity[0][1:] == (-150, -60, -704)
    t, lat, lon, alt = ac.points[-1]
    assert lat == pytest.approx(41.951, abs=1e-4) and lon == pytest.approx(-87.801, abs=1e-4) and alt == 4475
