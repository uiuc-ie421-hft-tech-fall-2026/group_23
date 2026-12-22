"""Is anything connected to RX1/RX2? Tune a few busy bands and compare.

With an antenna, the level (rms) changes a lot from band to band: TV and LTE
fill the 2.4 MHz window and sit well above the noise. Narrow carriers give a
high spectral peak-to-median ratio. An open or terminated input reads the
same noise floor on every band, with peak/median about 11 dB. The radio's original LO, rate, bandwidth and
gain settings are restored at the end.

    uv run python scripts/antenna_check.py --uri ip:10.30.200.47
"""

import argparse

import numpy as np

BANDS = [  # (MHz, what should be there in Chicago)
    (527.0, "WCIU-TV ATSC, 1000 kW, Willis"),
    (503.0, "WGN-TV ATSC, 645 kW, Willis"),
    (739.0, "LTE band 12/17 downlink"),
    (1960.0, "PCS LTE downlink"),
    (1090.0, "ADS-B (bursty; may look quiet)"),
]


def measure(x: np.ndarray) -> tuple[float, float]:
    """(rms dBFS, spectrum peak-to-median dB) for 12-bit samples."""
    p = np.mean(np.abs(x) ** 2)
    rms = 10 * np.log10(max(p, 1e-12) / (2 * 2048.0 ** 2))
    w = np.hanning(len(x))
    s = np.abs(np.fft.fft((x - x.mean()) * w)) ** 2
    s = np.fft.fftshift(s)[len(s) // 20: -len(s) // 20]      # skip band edges
    return rms, 10 * np.log10(s.max() / np.median(s))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--uri", default="ip:10.30.200.47")
    ap.add_argument("--gain", type=float, default=40.0)
    a = ap.parse_args()
    import adi

    sdr = adi.ad9361(uri=a.uri)
    keep = {k: getattr(sdr, k) for k in ("rx_lo", "sample_rate", "rx_rf_bandwidth", "gain_control_mode_chan0",
                                          "gain_control_mode_chan1", "rx_hardwaregain_chan0",
                                          "rx_hardwaregain_chan1", "rx_enabled_channels", "rx_buffer_size")}
    try:
        sdr.sample_rate = 2_400_000
        sdr.rx_rf_bandwidth = 2_000_000
        sdr.rx_enabled_channels = [0, 1]
        sdr.rx_buffer_size = 1 << 16
        for ch in (0, 1):
            setattr(sdr, f"gain_control_mode_chan{ch}", "manual")
            setattr(sdr, f"rx_hardwaregain_chan{ch}", a.gain)
        print(f"gain {a.gain} dB on both. Antenna: rms varies by >10 dB across bands, or peak/median > ~25 dB.")
        print("Nothing connected: same rms on every band and peak/median ~11 dB.")
        print(f"{'MHz':>7}  {'RX1 rms':>8} {'RX1 pk/med':>10}  {'RX2 rms':>8} {'RX2 pk/med':>10}  band")
        for mhz, what in BANDS:
            sdr.rx_lo = int(mhz * 1e6)
            for _ in range(3):
                sdr.rx()                  # let the LO settle and flush old buffers
            r1, r2 = (measure(np.asarray(d)) for d in sdr.rx())
            print(f"{mhz:7.1f}  {r1[0]:7.1f}  {r1[1]:9.1f}   {r2[0]:7.1f}  {r2[1]:9.1f}   {what}")
    finally:
        for k in ("sample_rate", "rx_rf_bandwidth", "rx_lo", "rx_enabled_channels", "rx_buffer_size",
                  "gain_control_mode_chan0", "gain_control_mode_chan1"):
            try:
                setattr(sdr, k, keep[k])
            except Exception as e:            # noqa: BLE001
                print(f"could not restore {k}: {e}")
        for ch in (0, 1):
            if keep[f"gain_control_mode_chan{ch}"] == "manual":
                setattr(sdr, f"rx_hardwaregain_chan{ch}", keep[f"rx_hardwaregain_chan{ch}"])
        print("restored original settings:", {k: keep[k] for k in ("rx_lo", "sample_rate")})


if __name__ == "__main__":
    main()
