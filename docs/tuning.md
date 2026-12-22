# Throughput and latency tuning

The question for Section A is how many IQ pairs per second **each receiver**
can deliver reliably, and at what delay. Scope every number to a path.
These are different experiments.

| Path | What it tests |
|---|---|
| `pluto-bench` | C++ sender → local UDP stack → C++ receiver, synthetic payload |
| `pluto-send` → `pluto-receive` on two machines | Host NIC and network with the same packet format, optional disk I/O |
| `iperf3` from the board | TCP performance without radio capture |
| `pluto-capture` | AD9361 → programmable logic → DMA → IIO → board's `iiod` → host libiio → pyadi-iio, optional SigMF writes |

The proposed I3 UDP stream and the radio's existing IIO stream use different
protocols. Packing before a network transfer requires support on its sending
end. Packing a recording on the host cannot increase the board's IIO rate.

## Run the local experiments

Build the [Section A tools](../README.md) and activate the virtual environment.
Use a fresh output directory each time. All rates use decimal units and count
IQ payload only. For example, two receivers × 8 MSPS × 4 bytes/pair =
64 MB/s or 512 Mb/s before packet headers. With 12-bit packing this becomes
48 MB/s, and with lossy 8-bit samples it becomes 32 MB/s.

```sh
pluto-bench captures/loopback-comparison --rates 100 400 600 800 --strategies poll drain --repeat 3 --seconds 1 --plot
pluto-bench captures/dual-16bit --rates 150 200 250 300 350 400 --encodings ci16_le --repeat 3 --seconds 2
pluto-bench captures/same-sample-rate --msps 4 6 8 10 --repeat 3 --seconds 2 --plot
pluto-bench captures/large-buffer --msps 6 8 --encodings ci16_le ci12_packed_le --buffer-bytes 2097152 --repeat 3 --seconds 2
```

* `--rates` holds aggregate Mb/s constant. Narrower formats then send more
  packets per second. `--msps` holds pairs/s per receiver constant, the
  fairer way to evaluate a radio feed. Also try `--receivers 1 2` and
  `--blocks 64 128 256`. Each combination gets a separate CSV row.
* The sender packs synthetic 12-bit counts and paces against a monotonic
  clock, spinning for short waits. `poll` waits before every packet.
  `drain` keeps receiving until the socket is empty. The receiver validates
  headers and orders samples. The default discard mode skips disk writes and decoding.
  `codecs.json` measures conversions separately, including memory allocation.
* `environment.json` describes the run. `results.csv` includes actual
  socket buffer size, sender/receiver payload rates, aggregate MSPS,
  slowest receiver MSPS, CPU time as percent of one core, losses and
  timing. A target sets the sample count.
  If sending stalls, the run can last longer. Rates use the longer of the
  send interval and the first-to-last receive interval.
* By default every 32nd sequence per stream is timed just before send and just after
  receive using one host clock. p50 and p99 include host scheduling and
  queuing for delivered packets only. A sample index tells us relative
  signal time. It cannot measure one-way latency across machines by itself.

## Stream A tools

All speak the interfaces in `docs/interfaces.md`.

```sh
uv run pluto-synth --out captures/synth --seconds 1 --wideband --channels  # A1: SigMF test input
uv run pluto-recv --run run1.json --out captures/rx                        # A2: receive I3, count loss/lag
uv run pluto-fake-send --write-run run1.json --seconds 10                       # fake board, real-time
uv run pluto-fake-send --max-rate --pool 64 --seconds 20                        # stress: replayed payloads
uv run pluto-fake-send --drop 1:5:100                                           # drop rx 1, ch 5, seq 100
```

The receiver reports per-stream lost packets and the exact missing sample
ranges, kernel UDP drops (`RcvbufErrors`, system-wide) and arrival-lag
spread against the sample clock (only meaningful when the sender is paced
in real time).

## Results log

