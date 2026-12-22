"""Demo: passive radar on a simulated FM station. Makes demo_radar.png.

    uv run --with matplotlib python scripts/demo_radar.py

The receiver hears the FM tower directly (very loud), building echoes (clutter), and a faint
echo off a moving aircraft. Left: cross-ambiguity before clutter removal, where the target is
buried. Right: after ECA removes the direct path and clutter, the aircraft stands out.
"""

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from pluto_channelizer import bistatic, fm

fs, n = 250e3, 250_000                       # 1 s of FM at 250 kS/s
rng = np.random.default_rng(1)
ref = fm.modulate(fm.synth_mpx(n, fs), fs)   # what the tower sends
t = np.arange(n) / fs
delay = lambda x, k: np.concatenate([np.zeros(k, complex), x[:-k]]) if k else x
target_delay, target_doppler = 20, -120.0    # 80 us (~24 km extra path), approaching aircraft
surv = (ref                                                   # direct path, loudest
        + 0.3 * delay(ref, 2) + 0.1 * delay(ref, 5)           # buildings (no Doppler)
        + 10 ** (-45 / 20) * delay(ref, target_delay) * np.exp(2j * np.pi * target_doppler * t)
        + 10 ** (-30 / 20) * (rng.normal(size=n) + 1j * rng.normal(size=n)) / np.sqrt(2))

before = bistatic.caf(ref, surv, fs, max_delay=40, max_doppler_hz=300)
clean = bistatic.eca(ref, surv, taps=8)
after = bistatic.caf(ref, clean, fs, max_delay=40, max_doppler_hz=300)
hits = bistatic.detections(after)

fig, ax = plt.subplots(1, 2, figsize=(13, 5))
for a, c, title in ((ax[0], before, "Before: direct signal swamps everything"),
                    (ax[1], after, "After clutter removal (ECA): aircraft visible")):
    db = c.db() - c.db().max()
    im = a.imshow(db, aspect="auto", origin="lower", vmin=-40, vmax=0, cmap="viridis",
                  extent=[c.doppler_hz[0], c.doppler_hz[-1], c.delays_s[0] * 1e6, c.delays_s[-1] * 1e6])
    a.set_xlabel("Doppler (Hz): how fast the echo path is changing")
    a.set_ylabel("Extra delay (us): how much longer the echo path is")
    a.set_title(title)
    fig.colorbar(im, ax=a, label="dB")
if hits:
    h = hits[0]
    ax[1].annotate("aircraft", (h["doppler_hz"], h["delay_us"]), xytext=(h["doppler_hz"] + 60, h["delay_us"] + 30),
                   color="w", arrowprops=dict(color="w", arrowstyle="->"))
    print(f"detected: delay {h['delay_us']:.1f} us ({h['bistatic_range_km']:.1f} km extra path), "
          f"Doppler {h['doppler_hz']:+.1f} Hz  (planted: {target_delay / fs * 1e6:.0f} us, {target_doppler:+.0f} Hz)")
fig.suptitle("Passive bistatic radar with an FM station (simulated; target echo 45 dB below the direct signal)")
fig.tight_layout()
fig.savefig("demo_radar.png", dpi=110)
print("wrote demo_radar.png")
