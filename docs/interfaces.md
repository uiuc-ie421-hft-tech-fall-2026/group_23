# Shared interfaces (I1–I3)

**Status: DRAFT v1, proposed 2026-12-19, pending sign-off by all three
streams.** Based on Oviyan's proposal (2026-12-03) plus Prof. Lariviere's
feedback (bit-width agnostic, record hardware and every radio setting). The
changes from Oviyan's version are listed at the end so they can be argued
about. Once signed off, any change bumps `version` and gets announced; don't
edit this file silently (see `CLAUDE.md`).

Conventions for all three: integers are little-endian; frequencies are in Hz;
sample rates are complex (I/Q) samples per second; a "sample" is one I/Q pair.

## Identifiers

| Name | Type | Meaning |
|---|---|---|
| `run_id` | u32 | One run = one fixed configuration. Any restart or settings change gets a new `run_id`. Suggested: Unix time (s) at run start, which is unique enough for us and sorts. |
| `rx_id` | u8 | Which receiver input. For one Pluto+: `0` = AD9361 RX1, `1` = RX2. |
| `channel_id` | u16 | PFB bin number, `0 … num_bins-1`, FFT order (see I2). `0xFFFF` = unchannelized wideband stream. |
| sample index | u64 | Position of a sample in its stream. Index 0 is the first sample of the run. **The same index on RX1 and RX2 is the same instant** (the AD9361 samples both chains on one clock), so C can align the two receivers by index alone. |

