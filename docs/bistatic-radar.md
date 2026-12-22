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
uv run --extra plot pluto-caf captures/synth/rx0_ch005.sigmf-meta \
    captures/synth/rx1_ch005.sigmf-meta --plot caf.png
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

## C2 geometry model (`pluto-geometry`)

`host/pluto_channelizer/geometry.py` takes a receiver site as a parameter
(we haven't chosen one yet), plus real transmitter sites (Willis, Hancock)
and O'Hare/Midway final-approach tracks (straight in, 3° glide, 75 m/s from
30 km). Along each track it computes:

- bistatic excess range and Doppler;
- echo SNR after the CPI, using ITU-R P.372 urban man-made noise (about
  22 dB above kT0 at 91.5 MHz), 10 m² RCS and a 7 dBi Yagi;
- the direct-path to echo ratio that cancellation must reach.

Its conventions are checked against Radar Toolbox `bistaticFreeSpacePath`
to 1e-5 m and 1e-5 Hz (`tests/test_geometry.py`).

```sh
uv run --extra plot pluto-geometry --rx 41.970,-87.763,210 --station WBEZ --approach ORD-west-flow --plot geom.png
```

Sweep over three **illustrative** sites (placeholders, not proposals), using
WBEZ (5.7 kW, Hancock) and WGCI (3.7 kW, Willis) and O'Hare arrivals in
both flows:

| Site | Baseline | Excess range | Doppler | SNR after 0.5 s | Direct/echo |
|---|---|---|---|---|---|
| near O'Hare (Rosemont) | 22 km | 0–66 km | ±50 Hz | 18–71 dB | 48–100 dB |
| NW side (Jefferson Park) | 14 km | 1–82 km | ±50 Hz | 16–60 dB | 62–105 dB |
| near the Loop (UIC) | 2–4 km | 17–104 km | ±50 Hz | 14–44 dB | 90–126 dB |

What this means:

- **SNR isn't the limit; direct-path interference is.** Even the worst case
  has over 14 dB after integration, but the direct signal is 48–126 dB
  above the echo. The 12-bit ADC gives about 70 dB of instantaneous range,
  so a site far from the towers, with the surveillance antenna's back
  toward them, matters more than being close to the airport. Being close
  to the towers (the Loop) is the worst choice.
- **Final-approach Doppler is small** (±50 Hz) and crosses 0 Hz where the
  track passes the site. Those detections fall into ECA's zero-Doppler
  notch, so keep the notch narrow: a long CPI, and few extra Doppler bins.
- **Excess range reaches about 100 km** for east-flow arrivals. At 400 kS/s
  that is about 135 delay bins; `pluto-caf` now defaults to 120 km.
- Not modelled: terrain/buildings (line of sight), multipath clutter, antenna
  patterns, and real bistatic RCS. Runway positions are approximated from
  the airport reference point.

### Illuminators: FCC data, and ATSC TV as an alternative

`STATIONS` now comes from FCC licence records. They were retrieved
2026-12-19 from the contours API, `geo.fcc.gov/api/contours/entity.json`,
because the legacy `fmq`/`tvq` pages are down for maintenance. Each
station has its ERP, antenna coordinates, radiation-centre height and file
number. Run `pluto-geometry --list-stations` to see them all.

- **FM:** 17 stations. Most are on Willis (41.87892, −87.63561) or Hancock
  (41.89892, −87.62310) at 3.3–8.3 kW. WDRV is on the Aon Center. WPWX
  (92.3, 50 kW) is in Hammond, IN, 30 km south-east, which gives a second,
  very different baseline.
- **ATSC (UHF):** 8 stations using post-repack channels (RF 18–35,
  497–599 MHz). WCIU-TV (RF 23, 527 MHz) runs 1000 kW, and WGN-TV and
  WGBO-DT run about 640 kW. Records still on pre-repack channels (RF 38–51)
  are left out.

