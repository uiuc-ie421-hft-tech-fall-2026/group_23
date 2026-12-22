# Board session plan (remote, first access)

An ordered checklist for the first session with a Pluto+, done over Zoom +
SSH. Do the items in order: each one unblocks the next. Write answers into
`docs/board.md` and measurements into `docs/tuning.md` as you go.
Every command runs **on hft02** (reached through Guacamole, see
`docs/board.md`). `BOARD` is the Pluto+, currently `10.30.200.47`; it's
DHCP, so confirm it each session. The board is shared, so agree a time
window first. Captures go on the group disk, not `/home`:

```sh
C=/mnt/hd2/fa26-ie421-grp23/captures && mkdir -p $C
```

## 0. One-time setup on hft02 (no root needed)

hft02 has Python 3.10 and no `uv`; we need 3.11+. `uv` installs into
`~/.local/bin` and fetches its own Python:

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh && . ~/.local/bin/env
git clone https://github.com/AamindMandragora/pluto-channelizer && cd pluto-channelizer
git checkout advay/illuminators                     # or main, once the stack is merged
uv sync --extra sdr --extra plot
uv run python -c "import adi, iio; print(iio.version)"   # should print libiio (0, 23, ...)
```

hft02's libiio is 0.23, and we lock pylibiio 0.25. That pair works:
`pluto-radar-capture --probe-only` ran from hft02 on 2026-12-21. To get the
repo onto hft02, use a read-only deploy key, since the repo is private. If the host has no `iio_info`/`iio_readdev`, use the Python
equivalents in steps 1 and 3, or ask for `libiio-utils`.

Ask first (see "Open questions" in `docs/board.md`): how we reach the board
and the lab host, who can power-cycle it, whether we may touch U-Boot, and
which board has the bad RX1.

## 1. Identity and current state (5 min, read-only)

```sh
ssh root@BOARD 'cat /opt/VERSIONS; uname -r; devmem 0xf8000530; tr "\0" " " < /proc/device-tree/model; echo'
iio_attr -u ip:BOARD -c ad9361-phy altvoltage0 frequency_available   # LO range
uv run pluto-radar-capture --uri ip:BOARD --ssh-host BOARD --refclk <tcxo-40MHz|ext-10MHz> --probe-only > probe.json
```

`--probe-only` changes nothing. It saves identity, RF settings and every
IIO attribute; commit `probe.json` under `board/`. Check that
`PSS_IDCODE` is `0x23727093` (7020) and note whether this is the board
with the bad RX1.

## 2. Reach the FM band (A6a); needs the professor's OK

If the LO range is still `[325000000 1 3800000000]`, the FM band is
unreachable. On ADI Pluto firmware the usual 2R2T full-range setting is
below. **Don't run it without Prof. Lariviere's go-ahead.** It changes
U-Boot, needs a reboot, and a mistake needs someone on site. Note that
`ad9364` mode would give 70 MHz but only one RX.

```sh
ssh root@BOARD 'fw_printenv attr_name attr_val compatible mode'   # record the current values first
# then, only if he agrees:
# fw_setenv attr_name compatible; fw_setenv attr_val ad9361; fw_setenv compatible ad9361; fw_setenv mode 2r2t; reboot
```

Record the before and after values and the new `frequency_available` in
`docs/board.md`.

**If the LO can't go below 325 MHz today:** use digital TV instead. Chicago's
ATSC UHF stations also transmit from Willis and Hancock. Their signals are
continuous and about 6 MHz wide. Run `pluto-geometry --list-stations` to
see them.

The best choice is **WCIU-TV, RF 23, 527 MHz, 1000 kW, Willis**. WGN-TV
(RF 19, 503 MHz, 645 kW) is the backup. On paper this gives about 23 dB
more echo SNR than FM and 125 m range resolution at 2.4 MS/s (see
`docs/bistatic-radar.md`).

```sh
uv run pluto-radar-capture --uri ip:BOARD --lo 527 --rate 2.4 --gain 20 20 --refclk <source> --seconds 30 --out $C/atsc
R=$(ls -d $C/atsc/run* | tail -1)
uv run --extra plot pluto-caf $R/rx0_ch000.sigmf-meta $R/rx1_ch000.sigmf-meta \
    --cpi 0.5 --max-doppler 400 --plot caf_atsc.png
