# IQ recording and streaming interfaces

A **sample** here is a complex pair (I, Q). One **stream** is one receiver
and one channel. Two receivers listening to two stations produce four streams.
All indices and counts are in pairs per stream. Frequencies and rates are
integer Hz. RX IDs are zero-based, so `rx0` means the first physical receiver.

## Run description and I2

Give the sender and receiver the same `run.json` before transmitting. Allocate
a new unsigned 32-bit `run_id` for each acquisition or settings change.
The ID links packets to metadata even when the network reorders them.
Use `--receivers 1` or `--receivers 2` consistently at both ends (default 2).

* **Team v1** is [this complete FM example](examples/fm/run.json). It uses
  `ci16_le` throughout. `center_frequency_hz` is the radio LO.
  `input_sample_rate_hz / num_bins` gives the bin spacing, 200 kHz in
  the example. Multiply spacing by `oversampling_factor` to get
  `output_sample_rate_hz`, 400,000 pairs/s per stream here. The factor
  must divide the bin count.
* `selected_channels` lists unique `channel_id` values and their absolute
  `center_frequency_hz`. Bin `k` is offset from the LO by `k` spacings
  if `2*k < num_bins`, otherwise `k - num_bins` spacings. At 98.1 MHz,
  bins 5 and 123 map to 99.1 and 97.1 MHz. IDs are bin numbers, independent
  of list order. `Run.load(path)` checks these relationships.
* **Optional Section A v2** adds `mode` and `wire_encoding` to the run file.
  `mode: fm` keeps the same FM fields. For `mode: raw` use the
  [raw example](examples/raw/run.json). It has channel 0 at the radio LO
  and the input rate, with no binning. The capture tool writes this raw
  profile with `ci16_le`. Both profiles use the same packet header below.
  Confirm v2 support on each endpoint before using it with another project.

## I1 · Files on disk

Each new directory has `run.json` and one [SigMF](https://sigmf.org/)
pair per stream. For example, `rx1_ch005.sigmf-data` contains
`I0 Q0 I1 Q1 ...`, signed 16-bit little-endian values (4 bytes per pair).
There are no file headers or padding in the data. `rx1_ch005.sigmf-meta`
has `global`, `captures` and `annotations`. The storage format stays the
same for every wire encoding.

| Location | Meaning |
|---|---|
| `global.core:datatype`, `core:sample_rate` | `ci16_le`, pairs/s in this file |
| `global.pluto:run_id`, `pluto:rx_id`, `pluto:channel_id` | Identity, repeated in the packet header |
| `global.pluto:source`, `pluto:wire_encoding` | Synthetic, UDP or pyadi-iio source and run encoding |
| `global.pluto:generator`, `pluto:adc_bits` | Synthetic offsets, delay, phase, noise, seed and precision |
| `global.pluto:hardware` | Model, serial, firmware, context, LO range, RF bandwidth and extra settings for radio recordings |
| `global.pluto:receiver` | Radio gain mode, gain in dB, selected RF port and bias tee readback if available |
| `global.pluto:capture` | Radio timings, readback and overflow statistics |
| `captures[]` | `core:frequency`, file position `core:sample_start` and original position `core:global_index` |

`pluto` is an optional project extension. Source-specific fields are omitted
when inapplicable. Unknown readbacks can be null. Gain is a snapshot, so an
automatic gain mode may change it during the capture. Radio metadata belongs
with the source recording. The UDP header carries only the run ID and stream
coordinates. Keep the original metadata alongside any replay.

After a UDP gap we store only received samples. If pairs 256–511 were lost,
the next capture entry starts at file position 256 with global index 512.
Align streams by global index before correlating them. See `stats.json`
and `pluto:missing_samples` for loss, including trailing loss if the sender
length was supplied. Radio overflow flags alone cannot locate a gap.

```python
from pluto_channelizer.sigmf_io import read_iq

iq, meta = read_iq("captures/in/rx0_ch005")  # memory-mapped (N, 2)
z = iq[:1024, 0] + 1j * iq[:1024, 1]
print(meta["captures"])
```

## I3 · UDP payload

UDP/IPv4 port 5000 by default. All integers are little-endian. The header is
20 bytes, equivalent to Python `struct.Struct("<BBHIIQ")`. Follow it with
1–256 whole IQ pairs for a single stream. The last packet may be short.

| Byte offset | Type | Value |
|---|---|---|
| 0 | u8 | Header version 1 |
| 1 | u8 | RX ID, 0 or 1 |
| 2 | u16 | Channel ID |
| 4 | u32 | Run ID |
| 8 | u32 | Packet sequence starting at 0 per stream, wrapping modulo 2³² |
| 12 | u64 | First output sample index in this packet, shared time origin across receivers |
| 20 | bytes | IQ pairs, count inferred from remaining length and run encoding |

[Example datagram](examples/packet.hex) is the third packet of run 7,
RX 1, bin 5, starting at sample 512. It ends with (1, −1), (−2048, 2047).
The header contains no encoding tag. A mismatched run file can silently
change how a payload is interpreted. Never reuse an ID across encodings.

| `wire_encoding` | Bytes/pair | Rule |
|---|---:|---|
| `ci16_le` | 4 | Signed I then signed Q, full int16 range |
| `ci12_packed_le` | 3 | Low 12 bits I, high 12 bits Q of one little-endian 24-bit word. Sign-extend each on read |
| `ci8` | 2 | Keep the upper eight bits of each signed 12-bit count, I then Q. Multiply signed bytes by 16 on read |

Both narrow formats require counts from −2048 through 2047. Packed 12-bit
is lossless in this range. The 8-bit path discards four low bits and can
change each component by up to 15 counts. The generator's `--bits` controls
amplitude and quantization independently of encoding. Use `--bits 12` for
the ADC comparison.

The receiver queues up to 32 future packets per stream before advancing past
a gap. It flushes pending packets on idle timeout. Recent duplicates and
older late packets are counted separately. `missing_packets` counts sequence
gaps observed before a later packet. `--expected-samples` also exposes
trailing loss and a completely absent stream in `missing_samples`. With no
matching packets at all the receiver times out. Replay requires equal-length
continuous streams starting at zero.

## Try the interfaces separately

After the [build](../README.md#section-a--try-the-stream-without-a-board),
run each recording command with a new output directory. Generate a wideband
test signal with two offsets for DSP work, or simulate already separated
stations for transport tests. Neither command runs a channelizer.

```sh
pluto-generate captures/wide --sample-rate 25600000 --center-frequency 98100000 \
  --tone=-1000000 --fm 1000000 --samples 65536 --delay 7 --phase 20 --noise 1 --seed 421
pluto-generate captures/in --config docs/examples/fm/run.json --samples 1024 --fm 0
pluto-receive captures/in/run.json --output captures/out --expected-samples 1024 --initial-ms 60000
```

Once the receiver is listening, run this in a second terminal at the repository root.

```sh
.venv/bin/pluto-send captures/in/run.json --drop 1 5 1 --mbps 5
```

Replace `--drop` with `--duplicate` or `--reorder` to inject other faults.
Each takes RX, channel and sequence. Omit the option for a clean replay.
The receiver stops after 500 ms of idle time by default. Increase `--idle-ms`
for slow senders. The complete automated example is `python scripts/demo.py`.