| Date | Change | MSPS sustained | Notes |
|---|---|---|---|
| 2026-12 | Prof. Lariviere's observation, Pluto+ → host over GbE, method not yet known | ~12.5 (≈50 MB/s, 400 Mb/s) | Reported as the current practical ceiling; he attributes it to the board's network path. Confirm how it was measured (tool, buffer size, 1 or 2 RX) and re-measure from a lab host (see `docs/board.md`, remote access). |
| 2026-12-19 | Baseline, host loopback only (no NIC, no board): Python `pluto-recv`, 32 MB SO_RCVBUF, 4 streams × 256 ci16/pkt, `pluto-fake-send --max-rate --pool 64` | ~25 (≈100k pkts/s received) | Intel Core Ultra 7 258V laptop. Sender hit 145k pkts/s; receiver lost 40,468 of 125,000, exactly equal to kernel RcvbufErrors. Real-time 2 RX × 2 ch (6.25k pkts/s): 0 loss, lag spread 13 ms (mostly the Python sender's pacing). Need for 8 ch × 2 RX: 25k pkts/s. |
## Recording benchmarks

Start with a small local test. This command writes the two SigMF streams
and checks the retained samples against a known pattern.

```sh
pluto-bench captures/record-smoke --record --keep-recordings --msps 0.5 \
  --encodings ci12_packed_le --blocks 480 --strategies poll --seconds 0.2
```

To repeat the one-second hft02 comparison on Linux, verify the CPU IDs
with `taskset -pc $$` and `lscpu -e=CPU,CORE,SOCKET`. Choose two allowed
CPUs on different physical cores. Replace 1 and 2 below if needed.

```sh
nice -n 10 pluto-bench captures/record-affinity --record --msps 12.5 \
  --encodings ci12_packed_le --receivers 2 --blocks 480 --strategies poll \
  --warmup-ms 50 --tx-cpu 1 --rx-cpu 2 --compare-auto \
  --seconds 1 --repeat 2 --fresh-process --trace-stride 1
```

* **Startup.** Recording defaults to a 50 ms delay. The benchmark queues
  one loopback packet with a separate run ID, waits for the receiver to
  consume it, then pauses once before sending the measured data. The probe
  is excluded from the recording and counters. `--warmup-ms 0 50` tests
  both delays with the same probe. For discard runs, omitting the option
  preserves the original immediate start without a probe.
* **Placement.** Automatic scheduling works on macOS and Linux.
  `--tx-cpu` and `--rx-cpu` independently pin the benchmark threads on Linux
  and restore their previous affinity on exit. `--compare-auto` adds
  unpinned trials. Repetitions alternate the order of the delay and
  placement combinations. `--fresh-process` starts a new interpreter for
  each trial. `--trace-stride 1` timestamps every packet, increasing CPU
  and memory use compared with the default stride of 32.
* **Recording.** The receiver writes `ci16_le` files for every wire
  encoding. Storage per trial is four bytes × pairs per RX × RX count.
  The verifier reads each stream back and checks the sample rate, stream
  identity, segment layout, counts and retained I/Q values. For `ci8`
  it compares against the expected quantized values. A mismatch stops
  the run. Missing samples remain visible in the report even when all
  retained samples pass verification. By default each trial cleans up its
  temporary files before the next one. `--keep-recordings` keeps each
  verified run under `recordings/run-NNNN/`, including its `stats.json`.
* **Reporting.** Open `report.md` for the comparison and command.
  `summary.csv` groups repeated settings and reports median rates, CPU and
  latency alongside total losses and verified pairs. `results.csv` keeps
  each trial, including `first_us` when the first sent packet arrived first.
  `startup_lost_samples` covers the first 20 ms of intended sample time
  across both receivers, or the full trial if shorter. `later_lost_samples`
  covers the rest. Both fields are blank in discard mode. The split uses
  SigMF indices, independent of trace sampling. With matplotlib installed,
  `loopback.png` is generated automatically. Use `--no-plot` to skip it or
  `--plot` to require the dependency.

The synthetic pattern repeats every packet. Sequence and sample counters
track continuity. The value check detects incorrect decoding but identical
payloads cannot distinguish a swap of two otherwise identical packets.
Timing excludes the probe, warm-up, idle timeout and verification.

## Linux loopback · 2026-12-21

**Packet size without recording.** On hft02,
both packet sizes delivered 600 Mb/s of packed 12-bit IQ with no gaps in
three 15-second runs each. Increasing the block from 360 to 480 pairs cut
median receiver CPU by 12 percentage points (23% relative). The median
of the per-run p99 delays rose by 0.39 µs.

| Pairs per packet | Packets/s, both RX | RX CPU (% of one logical core) | p50 µs | p99 µs | Missing pairs |
|---:|---:|---:|---:|---:|---:|
| 360 | 69,444 | 52.4 | 10.29 | 17.75 | 0 |
| 480 | 52,083 | 40.4 | 10.44 | 18.14 | 0 |

![Receiver CPU was lower with 480 pairs in all three rounds. Both sizes had p99 transport delays around 18 microseconds.](results/2026-12-21-linux-packets.png)

Each receiver produces 12.5 million IQ pairs/s. Filling a block at that
rate takes 28.8 µs for 360 pairs and 38.4 µs for 480. That extra 9.6 µs
matters for live processing and falls outside the plotted transport times.
A full 480-pair packet occupies 1,492 bytes at the IPv4 layer (1,440 IQ,
24 I3, 8 UDP, 20 IPv4).

### Reproduce the six runs

The host used two Xeon E5-2643 v3 CPUs, Linux 5.15.0-176-generic x86_64,
Python 3.12.16 and commit `21cbc1b` (I3 v2). Each round ran 360 first,
then 480, using the default 212,992-byte receive buffer. CPU percentages
cover the receiver thread alone. The paced sender used about one more core.

```sh
nice -n 10 pluto-bench captures/linux-sustained-replay --msps 12.5 \
  --encodings ci12_packed_le --receivers 2 --blocks 360 480 \
  --strategies poll --repeat 3 --seconds 15
```

### What the other sweeps establish

[All 100 trials](results/2026-12-21-linux-loopback.csv) account for
6,289,625,000 synthetic IQ pairs. Every trial reported zero lost packets,
missing pairs, duplicates, reordered packets and invalid packets. Use
`sweep` and `run_id` together to identify a trial. A blank
`requested_buffer_bytes` means the OS default. `buffer_bytes` records the
size read back from the socket.

| Comparison | Trials | Observation |
|---|---:|---|
| 16-bit rate sweeps, 1 s | 25 | The highest target was 1,000 Mb/s. Median received payload there was 999.99 Mb/s on loopback. |
| Encoding, 1 s | 27 | At 12.5 MSPS per RX, 16-bit, packed 12-bit and 8-bit used 800, 600 and 400 Mb/s respectively. Only 8-bit reduced precision. |
| Packet size, 2 s | 12 | With `drain`, median RX CPU fell from 74.6% at 128 pairs to 39.4% at 480. |
| Receive strategy, 2 s | 18 | At 480 pairs, `poll` used 38.5% versus 45.0% for `drain`. The p99 medians were 13.36 and 12.69 µs. |
| Packet size, 15 s | 6 | See the matched rounds above. |
| Socket buffer, 5 s | 12 | All four reported sizes (64, 128, 208 and 416 KiB) handled 600 Mb/s. Keep the default for the next comparison. |

The 1,000 Mb/s result excludes headers and never traversed a physical
interface. These 100 trials measured reception without recording.

### Recording startup on hft02

**Giving the receiver 50 ms before transmission produced four complete
200 ms recordings.** Starting immediately produced one complete recording
in four attempts. Each attempt sent 5 million IQ pairs across two streams.

| Extra delay before sending | Complete runs | Socket drops | Missing IQ in first 20 ms | Missing IQ in remaining 180 ms | Loss overall |
|---|---:|---:|---:|---:|---:|
| 0 ms | 1/4 | 682 | 315,360 | 12,000 | 1.637% |
| 50 ms | 4/4 | 0 | 0 | 0 | 0% |

The first tenth of the stream accounted for 96.3% of missing pairs.
In the fourth immediate-start trial the first 20 ms were intact, then
25 packets went missing. Check the whole recording even when startup
looks clean. The delay was a one-time pause before the first data packet.
Its minimum effective value remains unknown.

The [16 diagnostic trials](results/2026-12-21-linux-startup.csv) came
from two separate experiments. Each ran in a fresh process at `nice -n 10`
with `poll`, 480 pairs per packet, packed 12-bit IQ and 12.5 MSPS per RX.
The sender waited until the receiver consumed a probe with a different run
ID. Both threads traced every data packet. The window boundaries follow
the original sample indices, including any packet that crosses 20 ms.

* **Core placement, 20 ms.** In two trials per condition, assigning the
  sender and receiver to CPUs 1 and 2 on separate physical cores reduced
  aggregate loss from 53.184% to 0.192% with recording off and from
  61.392% to 44.208% with recording on. The blank later window is outside
  the test duration.
* **Start delay, 200 ms.** Both threads kept the same CPU assignments
  across all eight recordings. Median receiver time waiting to run during
  the measured send interval fell from 7.609 ms to about 0.020 ms with
  the delay. File sizes matched received counts at four bytes per pair.

### One-second recording check

With the same probe and 50 ms pause, both automatic and pinned
placement delivered all expected samples in [four one-second trials](results/2026-12-21-linux-recording.csv).
Each trial started in a fresh process. The order was automatic, pinned,
pinned, automatic. The pinned trials used CPU 1 for TX and CPU 2 for RX.

| CPU placement | Complete runs | Received payload per run | Verified IQ pairs across runs | Missing pairs |
|---|---:|---:|---:|---:|
| Automatic | 2/2 | 600.01 Mb/s | 50,000,000 | 0 |
| Separate cores | 2/2 | 600.01 Mb/s | 50,000,000 | 0 |

Each file contained 12.5 million pairs. The check reopened both SigMF
recordings, checked the receiver IDs and sample rates, and compared every
saved I and Q value with the repeating synthetic packet pattern. All
four runs had zero gaps in both the first 20 ms and the remaining 980 ms.
The rate uses the longer of the send and receive intervals and excludes
the startup pause, idle timeout and file verification. With two runs per
setting, these results leave the effect of affinity on longer runs open.

At 600 Mb/s, packed input is 75 MB/s and the two `ci16_le` files together
need 100 MB/s. Short writes can finish in the OS page cache. Longer
recordings and a separate two-host NIC test are still needed to evaluate
sustained storage and physical network performance.

### Five-second timestamp allocation experiment on hft02

**Reserving timestamp storage on both sides produced six complete runs
out of six.** With the same timing coverage and growing vectors, all six
runs lost packets. The hypothesis was that expanding a C++ vector and
copying earlier timestamps during streaming could stall either packet loop.

| Mode | Timestamp storage | Stride | Complete | Lost packets | Missing IQ pairs | Verified IQ pairs |
|---|---|---:|---:|---:|---:|---:|
| Discard | Grow as needed | 1 | 0/3 | 591 | 283,680 | — |
| Discard | Reserve up front | 1 | 3/3 | 0 | 0 | — |
| Discard | Grow as needed | 32 | 3/3 | 0 | 0 | — |
| Record | Grow as needed | 1 | 0/3 | 529 | 253,920 | 374,746,080 |
| Record | Reserve up front | 1 | 3/3 | 0 | 0 | 375,000,000 |
| Record | Grow as needed | 32 | 2/3 | 23 | 11,040 | 374,988,960 |

The [18 trials in execution order](results/2026-12-21-linux-trace.csv)
used a temporary build of `4ce3fd5`. In each mode, three rounds rotated
the starting condition. Each trial ran in a fresh process at `nice -n 10`
with TX on CPU 1, RX on CPU 2, a 50 ms pause after the probe, `poll`,
and the default socket buffer. The sender generated 62,500,000 packed
12-bit IQ pairs for each receiver at 12.5 MSPS, with up to 480 pairs
per packet (600 Mb/s combined).
The reserved variant called `trace.reserve(260418)` before both loops.
Rates in the CSV are rounded to two decimal places. Blank recording fields
mean the trial discarded payloads.

All recorded losses occurred after the first 20 ms. No invalid packets
were observed. Stride 32 reported 8,140 matched timestamps even in the
trial that lost 23 packets. Always check sequence and sample counters
for loss. This comparison changed both vectors together and did not time
individual allocations. It cannot identify which side stalled or establish
a lossless rate on other hosts, the physical NIC or the radio.

### Repeat with dynamic trace sizing

The benchmark now reserves timestamps for **both** full and sampled
tracing. For each stream, round the pair count up to whole packets, then
round the packet count up to a whole number of stride intervals. Sequence
zero counts, including after each 32-bit wrap. Multiply by the number of
streams. For the experiment above, each stream ends in a 160-pair packet.
The total is 260,418 slots per side at stride 1 or 8,140 at stride 32.
`results.csv` reports `tx_trace_reserved`, `rx_trace_reserved` and the
actual number of matched timestamps in `latency_count`.

Each side has a budget of 1,048,576 timestamps. Larger benchmark sweeps
fail before creating output so the user can increase `--trace-stride`
or shorten the trial. Python also needs memory for converted tuples and
latency calculations. The lower-level receiver skips reservation if the
packet size or length is unknown. It continues counting and recording IQ
after the budget fills and reports skipped timestamps as `trace_omitted`.
The benchmark rejects incomplete timing traces.

Rebuild the native extension after pulling. With CPUs 1 and 2 available,
run the following on hft02 when lightly loaded.

```sh
nice -n 10 pluto-bench captures/trace-record-5s --record --msps 12.5 \
  --encodings ci12_packed_le --receivers 2 --blocks 480 --strategies poll \
  --warmup-ms 50 --tx-cpu 1 --rx-cpu 2 --seconds 5 --repeat 3 \
  --fresh-process --trace-stride 1 --no-plot
cat captures/trace-record-5s/results.csv
```

Check each row for 260,418 reserved slots per side, 260,418 matched
timestamps, 125,000,000 verified pairs and zero missing, invalid,
duplicate or reordered packets. Each trial writes up to 500 MB temporarily.
If all three pass, repeat with a fresh output path and `--seconds 15`.
Expect 781,250 slots on each side, 375,000,000 verified pairs and up to
1.5 GB of temporary recording per trial. These runs exercise the new
implementation separately from the fixed reservation experiment above.

### Why move file writes off the receiver?

On hft02 at 600 Mb/s, the first three five-second recordings with dynamic
trace sizing lost 105, 0 and 0 packets. All eight follow-up five-second
trials passed with either the default socket buffer or twice that size.
In four 15-second runs the default buffer lost 6,998 packets in one run
and zero in the other. Both larger-buffer runs passed. These samples are
too small to identify a reliable buffer size.

We kept the default 212,992-byte socket buffer and timed packet arrivals.
The sender generated a combined 25 million IQ pairs/s with the
settings below. Each missing packet matched a socket drop in the totals.

| 15 s trial | Lost packets | Longest RX interval (ms) | First loss in trial (ms) |
|---|---:|---:|---:|
| Record | 383 | 8.847 | 5,001.211 |
| Discard | 0 | 1.347 | — |
| Discard | 0 | 0.837 | — |
| Record | 63 | 2.225 | 326.974 |

A temporary build then measured time inside synchronous file writes. In
one 15-second recording the longest RX interval was 3.005 ms. A write
occupied 2.992 ms of that interval. The first missing packet was sent
1.794 ms into the interval, during that write. All 79 missing packets
matched socket drops. The second recording had no gaps and a longest
write of 0.424 ms. These elapsed times include any time the OS descheduled
the thread. They cannot establish physical disk latency.

### Compare synchronous and asynchronous recording

With the Section A virtual environment installed, run
`sh scripts/compare_writers.sh` from the repository root on a lightly
loaded hft02. The script builds the module, tests it, then runs this
loopback comparison in a fresh output directory.

```sh
nice -n 10 pluto-bench captures/writers-15s --record --writer both \
  --ring-mib 16 --writer-cpu 3 --tx-cpu 1 --rx-cpu 2 --msps 12.5 \
  --encodings ci12_packed_le --receivers 2 --blocks 480 --strategies poll \
  --warmup-ms 50 --seconds 15 --repeat 2 --fresh-process --trace-stride 1
```

The order is sync, async, async, sync. The two modes use the same socket
settings, sender, receiver, decoder, file format and verification. Only
async uses the third CPU. Override the script's CPU choices with
`TX_CPU`, `RX_CPU` and `WRITER_CPU` if necessary. For automatic scheduling
use the command above without the three CPU options. Each trial targets
375,000,000 IQ pairs, 781,250 timed packets and up to 1.5 GB of temporary
data. Four trials can write 6 GB in total. The script leaves reports and
CSVs, and removes each trial's IQ files after verification.

* **Sync** is the default for both `pluto-receive --output DIR` and
  `pluto-bench --record`. The RX thread writes each accepted packet.
* **Async** uses `--writer async` on either tool. After reordering and
  decoding, RX copies each complete packet into a preallocated single-producer,
  single-consumer byte ring for its file. One native writer thread visits
  all rings, writing up to 256 KiB of contiguous data per visit. Batches
  start at 64 KiB or a quarter of the ring, whichever is smaller. When no
  batches are ready the writer sleeps for 100 µs. Short tails drain on
  shutdown, including after the RX idle timeout. The optional Linux
  `--writer-cpu` pins only the writer. With no writer pin, it inherits
  the original CPU choices from before RX pinning.
* **Capacity** defaults to 16 MiB total. `--ring-mib` accepts 1–256 MiB.
  Divide by the number of RX/channel files and round down to whole IQ
  pairs. With two raw streams, each empty 8 MiB ring can buffer about
  168 ms at 50 MB/s. A sustained deficit will still fill it. The receiver
  raises an overflow error with occupancy and requested bytes if a whole
  packet cannot fit. Overflow or file errors abort the trial and prevent
  publication of that recording. Previously completed trials remain in
  `results.csv`. On normal completion the receiver joins the writer and
  checks file close and byte counts before publishing metadata.

Read `results.csv` alongside `report.md`. Compare per-trial loss,
`socket_drops` (blank if unavailable), `verified_iq`, the startup split
and `max_rx_pause_ms` (longest interval between matching datagrams).
`write_calls`, `write_stalls` (calls lasting at least 1 ms) and
`max_write_ms` measure C++ stream writes, including any descheduling.
They exclude close and durable storage flushes. The highest observed
occupancy of any single ring is `ring_peak_bytes`, compared with
`ring_bytes_per_stream`. Recording rates use the existing packet interval,
excluding final drain and verification. RX CPU includes sync writes.
For async, add `writer_cpu_pct` to `rx_cpu_pct` for combined CPU cost.
The writer CPU counter covers its thread lifetime divided by the packet
interval, including work during the warm-up and idle timeout.

### Local writer comparison · 2026-12-21

All [12 development trials](results/2026-12-21-local-writers.csv) targeted
600 Mb/s using the parameters above. Linux ran in an arm64 Docker container
on the Mac with Python 3.12.16, twice through the four-trial sequence.
macOS used Python 3.14, five-second trials, automatic scheduling and one
four-trial sequence. Compare modes within each environment. The unmodified
socket defaults differed. Use platform, round and run ID to identify a row.

| Environment | Writer | Complete | Lost packets | Missing IQ in first 20 ms | Missing IQ later | C++ write calls |
|---|---|---:|---:|---:|---:|---:|
| Linux container | Sync | 0/4 | 443 | 119,520 | 93,120 | 3,124,557 |
| Linux container | Async | 3/4 | 77 | 36,960 | 0 | 60,400 |
| macOS | Sync | 0/2 | 4,151 | 311,760 | 1,680,720 | 516,685 |
| macOS | Async | 0/2 | 2,951 | 297,280 | 1,119,200 | 14,449 |

All retained IQ matched the synthetic pattern. Both environments saw
fewer write calls and fewer lost packets with batching and the extra
thread. The Linux async losses were confined to startup. The Mac still
lost packets throughout both modes. The comparison changes batching and
thread placement together. Small trial counts and shared host scheduling
limit the conclusions.

### hft02 writer comparison · 2026-12-21

The four 15-second trials from `writers-20261221-180619-662346` each
verified 375,000,000 IQ pairs at 600 Mb/s of synthetic loopback payload.
All four reported zero packet loss, socket drops, invalid packets and
writes lasting at least 1 ms.

| Run | Writer | Longest RX gap (ms) | Longest write (ms) | Peak ring (KiB) |
|---:|---|---:|---:|---:|
| 1 | Sync | 0.555 | 0.550 | — |
| 2 | Async | 0.846 | 0.229 | 129.4 |
| 3 | Async | 0.526 | 0.470 | 101.2 |
| 4 | Sync | 0.553 | 0.315 | — |

Neither writer dropped samples in this comparison. The earlier stalls
did not recur, so these four trials alone cannot establish a winner.

## Results · 2026-12-20

These measurements were made at commit `bbcfd3a` using the original 20-byte
header and truncating ci8 conversion. Current runs use the 24-byte header,
round ci8 samples and record the wire version and actual count per receiver
in the CSV. The rates still exclude all header bytes.

macOS 26.6.2 arm64, Python 3.14, Release build, IPv4 loopback, two receivers,
256 pairs per packet, default reported receive buffer 786,896 bytes.
[All 138 trials](results/2026-12-20-loopback.csv) include slower runs and
ones with loss. Identify a row by sweep and run ID. The first two sweeps
predate the per-receiver columns, so those cells are empty. Each row below
summarizes three trials with medians and the number with zero missing pairs.
p99 is the median of the three individual p99 values.

| Test and encoding | Target Mb/s | Received Mb/s | p99 ms | Loss-free trials |
|---|---:|---:|---:|---:|
| 1 s, poll, 16-bit | 400 | 391.31 | 28.192 | 0/3 |
| 1 s, drain, 16-bit | 400 | 393.92 | 20.446 | 1/3 |
| 2 s, drain, 16-bit | 300 | 300.00 | 0.128 | 3/3 |
| 2 s, drain, 16-bit | 350 | 349.03 | 5.302 | 0/3 |
| 2 s, drain, 16-bit | 400 | 396.05 | 2.370 | 1/3 |
| 6 MSPS/RX, 12-bit | 288 | 286.94 | 16.438 | 0/3 |
| 6 MSPS/RX, 12-bit, 2 MiB buffer | 288 | 288.00 | 7.728 | 3/3 |
| 8 MSPS/RX, 16-bit | 512 | 495.26 | 30.907 | 0/3 |
| 8 MSPS/RX, 12-bit | 384 | 380.59 | 20.472 | 0/3 |
| 8 MSPS/RX, 8-bit | 256 | 247.38 | 56.264 | 0/3 |
| 8 MSPS/RX, 12-bit, 2 MiB buffer | 384 | 371.11 | 91.092 | 0/3 |

![At matched sample rates the loss and latency rise, even for narrower payloads](results/2026-12-20-sample-rate.png)

**What to take to the board.** At 8 MSPS/RX all three encodings need
62,500 packets/s at this block size. Saving bytes leaves that cost unchanged.
Packed 12-bit had no conversion error for any signed 12-bit input, and
8-bit had up to 15 counts of error per component. A larger buffer helped
in the 6 MSPS/RX comparison but increased delay in the 8 MSPS/RX test.
Timing varied across runs. Longer trials on two physical hosts are needed
before choosing a default or claiming a sustainable rate. These tests say
nothing definitive about the cause of the reported 50–60 MB/s on the Pluto+.

## Two-host test without the radio

For separate processes, `pluto-send --warmup-ms 50` adds a one-time delay
before transmitting (default 0). Only the benchmark uses the local probe.
Start `pluto-receive` first. The standalone tools support `--tx-cpu` on
the sender and `--rx-cpu` on the receiver on Linux.

Use two hosts on the same wired test link. Start the receiver first, replacing
`RECEIVER_IP` with its interface address on both machines. These commands
send 8 million pairs on each of two streams, packed 12-bit, targeting
384 Mb/s for about one second.

```sh
pluto-receive docs/examples/raw/run.json --bind RECEIVER_IP --initial-ms 60000 \
  --expected-samples 8000000 --buffer-bytes 1048576
# On the sender
pluto-send docs/examples/raw/run.json --destination RECEIVER_IP \
  --traffic-samples 8000000 --mbps 384
```

Save each command's JSON output separately. Repeat with `--output captures/nic-01`
on the receiver to include decoding and disk writes. For a longer trial,
increase both sample counts together. On Linux, record `ip -s link`,
`ethtool -S IFACE`, `ethtool -g IFACE`, `ethtool -c IFACE`, `/proc/interrupts`
and `/proc/net/snmp` before and after. Compare interface drops, UDP receive
buffer errors, CPU load and application gaps. First vary socket buffers
and `--strategy`. Then test CPU pinning, NIC rings, interrupt coalescing,
offloads and busy polling individually on a dedicated host where supported.
Keep the original settings for rollback. No script changes NIC or kernel settings.

## Pluto+ to hft02 over Ethernet

These are receiver rates for single-stream, three-second TCP tests.
The Pluto+ ran iperf3 3.22.2 as the client and hft02 ran 3.9 as the
server. The first two rows come from the terminal summaries. The last
four come from `pluto-tcp-h1fej6bt/results.csv`. Each run reported zero
TCP retransmissions. All rates are observations from individual runs.

| Sender CPU | Write size (KiB) | Method | Received (Mb/s) | CPU 0 busy | CPU 1 busy |
|---:|---:|---|---:|---:|---:|
| 0 | 64 | Normal | 553 | 100.0% | 1.0% |
| 1 | 64 | Normal | 808 | 69.8% | 100.0% |
| 1 | 128 | Normal | 823.16 | 71.2% | 100.0% |
| 1 | 256 | Normal | 805.37 | 73.3% | 100.0% |
| 1 | 16 | Zero-copy | 528.11 | 55.0% | 100.0% |
| 1 | 128 | Zero-copy | 674.96 | 63.6% | 99.7% |

At 64 KiB, throughput was 46% higher with the sender on CPU 1.
At 128 KiB on CPU 1, iperf3 zero-copy reduced throughput by 18%.
These tests bypass the ADC and IIO. The CPU affinity applies only to
the test process. The best TCP result says nothing about continuity
of radio samples. The reverse direction remains unmeasured.

To reproduce the four automated TCP trials in an exclusive network
window, run `sh /path/to/scripts/pluto_tcp_sweep.sh` on hft02 from
the directory containing the verified lab `iperf3-armv7` executable.
This separate tool expects the tested static iperf3 3.22.2 build
(182,796 bytes, SHA-256 in the script) and host iperf3 3.9. It stages
the client in tmpfs, leaves the radio idle, and uses a one-shot host
server per run. The 64 KiB manual comparison used the same one-stream
client with `-t 3 -b 0 -l 64K` and either `-A 0` or `-A 1`.

### Fixed-rate IIO diagnostic

Run `sh scripts/pluto_iio_check.sh` on hft02 or paste its contents into
Guacamole. It uses Python 3, the installed libiio 0.x runtime and a
known SSH host key. Results go into a fresh `pluto-iio-*` directory.

* `CHECK` reads metadata only. At 04:45:49 UTC on December 22, both
  sampling rates were 2,000,000 Hz, RF bandwidth was 1,920,000 Hz,
  the LO was 1,574,919,998 Hz and the idle RX length was 262,144.
* `GO` opens both RX streams for about one second of samples.
* `BASELINE` runs 1, 2, 2, 1 RX in that order. Each trial excludes
  its first refill and times at least five seconds of configured
  samples. At length 262,144 this means 39 timed refills. Expected
  aggregate payload at 2 MSPS is 8 MB/s for one RX and 16 MB/s for two.

Coordinate exclusive access before either live mode. Opening a buffer
temporarily activates streaming and selects scan elements. The script
requests the observed buffer length, checks for idle buffers and other
clients before each trial, and checks the idle state again afterward.
It never writes RF parameters or forces a busy device idle. Leave the
board alone if a check fails and coordinate with the other users.

Only trials that pass the post-check are appended to `results.csv`.
The first-buffer measurement includes buffer creation. Refill intervals
include batching and host scheduling. Full reads alone cannot rule out
ADC or DMA overflow. This test discards all IQ and measures delivery at
one configured rate. A maximum sustained rate still needs a separate
rate sweep and continuity evidence.

## Live receive measurements · 2026-12-22 UTC

The [timed captures](results/2026-12-22-iio.csv) used the lab image,
262,144 samples per buffer, a 1,574,919,998 Hz LO and 7 MHz RF bandwidth.
These rows are transcribed from the hft02 exports. Requested, PHY and
stream rates matched, so the table keeps one rate field. All numbers
refer to raw IQ delivered to the host through libiio, with disk writes
disabled. One and two RX at 2 MSPS averaged 7.96 and 16.00 MB/s.

| Configured MSPS/RX | Single RX delivered MSPS | Dual RX delivered MSPS/RX | Dual RX MB/s |
|---:|---:|---:|---:|
| 4 | 3.998 | 3.995 | 31.96 |
| 6 | 6.005 | 5.991 | 47.93 |
| 8 | 7.996 | 8.009 | 64.07 |
| 10 | 9.299 | 7.714 | 61.71 |
| 12.5 | 12.493 | 7.113 | 56.91 |

The sweep used a fixed number of buffers representing at least three
seconds of samples per configuration. Actual elapsed time varied. Values
slightly above target can occur over a short measurement window with
buffering. The 8 MSPS result did not consistently repeat. In the
[nine FOCUS trials](results/2026-12-22-focus.csv), the median dual RX
rates were 61.69, 63.54 and 60.89 MB/s at 8, 9 and 10 MSPS respectively.
The 69.26 MB/s run coincided with higher CPU 1 use. This correlation
motivates a controlled test. It does not establish causation.

During [three PROFILE trials](results/2026-12-22-profile.csv) at 9 MSPS,
the dominant IIOD worker accumulated 102–103 CPU ticks per observation
interval, with CPU 0 reported at both endpoints. The dominant thread
IDs differed between captures. All sampled Ethernet IRQs landed on CPU 0.
`eth0` and `netrx` give CPU 0 / CPU 1 deltas. Each thread entry gives
its ID, CPU ticks and first and last observed cores. The profile and
focus CSVs contain rounded terminal summaries.

### Reproduce the radio tests

Use the interactive `scripts/pluto_iio_check.sh` runner from hft02.
Reserve the shared board first. All modes below temporarily change
shared RX/TX clocks and require the observed 2 MSPS configuration with
7 MHz RX bandwidth, 18 MHz TX bandwidth, FIR enabled and idle buffers.
They save `before.txt` on the host, check both clocks after each rate
write, and verify the original snapshot after every trial.

| Mode | Experiment |
|---|---|
| `SWEEP` | Dual then single RX at 4, 6, 8, 10 and 12.5 MSPS |
| `FOCUS` | Three dual RX trials per rate at 8, 9 and 10 MSPS, rotating order |
| `PROFILE` | Three dual RX trials at 9 MSPS with two thread and IRQ snapshots per trial |
| `AFFINITY` | Eight matched dual RX tests at 9 and 10 MSPS using the temporary helper below |
| `LONG` | Eight 30-second dual RX trials on CPU 1 at 9, 10, 11 and 12.5 MSPS per receiver, ascending then descending |
| `BUFFERS` | Eight 30-second dual RX trials on CPU 1 at 10 MSPS per receiver, varying samples per refill |
| `STALLS` | Three 30-second trials with TCP counters and host timing for pauses of at least 150 ms |
| `FINAL` | Eleven 60-second dual RX trials at 10 MSPS per receiver with stall diagnostics |

### IIOD worker affinity comparison

**Short hardware trials.** On the shared Pluto+ to hft02 path, two trials
per configuration gave these median dual RX payload rates.

Target MSPS/RX | Automatic MB/s | CPU 1 MB/s | Change
---:|---:|---:|---:
9 | 61.77 | 74.18 | +20.08%
10 | 56.59 | 77.78 | +37.45%

At 9 MSPS the nominal payload is 72 MB/s. Queued samples and timing
can skew a short measurement above that value. At 10 MSPS the target
is 80 MB/s. Neither comparison establishes sample continuity.

1. On the Mac, from the repository root with Docker Desktop running,
   build the static Linux ARMv7 helper and create a single pasteable file.
   The build uses Alpine 3.23, GCC 15.2.0 and musl. A different compiler
   may produce a different checksum. Packaging stops on a mismatch.
   Review any toolchain or source change and verify the new binary before
   deliberately updating the digest in the runner.

   ```sh
   sh scripts/build_affinity.sh
   pbcopy < build/affinity/pluto-affinity.sh
   ```

2. During an exclusive window, paste on hft02 in a writable directory
   and enter `AFFINITY`. Alternatively transfer the file to hft02 and
   run `sh pluto-affinity.sh`. The wrapper uses Python 3, libiio 0.x,
   and the existing known SSH host key. For a source checkout on hft02,
   the unbundled script can instead read `iio-affinity-armv7` from the
   current directory. No compiler or Docker access is needed on hft02.
3. Inspect `results.csv`, `comparison.csv`, and `trial-*.txt` in the
   printed host directory. At 9 MSPS the order is auto, CPU 1, CPU 1,
   auto. At 10 MSPS the order is reversed. Each configuration has two
   repetitions. Compare median IQ payload at the same rate. The percent
   change is 100 × (median / automatic median − 1). Also inspect maximum
   refill interval and the count above 1.5 times the nominal interval.
   CPU percentages cover the wider selection and capture window.

The runner verifies the helper's SHA-256 on both machines, stages it
in a private tmpfs directory, and removes it on shell exit. The helper
snapshots existing IIOD threads before opening the buffer. It selects
only a new non-leader thread with at least 0.1 CPU seconds over a
half-second interval and over twice the runner-up's ticks. It checks
the daemon, thread ID and start time and requires the original CPU
mask to be exactly 0–1. Both arms use the same selection procedure.
Only the CPU 1 arm changes the worker mask. IRQ settings stay unchanged.
See the Linux [affinity API](https://man7.org/linux/man-pages/man2/sched_setaffinity.2.html)
and [thread counters](https://man7.org/linux/man-pages/man5/proc_pid_stat.5.html).

After selection, the client drains eight additional blocks, takes a
reference timestamp on the next refill, then times three seconds' worth
of samples. It keeps draining until the helper verifies the trial mask
and the original mask is restored. The helper has a 12-second guard
timeout. It attempts recovery on disconnect and catchable termination
signals. The server shell independently handles rate recovery. No
process restart, persistent installation or IRQ changes are involved.

For sustained testing, enter `LONG` in the same bundle during an exclusive
window of at least six minutes. Each trial times at least 30 seconds
between completed refills after warm-up. Every four seconds of progress
the host asks the helper to recheck the pinned worker. The helper limits
each wait to 12 seconds and total guarded time to 42 seconds. The script
checks restoration of the worker mask and original 2 MSPS clocks after
each trial. It discards IQ and saves individual rows in `results.csv`.
Compare both passes, including the 99th percentile and maximum refill
intervals. `Slow` counts intervals above 1.5 times the nominal interval.
These counters cannot rule out ADC or DMA losses.

The [rounded LONG terminal summary](results/2026-12-22-long.csv) shows
74.55 and 74.65 MB/s at 10 MSPS per receiver with 262144 samples per
refill. All eight trials had a maximum interval above 200 ms.

### RX buffer sweep

Enter `BUFFERS` in the same bundle during an exclusive six-minute window.
The host requests 131072, 262144, 65536 and 524288 samples per receiver,
then repeats in reverse order. Each scan is eight bytes across the two
receivers. The script backs up the original RX length (262144) and
watermark if present. After each trial it checks for idle buffers and
restores changed settings that match the requested size. If it detects
an unexpected length or watermark, stop and inspect the board.

Compare each size with the 262144 control in this sweep. Look for
repeatable payload gains toward 80 MB/s and fewer intervals of at least
150 ms. This fixed threshold lets us compare pauses across buffer sizes.
The nominal fill interval alone ranges from 6.55 to 52.43 ms, so a lower
median refill interval by itself does not imply faster transport.

### Matched validation and stall diagnostics

Reserve 13 minutes and enter `FINAL` in the packaged script. Each round
rotates the order of automatic scheduling at 262144 samples, CPU 1 at
262144 and CPU 1 at 524288. Compare the three trials per configuration.
Two extra CPU 1 trials at 131072 samples between rounds probe stalls
and should be reported separately. Only FINAL extends the guard's total
limit to 72 seconds, retaining the 12-second inactivity limit.

Each `trial-*.json.gaps` entry gives interval start in seconds, time
inside refill in ms and the host scheduler wait delta in ms (null if
unavailable). Scheduler accounting can be disabled. The summary shows
independent maxima for these last two fields. Board TCP counters cover
the whole device including SSH and a slightly wider time window than
the timed refills. Correlation alone cannot identify a specific lost
segment. A zero stall count does not establish sample continuity.

**If a run stops**, inspect the last trial log and the reported error.
Do not retry an unverified restore or force a busy buffer idle. Coordinate
with the board owner and compare the RX/TX clocks, FIR, LO, RF bandwidths
and clock paths with `before.txt`. Verify the original worker's identity
and allowed CPUs if it still exists. Never act on an old thread ID alone.
A hard kill, board failure, worker exit or another user taking a buffer
can prevent verification. Partial runs retain completed rows only.
Short timed captures do not prove lossless operation.

### Local tests without the board

Run `python -m pytest -q tests/test_iio_check.py tests/test_affinity_linux.py`
with the project's dependencies. The harness substitutes local files,
a mock libiio and a local shell for SSH. Linux scheduler tests use a
disposable child and require CPUs 0 and 1. On Linux with ARMv7 execution
support and the generated bundle alongside the helper, repeat with
`PLUTO_TEST_ARM_HELPER="$PWD/build/affinity/iio-affinity-armv7"` set.
The packaged integration test runs the helper against a local worker.
Synthetic deltas in these checks validate arithmetic only.
For the full suite use the repository lock (`uv sync --locked --extra sdr
--extra plot`). The emulator tests passed with pyadi-iio 0.0.21 and
pylibiio 1.0. The older pyadi-iio 0.0.17 lacks the context manager used
by the existing capture harness. The on-host sweep uses libiio directly.

## First session with the Pluto+

1. **Inventory the exact image.** Get the board revision, image build ID,
   FPGA part and bitstream/device tree from the professor. Our target is
   XC7Z020 with AD9361. The public [Pluto+ repository](https://github.com/plutoplus/plutoplus)
   describes a 7010/AD9363 design, and [ADI's firmware](https://github.com/analogdevicesinc/plutosdr-fw)
   is a build reference. Neither establishes compatibility with the lab unit.
   CPU count alone cannot establish the FPGA part. Record the existing image
   and recovery procedure before considering any firmware changes.
2. **Check Ethernet independently.** Run `iperf3 -s` on the board if
   available. [Reverse mode](https://software.es.net/iperf/invoking.html)
   makes the board the sender, the direction of interest. Compare both
   directions and watch board CPU load. Use the board's actual SSH account,
   hostname and network interface below.
3. **Measure IIO separately.** The [IIO daemon](https://developer.analog.com/docs/libiio/main/iiod/)
   exposes local IIO devices over the network. `ad9361-phy` configures
   the receiver. `cf-ad9361-lpc` supplies samples. Check the enabled scan
   layout on the running image. In the professor's example, the latter's
   `voltage0/1` and `voltage2/3` represent the two I/Q pairs, and
   `le:S12/16>>0` means signed 12-bit counts in little-endian 16-bit
   containers. The PHY's `voltage0` and `voltage1` instead configure
   separate receivers. A reported LO range starting at 325 MHz excludes
   broadcast FM. Check readback before trying the 98.1 MHz example.

```sh
mkdir -p captures
ssh BOARD 'sh -s' < board/inspect_device.sh > captures/board-info.txt
sh board/benchmark_network.sh BOARD captures/network-01

# Host with native libiio and the sdr extra, after getting exclusive RX access
pluto-capture --uri ip:BOARD --run-id 101 --center-frequency 1090000000 \
  --sample-rate 8000000 --samples 8000000 --receivers 2 --buffer-size 65536 \
  --output captures/board-101
sh board/benchmark_capture.sh ip:BOARD 1090000000 8000000 110 captures/discard-01 discard
sh board/benchmark_capture.sh ip:BOARD 1090000000 8000000 120 captures/record-01 record
```

`pluto-capture` configures live RX settings using [pyadi-iio](https://analogdevicesinc.github.io/pyadi-iio/buffers/index.html).
It saves actual LO and rate, plus a snapshot of each receiver's settings
and device identity where available. Use `--gain 50` for a manual setting
or `--gain-mode slow_attack` for AGC. `--bandwidth` sets RF bandwidth
in Hz. `--extra settings.json` records arbitrary additional settings from a
JSON object, such as antenna IDs or a verified bitstream revision. Review
context attributes and serial numbers before sharing recordings.

Each capture sweep uses six consecutive run IDs and about five seconds of
samples per run at the chosen rate. It covers 1 and 2 RX with 4096, 16384
and 65536 pairs per buffer. At 8 MSPS, allow about 1.45 GB for a recording
sweep. `discard` includes pyadi-iio's conversions and skips the file writer.
Compare delivered MSPS per RX with the configured rate. Finite timings include
startup, the last full buffer read, and shutdown. Repeat with larger sample
counts and several rates before declaring a limit.

**Overflow monitoring is opt-in.** Only after confirming the image's
[AXI ADC status map](https://analogdevicesinc.github.io/hdl/user_guide/ip_cores/axi_adc/index.html)
and [IIO register access](https://ez.analog.com/linux-software-drivers/f/q-a/109254/libiio-and-ad9361-testing-for-overflows-underflows),
use `--check-overflow` or set `CHECK_OVERFLOW=1` for the sweep.
This reads `0x80000088`, acknowledges sticky UI_OVF with mask 4, clears
stale status before capture and polls after each buffer. The extra calls
can affect throughput. `overflow_intervals` counts reads showing overflow.
It cannot count lost samples, identify their exact position or prove a
gap-free recording. A null value means unavailable or disabled. Check
`overflow_error` and `overflow_requested`. Keep suspect runs out of
phase-sensitive analysis.

**Next decisions.** Compare TCP throughput with IIO discard and record
rates, CPU load on both A9s, IRQ locations and host drops. If TCP is also
slow, investigate link negotiation, CPU and Ethernet settings. If only IIO
is slow, vary buffer sizes/counts and check DMA overruns, copies and daemon
CPU. If only recording is slow, profile host conversions and disk writes.
Test a larger MTU only if the entire path supports it. The current I3 packets
already fit a standard MTU. Evaluate packing on the board or an ARM streamer
only after identifying the limiting stage. Repeat the same tests on each
candidate image and record its identity with the results.

## Emulator

The normal tests include an in-memory radio with injected read failures,
gain settings and overflow flags. For driver and replay tests, build the
[libiio v1.0.0 emulator](https://github.com/analogdevicesinc/libiio/tree/v1.0.0)
locally. This example used macOS, Homebrew dependencies including libxml2
and zstd, and the project's locked `sdr` extra. It leaves system drivers alone.

```sh
git clone --depth 1 --branch v1.0.0 https://github.com/analogdevicesinc/libiio.git build/libiio-src
cmake -S build/libiio-src -B build/libiio -DOSX_FRAMEWORK=OFF -DWITH_EMU_BACKEND=ON \
  -DWITH_USB_BACKEND=OFF -DWITH_SERIAL_BACKEND=OFF -DWITH_ZSTD=ON -DHAVE_DNS_SD=OFF \
  -DCMAKE_PREFIX_PATH=/opt/homebrew -DCMAKE_BUILD_TYPE=Release
cmake --build build/libiio --target iio --parallel 4
DYLD_LIBRARY_PATH=$PWD/build/libiio PLUTO_EMU_XML=$PWD/build/libiio-src/tests/resources/xmls/fmcomms2.xml .venv/bin/python -m pytest -q
```

On Linux use the appropriate library search path (`LD_LIBRARY_PATH`) and
omit the macOS and Homebrew options. The tests use an FMCOMMS2 device
description with known IQ bytes and verify both receiver counts through
the actual Python driver, including a partial final buffer and UDP replay. They exercise
the IIO API and file layout. They cannot simulate FPGA timing, physical RF,
board networking or real overflows.