```

There's no `pluto-narrow` step, because the 2.4 MS/s slice is used as-is.
Look at the direct-path-only CAF first. The 8-VSB pilot and syncs make
sidelobes, and we need to see them before reading any detection.

## 3. Link ceiling and throughput baseline (A7, A8: Oviyan's stream; run on LABHOST)

```sh
ssh root@BOARD 'iperf3 -s -D'                       # if iperf3 exists on the board
iperf3 -c BOARD -t 10 ; iperf3 -c BOARD -t 10 -R    # host->board, board->host
# raw sample throughput, 2 RX (4 scan elements), 1 MiB buffers; raise -s for longer runs
iio_attr -u ip:BOARD -c ad9361-phy voltage0 sampling_frequency 10000000
time iio_readdev -u ip:BOARD -b 1048576 -s 100000000 cf-ad9361-lpc voltage0 voltage1 voltage2 voltage3 > /dev/null
```

Bytes divided by wall time is the sustained rate. Repeat at 5/10/20 MS/s
and with only voltage0/voltage1 (1 RX). Log each row in `docs/tuning.md`
(the reported figure to beat is about 50 MB/s).

## 4. RX health and coherence (before trusting any radar capture)

```sh
uv run pluto-radar-capture --uri ip:BOARD --lo 90.8 --rate 2.4 --gain 30 30 --seconds 2 --out $C/health
```

- Compare `level.rx0` and `level.rx1` in the output. Equal antennas
  should give similar levels; a dead or noisy RX1 shows up here.
- **Coherence:** if someone can put a splitter on one antenna into both RX,
  the two channels should correlate at about 1 at zero lag, with a constant
  phase across the file. Without a splitter, the direct path still
  correlates strongly between two nearby antennas. Running `pluto-caf` with
  `--taps 0` on the pair should show a big peak at 0 delay, 0 Hz.

## 5. First passive-radar capture (C5)

Start with WBEZ 91.5 MHz (Hancock, 5.7 kW). Tune 0.7 MHz below it so the
station sits away from DC/LO leakage. Pick gains so `peak_dbfs` is about
−10 to −6 dBFS on the stronger channel: the direct path must not clip.

```sh
uv run pluto-radar-capture --uri ip:BOARD --ssh-host BOARD --lo 90.8 --rate 2.4 --gain 30 30 \
    --refclk <source> --seconds 30 --out $C/c5
R=$(ls -d $C/c5/run* | grep -v _ | tail -1)     # the run directory pluto-radar-capture just wrote
uv run pluto-narrow --station 91.5 $R/rx0_ch000.sigmf-meta $R/rx1_ch000.sigmf-meta   # writes ${R}_915/
uv run --extra plot pluto-caf ${R}_915/rx0_ch000.sigmf-meta ${R}_915/rx1_ch000.sigmf-meta \
    --cpi 1.0 --plot caf_c5.png
