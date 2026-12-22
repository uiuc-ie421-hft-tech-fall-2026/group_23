"""Find the highest RX gain before overload (strong FM/TV stations can saturate the AD9361).

    uv run python scripts/gain_sweep.py --lo 98 --rate 2.4 [--gains 0 10 20 30 40 50 60 70] [--rx 1]

For each gain it records a short block and prints rms, peak and the noise floor of the
emptiest 10% of the spectrum. Below overload the floor rises dB-for-dB with gain (or stays
put, if the ADC's own noise dominates); intermodulation makes it rise faster, and clipping
shows as peaks near 0 dBFS. Recommends the highest gain that does neither. Restores the
board's settings at exit (it is shared).
"""

import argparse

import numpy as np

from pluto_channelizer import radar_capture as capture


def analyse(x: np.ndarray, nfft: int = 4096) -> dict:
    x = np.asarray(x, np.complex128)
    fsq = 2048.0
    n = len(x) // nfft * nfft
    w = np.hanning(nfft)
    p = np.mean(np.abs(np.fft.fft(x[:n].reshape(-1, nfft) * w, axis=1)) ** 2, 0) / np.sum(w ** 2)
    p_dbfs = 10 * np.log10(p / (2 * fsq ** 2) + 1e-30)
    return {"rms_dbfs": float(10 * np.log10(np.mean(np.abs(x) ** 2) / (2 * fsq ** 2) + 1e-30)),
            "peak_dbfs": float(20 * np.log10(max(np.abs(x.real).max(), np.abs(x.imag).max(), 1e-9) / fsq)),
            "floor_dbfs": float(np.percentile(p_dbfs, 10)),
            "clipped_frac": float(np.mean((np.abs(x.real) >= 2047) | (np.abs(x.imag) >= 2047)))}


def recommend(rows: list[tuple[float, dict]], max_peak_dbfs: float = -3.0, excess_db: float = 3.0) -> float | None:
    """Highest gain with peak below max_peak_dbfs and no floor rise beyond excess_db over the gain step."""
    best = None
    for i, (g, r) in enumerate(rows):
        if r["peak_dbfs"] > max_peak_dbfs or r["clipped_frac"] > 0:
            break
        if i:
            g0, r0 = rows[i - 1]
            if r["floor_dbfs"] - r0["floor_dbfs"] > (g - g0) + excess_db:
                break
        best = g
    return best


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--uri", default="ip:10.30.200.47")
    ap.add_argument("--lo", type=float, required=True, help="MHz")
    ap.add_argument("--rate", type=float, default=2.4, help="MS/s")
    ap.add_argument("--bw", type=float, help="MHz (default 0.8 x rate)")
    ap.add_argument("--rx", choices=["1", "2"], default="2")
    ap.add_argument("--gains", type=float, nargs="+", default=[0, 10, 20, 30, 40, 50, 60, 70])
    ap.add_argument("--buffer", type=int, default=1 << 18)
    a = ap.parse_args()
    import adi
    sdr = adi.ad9361(uri=a.uri)
    snap = capture.snapshot(sdr)
    ch = int(a.rx) - 1
    rows = []
    try:
        capture.configure(sdr, fs=int(a.rate * 1e6), lo=int(a.lo * 1e6), bw=int((a.bw or 0.8 * a.rate) * 1e6),
                          gain=[a.gains[0], a.gains[0]], port="A_BALANCED", buffer=a.buffer, kernel_buffers=4,
                          rxs=(ch,))
        print(f"{'gain':>5} {'rms':>7} {'peak':>7} {'floor':>7} {'clip%':>6}   (dBFS)")
        for g in a.gains:
            setattr(sdr, f"rx_hardwaregain_chan{ch}", g)
            for _ in range(3):                       # flush buffers recorded at the old gain
                sdr.rx()
            r = analyse(sdr.rx())
            rows.append((g, r))
            print(f"{g:5.0f} {r['rms_dbfs']:7.1f} {r['peak_dbfs']:7.1f} {r['floor_dbfs']:7.1f} {100 * r['clipped_frac']:6.3f}")
    finally:
        bad = capture.restore(sdr, snap)
        print("restored radio settings" + (f"; FAILED: {bad}" if bad else ""))
    best = recommend(rows)
    print(f"recommended gain: {best} dB" if best is not None else "overloaded even at the lowest gain")


if __name__ == "__main__":
    main()