The noise model now adds the receiver's noise figure to the urban noise
(F = Fa + Frx − 1, with Frx = 4 dB). At FM, urban noise dominates (22.5 dB).
At UHF, the ITU city curve extrapolates to about 0 dB, so the receiver
dominates (about 4.6 dB).

The results below are for O'Hare west-flow arrivals, with a 0.5 s CPI and
10 m² RCS. The RCS is held the same at UHF for comparison.

| Site | WBEZ (FM) SNR | WCIU-TV (ATSC) SNR | Direct/echo (both) | Range resolution |
|---|---|---|---|---|
| Rosemont | 35–71 dB | 58–96 dB | 48–85 dB | FM 2 km, ATSC 56 m (125 m at 2.4 MS/s) |
| Jefferson Park | 35–60 dB | 60–85 dB | 62–87 dB | |
| UIC | 29–44 dB | 54–67 dB | 90–113 dB | |

- **TV gives about 23 dB more echo SNR** at every site, from roughly 22 dB
  of ERP and about 18 dB lower noise, minus 15 dB of extra path loss at
  5.8× the frequency.
- **TV gives about 35× finer range resolution.** Bandwidth doesn't change
  post-CPI SNR (that is Pr·T/kTF); it only sets resolution.
- **The direct-to-echo ratio is the same**, since it depends only on
  geometry. Site choice still matters just as much.
- **TV is also reachable today.** All of these channels are above the
  board's current 325 MHz LO floor.
- Caveats:
  - 8-VSB has a pilot tone and periodic segment and field syncs. These put
    sidelobes on the ambiguity function. Notch the pilot and check the
    self-ambiguity of a real capture before trusting detections.
  - Doppler is 5.8× larger, about ±290 Hz instead of ±50 Hz, so set
    `pluto-caf --max-doppler` to match.

## C3c: ECA at realistic direct-path levels (`python -m pluto_channelizer.eca_stress`)

Setup: surveillance direct path at −6 dBFS, 12 static reflectors (−20 to
−50 dB, 2.5–64 µs), receiver noise at −75 dBFS, both channels quantized to
12 bits, 0.5 s CPI, ECA with 32 taps (80 µs). Swept over direct/echo ratio,
target Doppler, delay inside or outside the tap window, and ECA batch length.
Two cases are pinned in `tests/test_eca_stress.py`.

| Direct/echo | Target outside tap window (120 µs) | Inside window (40 µs), 50 ms batch | Inside window, whole-CPI ECA |
|---|---|---|---|
| 60 dB | found, ~45 dB, every Doppler | **missed at ≤ 2 Hz**, found at ≥ 5 Hz | found at every Doppler (40.6 dB at 0.5 Hz) |
| 80 dB | found, ~34 dB, every Doppler | missed at ≤ 5 Hz | found at every Doppler (22.5 dB at 0.5 Hz) |
| 100 dB | marginal (14–18 dB, at the CFAR threshold) | missed | missed at ≤ 5 Hz |

What this means:

1. **Cancellation is not the bottleneck.** ECA removes about 51 dB (direct
   path + clutter down near the noise and quantization floor) in every case.
   Beyond about 80 dB direct/echo *at the ADC*, the limit is the echo's SNR
   (direct −6 dBFS, noise −75 dBFS, 0.5 s).
2. **The surveillance antenna must take the rest.** The geometry gives 48–126
   dB direct/echo. Pointing a Yagi's back at the towers (15–25 dB F/B) and
   choosing a site where the direct path is weak brings that into the
   ≤ 80 dB the ADC + ECA chain handles. A longer CPI buys 3 dB per doubling.
3. **Batched ECA has a notch about 1/batch wide in Doppler** for anything
   inside the tap window. Final approaches cross 0 Hz (C2), so solve ECA over
   the whole CPI (notch about 1/CPI = 2 Hz), or use batches ≥ 0.25 s. Static
   clutter doesn't need fast tracking. `pluto-caf --batch` should be set
   to the CPI for this case.
4. The 51 dB cancellation ceiling is probably fractional clutter delays
   truncated by the 32-tap window plus 12-bit quantization. It isn't limiting
   yet; revisit if the ADC gets more headroom.

