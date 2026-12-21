# Shared interfaces (I1–I3)

**Team format, agreed 2026-12-20.** This follows Oviyan's spec on
`oviyan/iq-streaming-and-capture` (`docs/interfaces.md` there). Once that
branch merges, his copy is the authoritative one. The tools in this repo
(`wire.py`, `runcfg.py`, `sigmf_io.py`, `pluto-send`/`pluto-recv`)
implement it. `tests/test_link.py` checks them against his byte-level test
vector and example run files. On 2026-12-21 they were also run against his
own tools over UDP in both directions:
- His replay sender into `pluto-recv`: the streams arrived bit-identical.
- `pluto-send` with one dropped packet into his `pluto-receive`: the gap was
  located at [768, 1024).

A **sample** is one complex pair (I, Q). A **stream** is one receiver and
one channel. All indices and counts are in pairs per stream. Frequencies
and rates are integer Hz. RX IDs are zero-based: `rx0` is the AD9361's
RX1 input, `rx1` is RX2.

## I2. Run description (`run.json`)

Sender and receiver load the same `run.json`. Every acquisition or
settings change gets a new unsigned 32-bit `run_id`.

**JSON v1 (FM profile).** Example:

```json
{
  "format_version": 1,
  "run_id": 7,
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
    {"channel_id": 5, "center_frequency_hz": 99100000},
    {"channel_id": 123, "center_frequency_hz": 97100000}
  ]
}
```

- `center_frequency_hz` is the radio LO.
- Bin spacing is `input_sample_rate_hz / num_bins`. The output rate is
  spacing × `oversampling_factor`, and the factor must divide `num_bins`.
- Bin `k` sits `k` spacings from the LO if `2k < num_bins`, otherwise
  `k − num_bins` spacings (FFT order, as in `pfb.py`).
- `channel_id` is the bin number, independent of list order.
- `receivers` (optional) gives each RX's role for the radar.
- `wire_encoding` (optional) defaults to `ci16_le`.

**JSON v2** requires `mode` and `wire_encoding`. `mode: "fm"` keeps the
fields above. `mode: "raw"` is an unchannelized capture. Example:

```json
{"format_version": 2, "run_id": 8, "mode": "raw", "center_frequency_hz": 1090000000,
 "input_sample_rate_hz": 8000000, "wire_encoding": "ci12_packed_le"}
```

## I1. Recordings on disk (SigMF)

A recording is a **directory** holding:
- `run.json`;
- one SigMF pair per stream, named `rx{rx}_ch{channel:03d}`, for example
  `rx1_ch005.sigmf-meta` / `.sigmf-data`.

The data is always `ci16_le`: I0 Q0 I1 Q1 …, in ADC counts, with no
header or padding. This holds whatever the wire encoding was. ci8 values
are multiplied by 16 back to ADC units. A raw stream is stored as local
channel 0 (`ch000`), while the wire uses channel 0xFFFF.

| Field | Meaning |
|---|---|
| `core:datatype`, `core:sample_rate` | `ci16_le`, pairs/s in this file |
| `pluto:run_id`, `pluto:rx_id`, `pluto:channel_id` | Identity (channel 0 for raw) |
| `pluto:wire_version`, `pluto:wire_channel_id`, `pluto:upstream_loss_flags` | Set when recorded from UDP |
| `pluto:source`, `pluto:wire_encoding`, `pluto:adc_bits` | `synthetic` / `udp` / `pyadi-iio`, run encoding, real resolution |
| `pluto:generator` | Synthetic scene parameters |
| `pluto:hardware` | Model, serial, firmware, silicon ID, LO range, refclk source, IIO attribute dump |
| `pluto:receiver` | This RX's gain mode, gain, RF port, bandwidth, bias-tee readback |
| `pluto:capture` | Radio timings and overflow statistics |
| `pluto:missing_samples` | Samples lost inside the file |
| `captures[]` | `core:sample_start` (file position), `core:global_index` (stream index), `core:frequency` |

`core:extensions` declares `{"name": "pluto", "version": "1.0.0",
"optional": true}`. Unknown readbacks are null or omitted.

**Gaps.** Lost samples are not written. If pairs 256–511 were lost, the
next capture entry has `core:sample_start` 256 and `core:global_index`
512. The same index on rx0 and rx1 is the same instant, because the AD9361
samples both chains on one clock. Align streams by global index before
correlating them.

## I3. UDP stream

Default port **50000**. Each datagram has a 24-byte header,
`struct.Struct("<BBBBHHIIQ")`, little-endian, followed by samples from a
single stream.

| Offset | Type | Field |
|---|---|---|
| 0 | u8 | `version` = **2** (the same layout was v1 in the first draft; v1 packets are rejected) |
| 1 | u8 | `sample_format`: 0 = ci16_le, 1 = ci8, 2 = ci12_packed_le |
| 2 | u8 | `rx_id` |
| 3 | u8 | `flags`: bit 0 = known loss upstream of packetization; other bits must be 0 |
| 4 | u16 | `channel_id`: FM bin, or 0xFFFF for raw wideband |
| 6 | u16 | `num_samples` (> 0) |
| 8 | u32 | `run_id` |
| 12 | u32 | `seq`, from 0 per stream, wraps mod 2³² |
| 16 | u64 | `first_sample_index`, shared time origin across receivers |
| 24 | bytes | exactly `num_samples × bytes_per_pair` |

| Encoding | Bytes/pair | Rule |
|---|---:|---|
| `ci16_le` | 4 | int16 I then Q |
| `ci8` | 2 | int8 I then Q, `clip(floor(x/16 + 0.5), −128, 127)` of the 12-bit count; ×16 on read |
| `ci12_packed_le` | 3 | I in bits 0–11, Q in bits 12–23 of a 24-bit LE word; sign-extend; packets carry a multiple of 4 pairs |

- **Packet size:** the default is 256 pairs. At a 1500-byte MTU the most
  that fits is 362 (ci16), 724 (ci8) or 480 (ci12).
- **Malformed packets** (bad version, format, flags, count or length) are
  dropped and counted before any sample is saved.
- **Starting a new encoding** means a new run ID.

Test vector: the third packet of run 7, RX 1, bin 5, from sample 512,
holding (1, −1) and (−2048, 2047). This is `TEAM_PACKET_HEX` in
`tests/test_link.py`:

```
0200010005000200070000000200000000020000000000000100ffff00f8ff07
```

## First team test (no radio needed)

This simulates two receivers sending UDP, with one packet dropped. The
receiving side (A) must detect the loss, and the radar side (C) must
locate the gap in the recording.

```sh
uv run pluto-send --write-run run.json --seconds 0 --dest 127.0.0.1:9    # just write the run file
uv run pluto-recv --run run.json --out captures/team --idle 2 &
uv run pluto-send --run run.json --dest 127.0.0.1:50000 --seconds 0.05 --drop 1:5:3
```

Expected result: `captures/team/rx1_ch005` has the gap [768, 1024), and
the other three streams have no gaps. The same test passes with
Oviyan's `pluto-receive` and `pluto-send` at either end.

## History

- 2026-12-03: Oviyan proposed a 20-byte header.
- 2026-12-19: Advay's draft v1 moved to 24 bytes with `sample_format`, and
  added the `plutoch:` namespace.
- 2026-12-20/21: the team agreed on the 24-byte header, numbered
  **version 2**. Everything else follows Oviyan's branch: run
  directories, `rx{N}_ch{NNN}` names, the `pluto:` namespace, ci16-only
  files and JSON v2 raw runs.
