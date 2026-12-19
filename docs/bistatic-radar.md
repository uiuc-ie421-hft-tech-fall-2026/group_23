# Passive bistatic radar

Idea: FM broadcast transmitters on downtown Chicago towers (Willis/Sears,
John Hancock) are the illuminators. One RX channel records the direct
(reference) signal, the other records the surveillance signal containing
reflections off aircraft. Cross-correlating the two over range and Doppler
(the cross-ambiguity function) shows targets.

Why it fits the channelizer: each target FM station needs both its
reference and surveillance streams, about 2 × 200 kHz per station, which
is exactly the narrowband output the PFB produces.

## Plan

1. Work through the MATLAB Radar Toolbox bistatic example:
   <https://www.mathworks.com/help/radar/bistatic-radar.html>
2. Model the Chicago geometry: transmitter positions/power for chosen stations,
   receiver location, O'Hare/Midway approach paths.
3. Record real two-channel captures and run the cross-ambiguity function offline.
4. Validate detections against ADS-B (cheap RTL-SDR at 1090 MHz).

## C3 reference (Python)

`host/pluto_channelizer/bistatic.py` is the reference for C3, tested on
`pluto-synth` output (`tests/test_bistatic.py`), so the MATLAB version has
something to match:

- **ECA:** batched least-squares removal of ref delayed by 0..K-1 samples
  (default K = 32 = 80 µs = 24 km of clutter, batch 50 ms). On the synthetic
  scene it removes the −20 dB direct path down to echo + noise (about 19 dB).
- **CAF:** batches algorithm. For each delay, multiply surv by the
  conjugate of the delayed ref, sum in blocks of D = fs/(2·f_max), Hann
  window, FFT. At 400 kS/s and a 0.5 s CPI: 2.5 µs (750 m) delay bins and
  2 Hz Doppler bins (≈ 6 m/s bistatic range rate at 99 MHz).
- **Detection:** 2-D CA-CFAR, one hit per connected region.

```sh
uv run pluto-synth --out captures/synth --seconds 0.6 --echo-delay-us 80 --echo-doppler-hz -150
uv run --extra plot pluto-caf captures/synth/run1_rx0_ch5.sigmf-meta \
    captures/synth/run1_rx1_ch5.sigmf-meta --plot caf.png
```

This recovers the planted target at 24.0 km, −150 Hz, about 57 dB above
the median cell. Synthetic audio is `Station.noise_like`: 48 random tones
at 0.35 RMS deviation, giving 137 kHz occupied bandwidth. Pure-tone audio
gives periodic CAF sidelobes that real program material doesn't. Even so, a
residual ridge about −25 dB around the target comes from the finite tone
set, and CFAR at 13 dB reports it.

## MATLAB (`matlab/bistatic/`)

- `read_sigmf_stream.m`: reads an I1 recording and zero-fills gaps by
  `core:global_index`, so ref and surv align by index. `info.valid` marks
  the real samples.
- `eca.m`, `caf_batches.m`: the same algorithms as `bistatic.py`.
  `tests/test_matlab.py` runs them through MATLAB on a synthetic pair with
  a 256-sample gap and checks that every CAF cell matches Python to 1e-6
  relative. It is skipped when `matlab` isn't on PATH.
- `c1_toolbox_example.m`: C1. Runs Radar Toolbox's
  `BistaticTransmitterAndReceiverWithTargetExample` headless and prints its
  paths. With a 10 km baseline and a target at 8 km moving at 150 m/s, the
  direct path is 10.0 km (33.4 µs) and the target path is 18.36 km
  (61.24 µs, −240 Hz, 202 dB loss). In a single pulse the echo is below the
  noise, which is the case for CAF integration.

Toolbox pieces worth reusing for C2: `radarScenario`/`platform` for
geometry and trajectories, `bistaticFreeSpacePath` for each path's length,
Doppler and loss, and `bistaticposest` to turn (bistatic range, AoA) into
positions.

MATLAB R2026b on Wayland: the bundled Qt has no Wayland plugin. Run it with
`QT_QPA_PLATFORM=xcb`, or `openExample` and the desktop crash. Batch runs
from Python must send output to a file rather than a pipe, because
MathWorksServiceHost inherits the pipe and holds it open.

## Notes

- Direct-path interference cancellation is the main practical hurdle.
- Range resolution ≈ c / (2·B): about 750 m for a 200 kHz FM signal.