## C3d: end-to-end simulation and tracking (`pluto-sim`)

This chains everything together:

1. The `pluto-geometry` approach track gives the true excess delay τ(t) and
   echo level (link budget minus 20 dB Yagi F/B).
2. `synth.MovingEcho` builds the surveillance echo as s(t − τ(t))·e^(−j2πf_c τ(t)),
   so Doppler comes out of the delay track.
3. Direct path, 12 clutter reflectors and noise are added, and both channels
   are quantized to 12 bits.
4. Each 0.5 s CPI runs through whole-CPI ECA → CAF → CA-CFAR. Detections get
   parabolic sub-cell interpolation in delay and Doppler.
5. `tracker.py` tracks [R, dR/dt] with a constant-velocity Kalman filter.
   Detections measure both (dR/dt = −λ·f_d). It uses nearest-neighbour
   gating, 3-of-4 confirmation, and drops a track after 3 misses.

```sh
uv run pluto-sim --rx 41.970,-87.763,210 --station WBEZ --approach ORD-west-flow --t0 60 --seconds 6
```

Example (illustrative NW-side site, WBEZ, O'Hare west flow, 60 s into the
final): the echo is −60 dB relative to the direct path at the ADC. That
gives one confirmed track over 12 CPIs with 1.1 m RMS range error and
0.46 m/s RMS rate error against geometry truth. Without sub-cell
interpolation it was 125 m (the 750 m cells). This is an idealized upper
bound: one echo, no multipath, and the same model generated and scored the
data. `tests/test_tracking.py` pins the tracker (one target with misses
among false alarms) and a short end-to-end run.

## C5: first real capture (2026-12-22, WCIU-TV 527 MHz)

`pluto-radar-capture --lo 527 --rate 2.4 --gain 40 40 --seconds 10` from hft02
went to `/mnt/hd2/fa26-ie421-grp23/captures/first/run1797913033`.
Everything below came from `scripts/caf_summary.py` on the first 0.5 s.

- **Capture:** 24.1 M samples per RX with 0 slow buffers. RX1 read −49
  dBFS rms and RX2 −36 dBFS, with peaks −35 and −21, so nothing clipped.
  RX1 is about 13 dB weaker on every band `scripts/antenna_check.py` tried
  (TV, LTE, PCS, 1090). Both inputs have something connected: levels vary
  20+ dB across bands.
- **Channels only partly coherent:** the ref/surv correlation peak is
  |ρ| = 0.46 at a 5-sample lag (2.1 µs). The reference also has a −10 dB
  self-ambiguity peak at 2.0 µs, so a strong ~600 m multipath or a second
  emitter is in the reference channel.
- **ECA removed only 3.7 dB** with 32 taps, and 4.1 dB with 160 taps. It
  needs 40+ dB. With 160 taps, the 5–20 km zero-Doppler clutter peaks
  inside the window disappear. What remains is at 0 delay with −2.6 to
  −3 Hz Doppler, plus ±120 Hz sidebands at 0 delay. That points to a
  time-varying difference between the channels, which a static ECA can't
  remove:
  - the ~3 Hz could be slow phase drift;
  - 120 Hz is twice the mains frequency, so something is modulating the
    signal at 120 Hz: lighting, a power supply, or the setup itself.
- **No moving targets yet.** The other zero-Doppler peaks out to 29 km are
  stationary clutter or waveform structure.

Before the next capture:
1. Find out what the antennas are and where they point. The board was
   tuned to GPS L1 (1574.92 MHz) when we arrived, so another group may
   have a GPS antenna on it.
2. Test coherence with one antenna split into both RX: |ρ| should be
   about 1.
3. Try short-batch ECA (`--batch 0.05`) to follow the ~3 Hz drift, and
   swap the ref/surv roles (RX2 is stronger).
4. Then use a longer CPI and look away from 0 Hz.

