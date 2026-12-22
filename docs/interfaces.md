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

* **JSON v1** is [this complete FM example](examples/fm/run.json). It uses
  `ci16_le` unless `wire_encoding` explicitly selects another encoding.
  The `receivers` list gives the reference and surveillance roles for the
  two-receiver example. `center_frequency_hz` is the radio LO.
  `input_sample_rate_hz / num_bins` gives the bin spacing, 200 kHz in
  the example. Multiply spacing by `oversampling_factor` to get
  `output_sample_rate_hz`, 400,000 pairs/s per stream here. The factor
  must divide the bin count.
* `selected_channels` lists unique `channel_id` values and their absolute
  `center_frequency_hz`. Bin `k` is offset from the LO by `k` spacings
  if `2*k < num_bins`, otherwise `k - num_bins` spacings. At 98.1 MHz,
  bins 5 and 123 map to 99.1 and 97.1 MHz. IDs are bin numbers, independent
  of list order. `Run.load(path)` checks these relationships.
* **JSON v2** requires `mode` and `wire_encoding` in the run file.
  `mode: fm` keeps the same FM fields. For `mode: raw` use the
  [raw example](examples/raw/run.json). It has channel 0 at the radio LO
  and the input rate, with no binning. The capture tool writes this raw
  profile with `ci16_le`. The JSON schema version is independent of the
  UDP version. Both profiles use the same packet header below.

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
| `global.pluto:run_id`, `pluto:rx_id`, `pluto:channel_id` | Run, receiver and local channel (0 for raw files) |
| `global.pluto:wire_version`, `pluto:wire_channel_id`, `pluto:upstream_loss_flags` | UDP version, transmitted channel ID and count of accepted packets reporting upstream loss |
| `global.pluto:source`, `pluto:wire_encoding` | Synthetic, UDP or pyadi-iio source and run encoding |
| `global.pluto:generator`, `pluto:adc_bits` | Synthetic offsets, delay, phase, noise, seed and precision |
| `global.pluto:hardware` | Model, serial, firmware, context, LO range, RF bandwidth and extra settings for radio recordings |
| `global.pluto:receiver` | Radio gain mode, gain in dB, selected RF port and bias tee readback if available |
| `global.pluto:capture` | Radio timings, readback and overflow statistics |
| `captures[]` | `core:frequency`, file position `core:sample_start` and original position `core:global_index` |

`pluto` is an optional project extension. Source-specific fields are omitted
when inapplicable. Unknown readbacks can be null. Gain is a snapshot, so an
automatic gain mode may change it during the capture. Radio metadata belongs
with the source recording. The receiver still needs the run file for sample
rate and tuning frequency. Keep the original metadata alongside any replay.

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

The default destination is UDP/IPv4 port **50000**. Each packet carries a
24-byte header (`struct.Struct("<BBBBHHIIQ")` in Python) and samples from
one stream. All multi-byte fields are little-endian.

| Byte offset | Type | Value |
|---|---|---|
| 0 | u8 | `version`, 2 by default or 1 for the 24-byte draft |
| 1 | u8 | `sample_format`, 0 = ci16_le, 1 = ci8, 2 = ci12_packed_le |
| 2 | u8 | `rx_id`, 0 or 1 |
| 3 | u8 | `flags`, bit 0 signals known loss before packetization. Remaining bits must be zero |
| 4 | u16 | `channel_id`, FM bin or `0xFFFF` for raw wideband |
| 6 | u16 | `num_samples`, positive count of IQ pairs in this packet |
| 8 | u32 | `run_id`, shared by the experiment |
| 12 | u32 | `seq`, starts at 0 per stream, wraps modulo 2³² |
| 16 | u64 | `first_sample_index`, first output sample in this packet, shared time origin across receivers |
| 24 | bytes | Exactly `num_samples × bytes_per_pair` bytes of IQ data |