```

2 RX × 2.4 MS/s × 4 B = 19 MB/s, well inside the link. If
`slow_buffers` is non-zero, samples were probably dropped; lower the rate
or raise `--kernel-buffers`. Then check the time on
flightradar24/ADS-B Exchange for arrivals near the site. A detection should
sit at an excess range and Doppler that `pluto-geometry` can explain.

## 6. Write down before hanging up

- Answers to the open questions → `docs/board.md`.
- Commands that worked, and the U-Boot values before and after → `docs/board.md`.
- Throughput rows → `docs/tuning.md`.
- Where the captures live (under `/mnt/hd2/fa26-ie421-grp23`; they're too big for git).

## Next session: ATSC reference (C6)

Do the steps in order. Each step is cheap and can stop the plan early.
Coordinate with Oviyan and the GPS group first, because the board and
hft02 are shared. `pluto-radar-capture` now puts back the board's settings
(LO, rate, bandwidth, enabled channels, gain modes and manual gains,
port) when it exits, even after an error or Ctrl-C; use `--no-restore`
to keep ours. It prints the settings it found first, so keep that line.

```sh
C=/mnt/hd2/fa26-ie421-grp23/captures
```

1. **Is RF 23 still ATSC 1.0?** This needs no board time: run it on the
   first capture. Weigel tested ATSC 3.0 on UHF 23 from Willis in 2018,
   and WBBM now hosts Chicago's ATSC 3.0, so check before building on it.
   ```sh
   uv run python scripts/tv_standard.py $(ls -d $C/first/run* | tail -1) --channel 23
   ```
   A verdict of ATSC 3.0, or "unclear", means `atsc.py` can't rebuild
   it. Pick another 1.0 station (WGN-TV RF 19, `--lo 503`, a 2.4 MS/s
   10 s capture) and test that the same way.
2. **Throughput.** Record one channel into RAM first; the reconstruction
   needs only RX2.
   ```sh
   uv run pluto-radar-capture --lo 527 --rate 8 --bw 7 --gain 40 40 --rx 2 --ram --seconds 3 --out $C/atsc
   ```
   - `slow_buffers` must be 0. Otherwise retry at `--rate 6.4 --bw 6`.
     It does as well on synthetic data (36 vs 38 dB), but neighbouring
     channels alias closer at 6.4.
   - `peak_dbfs` must be below about −3, or there's clipping. The
     neighbouring channels add power at 8 MHz, so if it's close, lower
     the gain.
   - Only after that works, try `--rx both`: 64 MB/s over the network.
3. **Standard and pilot on the wide capture:**
   `scripts/tv_standard.py $(ls -d $C/atsc/run* | tail -1) --channel 23`.
   - The pilot should stand 30+ dB above its surroundings.
   - "mirror" much stronger than "pilot" means inverted I/Q.
     `atsc_reference.py` detects that and corrects it.
4. **Reconstruction.**
   `scripts/atsc_reference.py <run> --rx 1 --channel 23` prints the clock
   offset, symbol EVM and in-channel cancellation.
   - EVM ≤ −25 dB: good; expect about 35 dB cancellation. Move on to the
     CAF with the reconstructed reference.
   - EVM −18 to −25 dB: decisions are limiting. The next code step is
     ATSC trellis (Viterbi) decoding before re-modulating.
   - Timing residual ≫ 0.05 samples, or a warning about overflows: the
     timing fit assumes no gaps, so use a window without dropped buffers
     (`--offset`).

Anticipated problems, with what's in place for each:

| Risk | Sign | What to do |
|---|---|---|
| RF 23 is ATSC 3.0 | tv_standard verdict | Use another 1.0 station (step 1) |
| Board can't stream 8 MS/s × 2 | slow_buffers > 0 | `--rx 2 --ram`; 6.4 MS/s |
| Clipping from neighbouring channels | peak_dbfs > −3 | Lower `--gain` |
| Board / LO frequency offset | pilot "found" kHz off | Searched ±50 kHz; noted in output |
| Inverted spectrum | mirror ≫ pilot | Conjugated automatically |
| Neighbouring channels in view | cancellation looks capped | Measured in-channel only (`channel_filter`) |
| Low SNR → symbol errors | EVM > −25 dB | Trellis decoding (next code step) |
| Dropped samples | overflow annotation | Choose `--offset` past it |
| Shared board left retuned | — | Automatic restore at exit |
| Long runs are slow to demodulate | ~1–2 min per 0.5 s on hft02 (estimated) | Process in 0.5 s blocks (to do) |

## ADS-B ground truth (works on the current firmware)

```sh
uv run pluto-radar-capture --lo 1090 --rate 6 --bw 6 --gain 50 50 --rx 2 --ram --seconds 10 --out $C/adsb
uv run python scripts/adsb_decode.py $(ls -d $C/adsb/run* | tail -1) --rx-site LAT,LON,H --station WCIU-TV --json $C/adsb/latest.json
```

- If nothing decodes, try `--rx 1`, or raise the gain. A 1090 antenna
  isn't guaranteed; the antenna check saw *something* there.
- `--rx-site` is where the antennas physically are. It isn't recorded
  anywhere yet; ask in the lab.
- Bracket each radar capture with ADS-B captures (one LO): ADS-B 10 s →
  radar → ADS-B 10 s.

## After the new SD image: FM

1. **Confirm the range.**
   `uv run pluto-radar-capture --probe-only | grep -A1 frequency_available`
   should now start at 70 MHz or lower (it was 325 MHz).
2. **Antennas.** FM needs roughly 75 cm elements. With regeneration
   (C7), one FM antenna on RX2 is enough.
3. **Gain.** Strong local FM stations can overload the AD9361.
   `uv run python scripts/gain_sweep.py --lo 98 --rate 2.4 --rx 2` prints
   rms, peak and noise floor per gain, recommends the highest gain before
   clipping or intermodulation, and restores the board.
4. **Capture**, 0.7 MHz off the station to keep the DC spur out of it:
   `uv run pluto-radar-capture --lo <station-0.7> --rate 2.4 --gain <g> <g> --rx 2 --ram --seconds 30 --out $C/fm`.
5. **Narrow:** `uv run pluto-narrow --station <MHz> $C/fm/run*/rx1_ch000.sigmf-meta`.
6. **Reference and cancellation:**
   `uv run python scripts/fm_reference.py <narrowed dir>`. Aim for 30+ dB
   with 4 passes.
7. **Detections:**
   `uv run python scripts/caf_summary.py <narrowed dir> --regen fm --surv-rx 1 --cpi 1`.
   Compare the moving hits with the ADS-B predictions.