One **stream** = one `(run_id, rx_id, channel_id)`. The sample index of a
channelized stream counts output samples at `output_sample_rate_hz`; output
index `n` corresponds to wideband input index `n * num_bins / oversampling_factor`
(plus the filter's fixed group delay, the same on every channel and receiver).

## I1. Recording format (SigMF)

Everything recorded to disk, simulated or real, is a [SigMF](https://sigmf.org)
pair: `<name>.sigmf-data` + `<name>.sigmf-meta`, **one stream per pair**.
Names: `run<run_id>_rx<rx_id>_ch<channel_id>`, or `run<run_id>_rx<rx_id>_wb` for
wideband.

### Sample format on disk

- `core:datatype` is one of the standard SigMF complex types, normally
  `ci16_le` (I then Q, each int16 LE). `ci8` is allowed to halve size;
  `cf32_le` is allowed for synthetic data. Readers must check `core:datatype`
  and support at least `ci16_le` and `ci8`.
- Packed 12-bit (`ci12`, see I3) is a **wire-only** format: it isn't a SigMF
  type, so the receiver unpacks it to `ci16_le` (sign-extended) before writing.
  That keeps every file readable by MATLAB, GNU Radio, inspectrum and
  `sigmf-python` without custom code.
- `plutoch:sample_bits` gives the real resolution inside the container: raw
  AD9361 data is 12 (values in `[-2048, 2047]`, as the IIO driver reports
  `le:S12/16>>0`); channelizer output may be wider (B4 decides). Full scale is
  `2^(sample_bits-1)`.

### Metadata

`global` (required unless marked optional):

| Key | Content |
|---|---|
| `core:version`, `core:datatype`, `core:sample_rate` | standard SigMF |
| `core:hw` | one-line human summary, e.g. `"Hamgeek ZYNQSDR (XC7Z020 + AD9361), LibreSDR v0.37-dirty"` |
| `core:recorder` | tool name + git hash of this repo |
| `core:extensions` | `[{"name": "plutoch", "version": "1.0.0", "optional": true}]` |
| `plutoch:run_id`, `plutoch:rx_id`, `plutoch:channel_id` | as above (`channel_id` is `null` for wideband) |
| `plutoch:sample_bits` | see above |
| `plutoch:run` | the full `run.json` (I2) for this run, copied in so a recording is self-contained |
| `plutoch:device` | identity: `board`, `serial` (`iio_attr -C hw_serial`), `soc` and `pss_idcode` (read the real silicon; `/proc/device-tree/model` lies on our board, see `docs/board.md`), `firmware` (contents of `/opt/VERSIONS` + `uname -r`), `refclk_hz`, `refclk_source` (e.g. `"tcxo"`, `"ext-10MHz-rubidium"`) |
| `plutoch:rf` | the settings that change what the samples mean, per `rx_id`: `lo_hz`, `sample_rate_hz`, `rf_bandwidth_hz`, `rf_port` (e.g. `"A_BALANCED"`), `gain_control_mode` (`manual`/`slow_attack`/`fast_attack`/`hybrid`), `hardware_gain_db`, `bias_tee` (`null` if the hardware has none), `fir_enabled`, `lo_range_hz` (`frequency_available`; it depends on a U-Boot setting) |
| `plutoch:iio` | optional but strongly encouraged: every readable IIO attribute at run start, as `{"<device>/<channel>/<attr>": "<value string>"}`. Catches settings nobody thought to list. Unknown or extra keys are always allowed; readers ignore what they don't use. |

Synthetic recordings (A1) set `plutoch:device` to `{"board": "synthetic", ...}`
with the generator's parameters, and may omit `plutoch:rf`/`plutoch:iio`.

`captures`: one segment per contiguous run of samples, each with
`core:sample_start` (offset in this file), `core:global_index` (the stream's
sample index of that first sample), `core:frequency` (station centre for a
channel, LO for wideband) and `core:datetime` (UTC, ISO 8601) on the first one.

**Gaps:** missing samples are not written. The writer starts a new capture
segment whose `core:global_index` jumps by the number lost. A reader that
wants a zero-filled, index-aligned array (C, in MATLAB) inserts
`global_index[i+1] - global_index[i] - (sample_start[i+1] - sample_start[i])`
zeros before segment `i+1`.

If AGC is on, gain readbacks can go in `annotations` as
`{"core:sample_start": …, "core:sample_count": …, "plutoch:gain_db": …}`.

Example `.sigmf-meta`:

```json
{
  "global": {
    "core:version": "1.2.0",
    "core:datatype": "ci16_le",
    "core:sample_rate": 400000,
    "core:hw": "Hamgeek ZYNQSDR (XC7Z020 + AD9361), LibreSDR v0.37-dirty",
    "core:recorder": "pluto-capture 0.1 (git dce5a28)",
    "core:extensions": [{"name": "plutoch", "version": "1.0.0", "optional": true}],
    "plutoch:run_id": 1766181000,
    "plutoch:rx_id": 0,
    "plutoch:channel_id": 5,
    "plutoch:sample_bits": 16,
    "plutoch:run": {"...": "contents of run.json"},
    "plutoch:device": {
      "board": "Hamgeek ZYNQSDR", "serial": "…", "soc": "XC7Z020",
      "pss_idcode": "0x23727093", "refclk_hz": 40000000,
      "firmware": {"device-fw": "v0.37-dirty", "linux": "5.10.0-98725-g3eae70065be9-dirty"}
    },
    "plutoch:rf": {"0": {"lo_hz": 98100000, "sample_rate_hz": 25600000,
      "rf_bandwidth_hz": 20000000, "rf_port": "A_BALANCED",
      "gain_control_mode": "manual", "hardware_gain_db": 71.0,
      "bias_tee": null, "fir_enabled": false,
      "lo_range_hz": [70000000, 6000000000]}}
  },
  "captures": [
    {"core:sample_start": 0, "core:global_index": 0,
     "core:frequency": 99100000, "core:datetime": "2026-12-19T21:50:00Z"},
    {"core:sample_start": 1000192, "core:global_index": 1000448,
     "core:frequency": 99100000}
  ],
  "annotations": []
}
```

(The second segment says 256 samples were lost before index 1000448.)

## I2. Channelizer parameters (`run.json`)

Owned by B. One file per run; A and C read it, never hard-code the numbers.

```json
{
  "format_version": 1,
  "run_id": 1766181000,
  "center_frequency_hz": 98100000,
  "input_sample_rate_hz": 25600000,
  "num_bins": 128,
  "oversampling_factor": 2,
  "output_sample_rate_hz": 400000,
  "receivers": [
    {"rx_id": 0, "chain": "RX1", "role": "reference"},
    {"rx_id": 1, "chain": "RX2", "role": "surveillance"}
  ],
  "selected_channels": [
    {"channel_id": 5,   "center_frequency_hz": 99100000},
    {"channel_id": 123, "center_frequency_hz": 97100000}
  ]
}
```

Rules (a validator should check all of them):

- All fields shown are required; all numbers are integers. Extra fields are
  allowed and ignored.
- `center_frequency_hz` is the LO. Channel `k` is centred at
  `center + k*fs/M` for `k < M/2` and `center + (k-M)*fs/M` for `k > M/2`
  (FFT order, the same as `pfb.py`). `k = M/2` (Nyquist) is not allowed.
  Each `selected_channels[].center_frequency_hz` must equal that formula, so
  it is a check, not a free choice.
- `input_sample_rate_hz` must be divisible by `num_bins` (bin spacing is an
  integer number of Hz) and `output_sample_rate_hz` must equal
  `input_sample_rate_hz * oversampling_factor / num_bins`.
- US FM stations sit on odd tenths of a MHz (88.1 … 107.9), so with 200 kHz
  bins the LO must be on an odd tenth too, or no bin lands on a station.
- Channel IDs are unique and in `0 … num_bins-1`; `rx_id`s are unique.
  Every receiver uses the same channel set and parameters.
- Bins near ±fs/2 sit on the AD9361's analog filter roll-off; keep selected
  stations within about ±`rf_bandwidth_hz`/2 of the LO.

Starting point for simulation: fs = 25.6 MSPS, M = 128, 2× oversampled →
200 kHz bin spacing, 400 kSPS per channel, ±12.8 MHz around the LO (covers
the whole 20 MHz FM band from one LO). B confirms or changes this in B2/B3;
`pfb.py` is still critically sampled today.

## I3. Channelized stream on the wire (UDP)

B (the board) sends, A receives. Each datagram carries consecutive samples of
**one stream** (one receiver, one channel). Default destination port 50000,
configurable.

### Header (24 bytes, little-endian, every field naturally aligned)

| Offset | Size | Field | Notes |
|---|---|---|---|
| 0 | u8 | `version` | `1` |
| 1 | u8 | `sample_format` | `0` = ci16_le, `1` = ci8, `2` = ci12 packed |
| 2 | u8 | `rx_id` | |
| 3 | u8 | `flags` | bit 0: sender knows samples were lost before this packet (e.g. DMA overflow); the sample index already shows how many. Other bits 0. |
| 4 | u16 | `channel_id` | `0xFFFF` = wideband |
| 6 | u16 | `num_samples` | complex samples in this packet |
| 8 | u32 | `run_id` | |
| 12 | u32 | `seq` | per stream, starts at 0, +1 per packet, wraps at 2^32 |
| 16 | u64 | `first_sample_index` | stream sample index of the first sample in the payload |
| 24 | … | payload | `num_samples` samples in `sample_format` |

### Payload formats

| `sample_format` | Bytes/sample | Layout of one sample |
|---|---|---|
| 0 ci16_le | 4 | I int16 LE, Q int16 LE (12-bit data sign-extended) |
| 1 ci8 | 2 | I int8, Q int8 |
| 2 ci12 | 3 | 24 bits LE: bits 0–11 = I, bits 12–23 = Q, each two's complement. Bytes: `b0 = I[7:0]`, `b1 = Q[3:0]<<4 \| I[11:8]`, `b2 = Q[11:4]` |

For ci12, `num_samples` must be a multiple of 4, so the payload is a whole
number of 32-bit words (4 samples = 12 bytes = 3 words), which keeps the HDL
packer simple. How a narrower format is produced from wider data (drop LSBs,
round, saturate) is B's choice and goes in the SigMF `plutoch:sample_bits`.

### Rules

- The payload must be exactly `num_samples × bytes/sample` bytes; the receiver
  drops (and counts) a packet that isn't.
- The sender picks `num_samples` to fit the path MTU. With MTU 1500 the
  payload can be up to 1448 bytes (362 ci16 samples); 256 ci16 samples
  (1048-byte datagram) is the default. With jumbo frames (A9) it can be more.
  Receivers must not assume a fixed count.
- Loss detection: a `seq` gap means lost packets; `first_sample_index` says
  exactly which samples. A `seq` lower than expected is a duplicate or late
  packet and is dropped. The receiver turns gaps into SigMF capture segments
  (I1).
- Unknown `version` → drop and count.

Rough load for the default config: 400 kSPS × 4 B × 8 channels × 2 RX =
25.6 MB/s (205 Mb/s) of payload, about 25,000 packets/s at 256 samples per packet.

## First team test (no radio needed)

A simulates two receiver streams (A1 → fake sender), deliberately drops one
packet from `rx_id 1`. Pass if A's receiver reports the loss (stream, seq,
sample range) and C opens both recordings in MATLAB and points to the same
missing samples from the capture segments.

## Changes from Oviyan's 2026-12-03 proposal

1. Header 20 → 24 bytes: added `sample_format` (bit-width agnostic: ci16 / ci8 /
   packed ci12), `flags`, `num_samples`; reordered so every field is aligned.
2. Packed 12-bit is wire-only; files stay standard SigMF (`ci16_le` or `ci8`)
   with `plutoch:sample_bits` recording the real resolution.
3. Gaps use SigMF's own `core:global_index` capture segments.
4. Metadata records hardware identity (real silicon ID, serial, firmware) and
   every RF setting (port, AGC/manual gain, bandwidth, bias-T, LO range), plus
   an optional full IIO attribute dump.
5. `plutoch:device` records the clock source (`refclk_source`): the board can run from its 40 MHz TCXO or an external 10 MHz rubidium reference.
6. `run.json` gains `receivers` (which input is reference vs surveillance)
   and the frequency/rate checks above; `channel_id 0xFFFF` means wideband so
   one receiver handles raw streams too.