[Example datagram](examples/packet.hex) is the third packet of run 7,
RX 1, bin 5, starting at sample 512. It contains two `ci16_le` pairs
(1, −1) and (−2048, 2047). FM bin 0 stays distinct from raw wideband.
On disk raw data keeps its `ch000` filename for compatibility.

| `wire_encoding` | Bytes/pair | Rule |
|---|---:|---|
| `ci16_le` | 4 | Signed I then signed Q, full int16 range |
| `ci8` | 2 | Signed int8 I then Q. Encode each count x as `clip(floor(x / 16 + 0.5), -128, 127)`. Multiply by 16 to restore ADC units in our ci16_le files |
| `ci12_packed_le` | 3 | Low 12 bits I, high 12 bits Q of one little-endian 24-bit word. Sign-extend each on read |

Both narrow formats require counts from −2048 through 2047. Packed 12-bit
is lossless in this range. The 8-bit path rounds and saturates, with up
to 15 counts of error at the positive limit. Use `--bits 12` to generate
synthetic data for an ADC comparison.

The default packet carries 256 pairs. `--packet-samples` can select a
different count. For a 1500-byte IPv4 MTU, subtract 20 IP, 8 UDP and 24 I3
bytes. The remaining 1448 bytes fit up to 362 ci16, 724 ci8 or 480 packed
ci12 pairs. Set `--mtu` to match the path when using larger packets. A final
packet may be short. Packed ci12 always uses groups of four pairs for
32-bit alignment. The sender rejects an unaligned block or total sample
count before sending anything. Only synthetic benchmark trials round the
requested total up to a whole group.

The receiver compares every packet with the configured version and encoding,
including the first packet. Incorrect counts, lengths, flags, formats or
versions are dropped before any samples are saved. `format_mismatches` and
`version_mismatches` are subsets of `malformed`. A run or stream outside the
expected set counts as `foreign`. Start a new run ID when changing encoding.

The receiver queues up to 32 future packets per stream before advancing past
a gap. It flushes pending packets on idle timeout. Recent duplicates and
older late packets are counted separately. `missing_packets` counts sequence
gaps observed before a later packet. `--expected-samples` also exposes
trailing loss and a completely absent stream in `missing_samples`. With no
matching packets at all the receiver times out. Replay requires equal-length
continuous streams starting at zero and checks the recorded wire encoding
against the run file when present.

### Exchanging packets with Adi's draft

Both tools default to I3 version 2 so a sender using our retired 20-byte
version 1 cannot be confused with the updated layout. Adi's
[link-tools implementation](https://github.com/AamindMandragora/pluto-channelizer/blob/b332f0f/host/pluto_channelizer/wire.py)
uses the same 24-byte layout with version byte 1. Select `--wire-version 1`
on this branch when talking to that implementation. There is no automatic
fallback or 20-byte decoder. Keep legacy traffic off the draft port.

Use the same [FM run file](examples/fm/run.json) on both sides. For a
localhost test, run the receiver first in the appropriate environment.

| Direction | Receiver | Sender |
|---|---|---|
| Adi → Section A | `pluto-receive run.json --wire-version 1 --initial-ms 60000` | `pluto-fake-send --run run.json --format ci16` |
| Section A → Adi | `pluto-recv --run run.json` | `pluto-send run.json --wire-version 1 --traffic-samples 1024` |

For narrower feeds set `wire_encoding` in the shared file and choose
the matching `--format ci8` or `--format ci12` on Adi's sender.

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

Replace `--drop` with `--duplicate`, `--reorder` or `--upstream-loss`.
Each takes RX, local channel and sequence. Omit the option for a clean replay.
`--upstream-loss` skips a sample block before assigning a packet number and
flags the next packet. Its index jumps but its sequence is contiguous.
Expect one `upstream_loss_flags` event and zero `missing_packets` in this
case. The sample gap is recorded independently in `missing_samples`.
The receiver stops after 500 ms of idle time by default. Increase `--idle-ms`
for slow senders. The complete automated example is `python scripts/demo.py`.