We restored the board to the other group's LO and rate afterwards
(1574.919998 MHz, 2 MS/s). Its gain mode was not restored.

### Follow-up the same night (remote only)

`scripts/coherence_check.py` on all 10 s fitted the complex gain g between
channels in 1 ms blocks:

- **The receivers are in sync.** The phase between RX1 and RX2 rotates at
  −0.001 Hz, with 4° rms wander over 10 s, and |g| varies by 8%. The
  earlier "~3 Hz drift" was a small fluctuation (a line in g's spectrum),
  not a frequency offset. Shared LO and clock behave as expected.
- **The antennas see different signals.** Coherence is 0.49 in every
  block (5–95%: 0.43–0.53). Best cancellation on 0.25 s, against the
  40+ dB needed:

  | ECA variant | dB removed |
  |---|---|
  | causal 32 taps, one solve | 3.7 |
  | causal 32, 1 ms batches | 4.4 |
  | two-sided −16..+47 taps | 6.4 |
  | two-sided, 10 ms batches | **8.1** |
  | + Doppler taps ±3, ±6 Hz | 6.1 |
  | + Doppler taps ±120 Hz | 5.5 |
  | swapped roles (RX2 as ref) | 5.2 |

  Two-sided taps help, so part of the surveillance signal arrives *before*
  the reference's main path.
- **Spectrum** (`scripts/spectrum.py`, 1 s at 8 MS/s centred at 530 MHz):
  - RX1 is about 18 dB below RX2 across 526–534 MHz.
  - RF 24 (530–536) is occupied too, so there's no empty band in view.
    The guard dip at 530 MHz shows both inputs at least ~12 dB above
    their floor, so RX1's noise isn't what limits coherence.
  - RX1 has narrow extra lines at about **526.96, 527.41 and
    528.76 MHz** that RX2 doesn't have. That's local interference on
    RX1's antenna or cable, and two of the three sit inside the 2.4 MS/s
    capture.

Conclusion: the radio is fine. The two antennas aren't seeing the same
TV signal: different antenna type, polarisation or placement, with RX1
also picking up local interference. Next steps need someone in the lab:
identify the antennas, give the reference a clean view of Willis, or
split one antenna into both inputs to confirm |ρ| ≈ 1.

## C4 public datasets (Dec 2026)

Nothing usable was found:

- **Max-Manning/passiveRadar** (MIT code): its README links a >6 GB HDF5
  FM recording (2.4 MS/s, 101.9 MHz, separate `/data/ref` and
  `/data/srv`, aircraft present, no ADS-B truth). **The Google Drive file
  is gone** (404 Page Not Found as of 2026-12-19). Its processing (block
  LS clutter filter at 0, ±1, ±2 Hz, then Kaiser-windowed CAF, 2 s CPI,
  ±256 Hz, 200 km) is a useful reference for our parameters.
- **MathWorks "Validating Passive Radar Model with Real World Data"**
  (`openExample('radar/ValidatingPassiveRadarModelExample')`): a 10 GHz
  ADALM-PHASER capture of a car with a noise-like waveform. It's not FM, but
  its DSI Wiener-Hopf filter and SINR metric are worth comparing against.
- **30hours/blah2**: an open-source real-time passive radar (B210, HackRF,
  RTL-SDR) that can record raw IQ. It's software, not data, but a good
  reference implementation.
- A simulated FM passive-radar set exists on Zenodo (FERS simulator), which
  adds nothing over `pluto-synth`.

The conclusion is to record our own. The Pluto+'s two RX chains share one
LO and sample clock, which is the hard requirement (separate RTL-SDRs need a
shared-clock modification). A small capture (C5) is the first real test of
C3. It may also be worth asking Prof. Lariviere whether he has captures.

## Notes

- Direct-path interference cancellation is the main practical hurdle.
- Range resolution ≈ c / (2·B): about 750 m for a 200 kHz FM signal.

## C6: reference from the surveillance channel (ATSC reconstruction)

Our two antennas don't see the same signal (C5), so a separate reference
is no use yet. ATSC 1.0 is a known digital waveform, so we rebuild the
reference from one receiver instead (`host/pluto_channelizer/atsc.py`):

1. **Pilot.** Find the pilot tone (309.44 kHz above the channel's lower
   edge), then track its slow phase.
2. **Timing.** Upsample before mixing the pilot to 0 Hz; otherwise the
   6 MHz channel aliases at 8 MS/s. Take Re{}, apply the RRC matched filter
   (roll-off 0.1152), then fold the segment-sync correlation over chunks
   of 32 segments and fit symbol timing t0 + j*T, which gives the clock
   offset.
3. **Equalize and decide.** A real T-spaced equalizer reaching 32 symbols
   ahead and 320 behind (about 30 µs of multipath) is trained on the
   segment syncs, then refined by decision-directed Wiener steps (a
   Toeplitz solve). Each output is sliced to the nearest 8-VSB level.
4. **Re-modulate.** Turn the decisions back into a waveform at the
   capture's timing and pilot offset, track phase against the received
   signal (all of its power, not just the pilot's), and scale it to match.

Synthetic results: 8 MS/s, RF 23 centred at 527 MHz. "Cancellation" is
ECA run on the noise-free received signal, with the clean copy as the
reference.

| SNR | multipath | symbol EVM | cancellation |
|---|---|---|---|
| 30 dB | none | −30 dB | 37.5 dB |
| 25 dB | none | −26 dB | 35 dB |
| 20 dB | none | −21 dB | 25 dB |
| 25 dB | 0.4 @ 2 µs, 0.2 @ 15 µs | −21 dB | 27 dB |
| 15 dB | three echoes | −18 dB | 14 dB |

The clock offset is recovered to within 0.01 ppm (planted at +2 and
−4 ppm).

Below about 25 dB SNR, wrong symbol decisions limit cancellation. ATSC's
error correction would fix most of them: decode the trellis code (12
interleaved Viterbi decoders), then RS(207,187), then re-encode. That's
the next step if real captures land below 25 dB. Between it and a 40 dB
target, a residual 3–10 dB can also come from batched ECA.

**Checked on real data (2026-12-22, `scripts/tv_standard.py` on hft02):
RF 23 is ATSC 1.0.** Scores are the mean of the sync-repeat ratios; noise
alone gives about 1.

| Capture | Channel | RX1 | RX2 | OFDM lags |
|---|---|---|---|---|
| first (527 MHz, 2.4 MS/s) | RF 23 | 9.1 | 8.6 | 0.6–1.2 (nothing) |
| edge (530 MHz, 8 MS/s) | RF 23, lower 4 MHz | 7.9 | 4.8 | ~1 |
| edge (530 MHz, 8 MS/s) | RF 24 | 4.1 | 4.7 | ~1 |

RF 24's pilot was found at +309.404 kHz against 309.441 nominal, 46–48 dB
above its surroundings, with the mirror image at noise level (9–11 dB). So
the spectrum isn't inverted, and the combined station and board frequency
error is about −37 Hz (−0.07 ppm). Neither capture had RF 23's own pilot
in view.

**First real reconstruction attempt (2026-12-22, run1797927170).** This was
RX2 only, 3 s at 8 MS/s, gain 40, at 527 MHz.

- The capture was good: one slow buffer at the very end, peak −16 dBFS,
  pilot 6.7 Hz from nominal and 44–49 dB above its surroundings. The board
  was restored afterwards, gain mode included.
- Demodulation failed: timing residual 1.5 samples, EVM −16.7 dB,
  coherence 0.04, cancellation 0.6 dB. `scripts/atsc_debug.py` shows why:
  - The spectrum inside RF 23 swings by about 6 dB from one 0.5 MHz
    segment to the next: strong multipath. RF 22 and RF 24 arrive about as
    strong as RF 23 (power "outside" the channel edges is −5 to −6 dB).
  - The channel changes within tens of milliseconds. The pilot phase
    wanders 68° rms over 0.2 s (0.6° on synthetic data). Per-chunk sync
    timing moves smoothly by about ±1 symbol, with a period of about
    30 ms. The clock can't do that, since the pilot frequency is stable
    to about 10 Hz. It looks like paths of similar strength fading
    against each other, from something moving near the antenna (fans?).
    This matches the 0.5–28 Hz lines in `coherence_check`.
  - The sync stands only 5.4σ above noise (21σ synthetic). The soft
    symbols form one Gaussian blob instead of 8 levels: an equalizer solved
    once per 0.2 s can't follow the channel.
- Neighbouring channels fold in when the real part is taken, which on
  synthetic data costs 10 dB EVM. `demodulate` now filters to the
  channel first.

Next: an adaptive equalizer. A decision-directed LMS/DFE at the symbol
rate, re-trained on every field sync (the 511-symbol PN every 24.2 ms),
with per-segment timing and carrier tracking, which is what real ATSC
receivers do. Also find out what's moving near the antennas.

On a real capture, run `scripts/atsc_reference.py <run_dir> --rx 1
--channel 23`. It needs the full channel in view: `--lo 527 --rate 8
--bw 7`. The 2.4 MS/s first capture is too narrow.

## C7: FM reference regeneration (one antenna)

This is the FM counterpart of C6, in `host/pluto_channelizer/fm.py`.
FM has a constant envelope, and its message (the MPX, ≤100 kHz) is narrower
than the RF signal. So:

1. Demodulate (instantaneous frequency).
2. Low-pass to 100 kHz, using zero-phase filtering so no delay is added.
3. Integrate back to phase and re-modulate at unit amplitude.
4. Track the slow phase against the input.

Multipath distorts the demodulated MPX, so the first copy is only about
25 dB good. **Multipath subtraction** fixes that:

1. Fit the channel x ≈ h ∗ c with ridge least squares. FM leaves part of
   the band nearly empty, so plain LS is ill-conditioned.
2. Model the direct path as the single best fractional-delay copy of c.
3. Subtract everything else from x and regenerate.

Four passes is the default. I also tried a blind CMA equalizer
(`equalize=True`): it flattened the envelope but cancelled *worse*
(22 dB), so it's off by default.

Synthetic, 400 kS/s. Cancellation is ECA on the noise-free received signal
with the regenerated reference:

| SNR | multipath | 0 passes | 3–4 passes | 6 passes |
|---|---|---|---|---|
| 30 dB | none | 36.0 | 35.4 | — |
| 40 dB | 0.3 @ 5 µs, 0.15 @ 20 µs | 25.0 | 39.2 | 43.9 |
| 30 dB | same | — | 36.2 | — |
| 20 dB | same | — | 29.1 | — |
| 30 dB | 0.5 @ 2.5, 0.3 @ 12, 0.2 @ 60 µs | — | 37.7 | — |

End to end from one antenna, using `caf_summary.py --regen fm` on a
synthetic run with the multipath above plus a target 50 dB down at
80 µs / −62 Hz: ECA removed 40.3 dB. The strongest detection was the
target, at 79.4 µs / −62.0 Hz (2.5 µs range bins at 400 kS/s); the next
was a static residual at −16 dB.

On real data: `scripts/fm_reference.py <narrowed run>`, then
`scripts/caf_summary.py <narrowed run> --regen fm --cpi 1`.

## C8: ADS-B ground truth

`host/pluto_channelizer/adsb.py` decodes 1090 MHz extended squitter
(DF17/18): CRC-24, callsign, barometric altitude, velocity, and CPR
position, both local (reference within 180 NM) and global (even/odd pair).
It checks out against the textbook messages: KLM1023, 38,000 ft, the
velocity example, and the even/odd pair at 52.2572° N, 3.9194° E.

`scripts/adsb_decode.py <run> --rx-site LAT,LON,H --station WCIU-TV` lists
the aircraft. For every position it also gives the bistatic excess range,
delay and Doppler that aircraft would have in our radar, to set against
CAF detections.

**Sample rate matters.** On synthetic data at 10 dB SNR, the fraction of
messages decoded was:

| Rate | Decoded |
|---|---|
| 2 MS/s | 0% |
| 2.4 MS/s | 1% |
| 4 MS/s | 51% |
| 6 MS/s | 97% |
| 8 MS/s | 100% |

The 0.5 µs pulses alternate at the Nyquist rate of a 2 MS/s capture, and
the anti-alias filter erases them. Capture at 6 MS/s with
`--bw 6 --rx 2`.

The board has one LO, so ADS-B and the TV/FM radar capture alternate: a
short 1090 capture right before and after each radar capture brackets the
aircraft. That's good enough at about 75 m/s, given ~1 s position updates
and a few seconds of gap.

## C9. Tracking equalizer and what the real RF 23 channel looks like (2026-12-22)

**Built** (`atsc.demodulate_adaptive` / `reconstruct_adaptive`, C++ kernel `native/vsb_eq.cpp`,
compiled with g++ on first use):
- Symbol timing comes from the field-sync peaks (`field_timing`), using the longest gap-free run.
- At each field sync: a least-squares FFE+DFE fit on the 704 known symbols (PN511/PN63, checked
  against the A/53 sequence). Then per-symbol LMS up to the next field sync. Unreliable
  decisions are fed back soft and don't update the taps.
- A second, time-reversed pass also runs; each segment keeps the better direction.
- Segments whose decision MSE says the equalizer lost lock are left out of the reference.
- `scripts/atsc_reference.py` uses it by default (`--method block` for the old one).

**Synthetic results:**
- Static echoes, 25 dB SNR: SER 0, ECA cancellation 46 dB.
- 3 echoes fading at 1–3 Hz: SER 0, 31 dB.
- 0.6 echo fading at 25 Hz: SER 0.2%. Its cancellation is 17 dB, limited by 5 ms ECA batches.
- With true symbols fed back, it follows 25 Hz fading perfectly, so the remaining failures are
  decision-error propagation.

**Real capture** (`run1797927170`, RX2, 8 MS/s): `scripts/atsc_probe.py` matched-filters the
field syncs, so it needs no symbol timing. Findings:
- Field syncs are clean. Peak/median is 9.4, the clock is +0.47 ppm, and field timing is smooth
  to about 1 sample.
- The channel is nearly static but severe: echoes at +0.62 / +2.38 / +2.75 / +4.12 µs, at
  −4.5 / −2 / −5 / −3 dB, with phases steady to about ±5° from field to field. The earlier
  "timing wander" was segment-sync folding hopping between these near-equal paths.
- **The samples break at about 1.01 s into this capture** (field syncs stop lining up). The old
  runs started at `--offset 1.0`, right on top of it. Check `atsc_probe` before using a window.
- `atsc_probe --fit` gives the best any linear FFE+DFE can do on the known field-sync symbols
  (pooled LS, DFE fed the truth, holdout on alternate fields):

  | FFE (T/2) / DFE taps | 32/0 | 64/64 | 128/128 | 256/256 |
  |---|---|---|---|---|
  | holdout EVM | −0.9 dB | −5.4 dB | −6.3 dB | −8.3 dB |

  Synthetic with the same echoes gives −22 dB at 25 dB SNR and −12 dB at 10 dB SNR. Decisions
  need about −20 dB.

**So on this capture, the limit is the signal, not the equalizer.** Its per-symbol quality is
below 10 dB SNR equivalent, plus a long diffuse tail; bigger equalizers keep helping slowly.
Decision-directed reconstruction (with any equalizer) can't work until reception improves by
about 12 dB or more. Options, cheapest first:
- Gain sweep (`scripts/gain_sweep.py`).
- An outdoor or directional UHF antenna pointed at the RF 23 transmitter, or an LNA.
- Another ATSC 1.0 station with a cleaner path.
- Trellis + RS decoding (worth several dB, but a big job).

Until then, the other antenna stays the reference for ATSC.
