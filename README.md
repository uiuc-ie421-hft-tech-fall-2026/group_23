# Squeezing More Out of a Software Radio: Faster Streaming, FPGA Channelization and Passive Radar on the Pluto+

IE 421, Group 23. Oviyan Gandhi (`oviyang2`), Jaymil Parikh (`jaymilp2`) and Advayth Pashupati (`advayth2`). Advisor: Prof. David Lariviere. University of Illinois Urbana-Champaign, December 2026.

## Abstract

A software-defined radio (SDR) turns radio waves into a stream of numbers. The Pluto+ is a low-cost SDR with two receivers, a Zynq-7020 FPGA/ARM chip, and a 1 Gb/s Ethernet port. It is flexible, but the data it produces quickly outgrows the link to the computer. We asked three questions, one per team member.

**How fast can the Pluto+ stream raw samples to a server, and what limits it?** With stock firmware, two receivers stall at about 8 million samples per second (MS/s) each, around 64 MB/s, well below the gigabit cable's capacity. The bottleneck was one overloaded CPU core on the radio. Pinning the board's data worker to the other core raised throughput by **22.1%**, from 64.19 to 78.37 MB/s. Packing 12-bit samples into 12 bits instead of 16 would cut the payload by another 25%.

**Can an FPGA split a wide recording into many narrow channels at once?** We built a 128-channel polyphase filter bank in SystemVerilog and ported it to an AMD Alveo U55C accelerator card. In simulation it matched our fixed-point Python model on **all 5,381 outputs**. Keeping only 8 FM channels cuts the data rate by 87.5%. The hardware image builds; testing on the physical card is pending because the card was not visible to the driver.

**Can we see aircraft using TV and FM towers as free transmitters?** We built the full passive-radar processing chain, which in simulation finds an aircraft echo **45 dB** (about 30,000 times) weaker than the tower's signal, at exactly the planted range and speed. On real hardware we captured a live ATSC TV station and measured why the real reference signal is not yet clean enough: building echoes nearly as strong as the direct signal, and about 12 dB too little signal.

## Contents

1. [Questions](#1-questions)
2. [Hardware and setup](#2-hardware-and-setup)
3. [How fast can the Pluto+ stream?](#3-how-fast-can-the-pluto-stream)
4. [Can an FPGA split the band into channels?](#4-can-an-fpga-split-the-band-into-channels)
5. [Can we see aircraft with broadcast towers?](#5-can-we-see-aircraft-with-broadcast-towers)
6. [Conclusion and future work](#6-conclusion-and-future-work)
7. [Repository guide](#7-repository-guide)

## 1. Questions

The course is about low-latency, high-throughput systems. An SDR is a good test bed: it produces data at a fixed, relentless rate, and any stall anywhere in the chain means lost samples. A 20 MHz slice of the FM band, sampled with 16-bit I/Q, is 100 MB/s from one receiver. Two receivers would be 1.6 Gb/s, more than a gigabit link can carry. That leads to three questions that build on each other:

1. **Link.** How many samples per second can the Pluto+ actually deliver to a server over Ethernet, and which knobs move that number?
2. **Channelizer.** Most applications only need a handful of narrow channels, such as individual FM stations 200 kHz apart. Can an FPGA extract just those channels, so that far less data has to move?
3. **Radar.** What can we do with the data? Passive bistatic radar uses existing broadcast transmitters as the "flashlight": one antenna hears the tower directly, and a faint echo off an aircraft arrives slightly later and slightly shifted in frequency. The delay gives distance and the shift gives speed, with no transmitter of our own.

## 2. Hardware and setup

| Component | Details |
|---|---|
| Radio | Pluto+ (Hamgeek ZYNQSDR, LibreSDR family). AD9361 RF chip: two receivers, 12-bit samples, up to 61.44 MS/s. |
| On-board computer | Xilinx **Zynq-7020**, with a dual-core ARM Cortex-A9 and an FPGA fabric with 220 DSP slices. Its device tree reports "Z7010/AD9363" for compatibility. |
| Link | 1 Gb/s Ethernet to the lab server **hft02**, reached through the lab's Guacamole gateway. |
| Accelerator | AMD Alveo **U55C** in hft02, built on hft06 with Vitis 2024.2. |
| Antennas | Two antennas on RX1 and RX2; the board is shared with another course group. |

To let the three streams work in parallel before the board arrived, we agreed on shared interfaces first. Recordings use run directories of [SigMF](https://sigmf.org) files (`run.json` plus one `rx{N}_ch{NNN}` file pair per receiver and channel, 16-bit little-endian I/Q). The live wire format is a 24-byte UDP header (version 2) carrying 16-bit, packed 12-bit or 8-bit samples. The specs are in [`docs/interfaces.md`](docs/interfaces.md). Every tool was tested against simulated streams, including dropped packets, before it touched hardware.

The board is shared, so every capture tool records the radio settings before it starts and restores them afterwards.

## 3. How fast can the Pluto+ stream?

*Oviyan Gandhi. Code and full results: [`docs/tuning.md`](docs/tuning.md) (merged in PR #12).*

### 3.1 Build the measuring tools first

Before measuring the radio, we needed a receiver and recorder that would not themselves be the bottleneck. We wrote a C++ UDP sender/receiver and a SigMF recorder, then measured them on a single Linux machine (loopback) so the radio and network were out of the picture:

- The receiver sustained **1,000 Mb/s** of payload on loopback, more than a gigabit link can deliver.
- Larger packets cut receiver CPU sharply: from 74.6% of a core at 128 samples per packet to 39.4% at 480.
- **Disk writes on the receive thread caused drops.** In 15-second trials, recording lost up to 383 packets while discarding lost none. Moving file writes to a separate thread with a bounded ring buffer fixed this on hft02.
- Preallocating timing-trace storage, instead of growing it during the run, turned 0/3 complete five-second runs into 3/3.
- Starting the sender 50 ms after the receiver removed a start-up loss of 1.6%.

The raw network path from the board is not the limit either: `iperf3` from the Pluto+ to hft02 reached about **820 Mb/s**, but only when the sender ran on CPU 1, since CPU 0 was saturated by network interrupts.

### 3.2 What the stock radio actually delivers

![Throughput measurements](docs/report/throughput.png)

Through the standard path (radio → FPGA → DMA → Linux IIO → `iiod` on the board → libiio on hft02), one receiver kept up all the way to 12.5 MS/s. **Two receivers stalled at about 8 MS/s each, around 64 MB/s**, a third of what the Ethernet link can carry.

Profiling at 9 MS/s showed why: the board's IIO daemon worker and all Ethernet interrupts sat on **CPU 0**. The second ARM core was mostly idle.

### 3.3 One knob: CPU pinning

At 10 MS/s per receiver (target 80 MB/s), we moved only that worker thread to CPU 1, with a helper that verifies the thread's identity and restores the original setting afterwards, since the board is shared.

| Configuration | Mean throughput |
|---|---:|
| Automatic scheduling, 262,144 samples per buffer | 64.19 MB/s |
| IIOD worker pinned to CPU 1 | 77.62 MB/s |
| Pinned, with buffers doubled to 524,288 samples | 78.37 MB/s |

Pinning gave **+22.1%** overall and almost all of the gain. Doubling the buffer added just 0.75 MB/s.

### 3.4 Sending fewer bytes: 12-bit packing

The AD9361 produces 12-bit samples, but they travel as 16 bits. Packing each I/Q pair into 3 bytes instead of 4 would cut the dual 10 MS/s payload from 80 to **60 MB/s (−25%)**. We benchmarked three packing implementations on the board's ARM core:

| Implementation | Million IQ pairs/s | CPU needed at 20 MS/s total |
|---|---:|---:|
| Basic scalar | 49.21 | 40.6% |
| NEON SIMD | 67.76 | 29.5% |
| Optimized scalar (four pairs at a time) | **93.27** | **21.4%** |

These figures come from synthetic data; packing has not yet run inside the live capture path.

## 4. Can an FPGA split the band into channels?

*Jaymil Parikh. Code and full results: [`docs/u55c-lab.md`](docs/u55c-lab.md) (merged in PR #1).*

### 4.1 The design

A **polyphase filter bank** (PFB) splits one wideband stream into many equally spaced narrow channels in a single pass: a bank of short filters followed by an FFT. Ours has 128 branches of 16 taps each and produces one output per channel every 64 input samples. That makes it 2× oversampled, so a signal near a channel edge is not lost.

| Parameter | FM design point | Pluto replay |
|---|---:|---:|
| Input rate | 25.6 MS/s | 2 MS/s |
| Channel spacing | 200 kHz (the FM grid) | 15.625 kHz |
| Output rate per channel | 400 kS/s | 31.25 kS/s |

At 25.6 MS/s one receiver produces 102.4 MB/s. Keeping 8 FM channels leaves **12.8 MB/s, 87.5% less data** for everything downstream.

The design was first written as a floating-point Python model (`host/pluto_channelizer/pfb.py`). Next came a fixed-point model with the planned bit widths, then the SystemVerilog RTL. The course asked for the channelizer on the **Alveo U55C** rather than on the Pluto's own FPGA, so the RTL became a free-running streaming kernel between two memory-mover kernels. The host sends samples over PCIe and gets channel outputs back.

### 4.2 Verification

| Check | Result |
|---|---|
| Python + RTL simulation | 19 tests pass, covering mixing, filter history, quantization, back-pressure and reset |
| U55C streaming wrapper (simulated) | 4 consecutive jobs, **5,381 of 5,381 records exactly equal** to the fixed-point model |
| Two-tone test | Tones at ±1 MHz land in channels 5 and 123 and settle at their exact input amplitudes (900 and 450 counts) |
| Hardware build | Vitis 2024.2 linked `pfb.xclbin` for the U55C platform at a requested 125 MHz |
| On the card | Host compiled on hft02, but XRT reported **zero devices**, so the on-card test is still pending |

### 4.3 A real recording

We replayed 2,097,152 real samples from the Pluto (2 MS/s, recorded at 1574.92 MHz) through the CPU model: 32,768 frames and 4.2 million channel outputs.

![Mean channel power from the Pluto recording](docs/report/pfb_spectrum.svg)

One channel stood out. The +62.5 kHz bin was 2.46 dB stronger than its mirror at −62.5 kHz, while every other mirrored pair agreed within 0.19 dB. An independent FFT of the raw recording found the same line at +63.93 kHz in all 32 time slices. So the channelizer found a real feature in the input. We have not identified its source.

## 5. Can we see aircraft with broadcast towers?

*Advayth Pashupati. Code and full results: PRs #2–#10 (branches `advay/*`), [`docs/bistatic-radar.md`](../../blob/advay/fm-adsb/docs/bistatic-radar.md).*

![Passive bistatic radar geometry](docs/report/geometry.png)

### 5.1 The processing chain

A passive radar compares two signals: a **reference** (the tower's signal as transmitted) and a **surveillance** channel (everything the antenna hears). The difficulty is scale. The direct signal and building reflections are 40–60 dB stronger than an aircraft echo, so they must be removed before anything can be seen.

1. **Clutter removal (ECA).** A least-squares fit of the surveillance channel onto delayed copies of the reference, subtracted out. This removes the direct path and stationary reflections.
2. **Cross-ambiguity function (CAF).** Correlate what is left against the reference at every delay and frequency shift. A moving target shows up as a peak at its extra path delay and Doppler shift.
3. **Detection (CFAR).** Flag cells that stand out from their local background.
4. **Geometry.** Turn delay and Doppler into bistatic range and speed using the transmitter and receiver positions, taken from FCC station records for Chicago-area TV and FM towers.

The chain exists in Python and MATLAB (Radar Toolbox), cross-checked against each other.

![Simulated detection before and after clutter removal](docs/report/radar_sim.png)

In simulation, with an FM station, building reflections and an aircraft echo 45 dB below the direct signal, the raw map shows only the tower (left). After ECA the aircraft is the strongest detection (right): **79.8 µs extra delay (23.9 km extra path) and −120.0 Hz**, against a planted 80 µs and −120 Hz. A separate end-to-end run with a regenerated FM reference removed 40.3 dB of direct signal and found its target first.

### 5.2 Real captures: a live TV station

The board's frequency range was limited to 325 MHz–3.8 GHz (explained below), which excludes FM. So the first real illuminator was digital TV. We captured RF channel 23 (524–530 MHz, Chicago) at 8 MS/s and confirmed with our own detector that it is **ATSC 1.0 (8-VSB)**, not the newer ATSC 3.0.

ATSC 1.0 is fully structured, so in principle a perfect copy of the transmitted signal can be rebuilt from what one antenna receives: demodulate the symbols, then re-modulate them. That would give a clean reference without needing a second, clean antenna. We built this reconstruction in stages:

- Pilot tracking, symbol timing and an 8-VSB demodulator.
- An **adaptive equalizer in C++**: a fractionally spaced feed-forward filter plus decision feedback. It trains on the known 704-symbol field sync every 24.2 ms and tracks symbol by symbol, running both forward and backward in time.

In simulation it works: zero symbol errors and **31–46 dB of clutter cancellation** on static and slowly fading multipath.

On the real capture it did not, and we built a channel sounder (matched filtering on the known field syncs) to find out why:

![Measured RF 23 channel and equalizer limits](docs/report/rf23_channel.png)

- **Strong echoes.** There are building reflections at +0.62, +2.38, +2.75 and +4.12 µs, only 2–5 dB weaker than the direct path, but stable over time.
- **Too little signal.** Even an ideal equalizer, handed the correct field-sync symbols, can only reach −8.3 dB error. Reliable decoding needs about −20 dB. The received signal is roughly **12 dB short**, which no algorithm on the receiving end can make up.
- **A sample discontinuity.** The 8 MS/s capture breaks about 1.01 s in, consistent with the link limits in Section 3.

### 5.3 Ground truth and FM

- **ADS-B.** Aircraft broadcast their own position at 1090 MHz. We wrote a decoder (CRC, position decoding, velocity, callsign) that decodes 97% of messages at 6 MS/s and 10 dB SNR in simulation. It predicts where each aircraft should appear in the radar map, so real detections can be checked.
- **FM regeneration.** Demodulating and re-modulating an FM station gives a clean reference: 39–44 dB of cancellation in simulation, even with multipath.
- **Why FM was out of reach.** The board's kernel log shows the radio chip running in its cheaper AD9363 mode (325 MHz–3.8 GHz). The unlock setting is already saved in its boot configuration but had not taken effect, since the board had been up for 11 days. A reboot should open 70 MHz–6 GHz. Because the board is shared, we have not rebooted it.

## 6. Conclusion and future work

| Question | Answer |
|---|---|
| How fast can the Pluto+ stream? | Two receivers stall near 64 MB/s with stock settings. The limit is one busy CPU core, not the cable. Pinning one thread: **+22.1%** (78.37 MB/s). 12-bit packing could save another 25%. |
| Can an FPGA split the band? | Yes in simulation: **5,381/5,381 exact matches**, 87.5% less data for 8 channels, and a hardware image that builds. On-card verification is pending. |
| Can we see aircraft? | The full chain works in simulation, down to **45 dB** below the direct signal. Real TV reception is about 12 dB too weak for a clean rebuilt reference. |

**Future work**

- Run 12-bit packing on the Pluto+ itself (ARM or FPGA), then repeat the dual-receiver sweep.
- Get the U55C visible to XRT and verify the channelizer on the card with real Pluto recordings.
- Reboot the board to unlock FM; use a directional outdoor antenna (or an LNA) for the roughly 12 dB the TV reference needs.
- Detect real aircraft and check each detection against its ADS-B position.
- Feed the channelizer's FM channels into the radar, so the same aircraft is seen from several towers at once and its position can be fixed.

## 7. Repository guide

```
host/pluto_channelizer/  Python: reference PFB, capture, streaming, radar (ECA/CAF, ATSC, FM, ADS-B)
host/cpp/                C++ UDP receiver and SigMF writer (link stream)
fpga/                    PFB RTL, testbenches, U55C kernel and build scripts
matlab/bistatic/         MATLAB bistatic radar reference
scripts/                 Capture, benchmarking and analysis tools
docs/                    Interfaces, tuning results, channelizer and radar notes
```

The link and channelizer work is merged; the radar work is in PRs #2–#10 until they merge. Start from `docs/tuning.md` (link), `docs/u55c-lab.md` (channelizer) and `docs/bistatic-radar.md` (radar).

```sh
uv sync            # Python environment
uv run pytest      # tests for the models and tools
uv run pluto-budget  # link-budget table
```

### Try the link tools without a board

From the repository root on macOS or Linux, use Python 3.11+, uv, CMake 3.18+
and a C++17 compiler. Build again after changing C++ or switching interpreters.

```sh
uv sync --locked --extra plot --extra sdr
cmake -S host/cpp -B build -DPython_EXECUTABLE="$PWD/.venv/bin/python" -DCMAKE_BUILD_TYPE=Release
cmake --build build --parallel
source .venv/bin/activate
python scripts/demo.py
python -m pytest -q
```

The demo generates two FM stations for two receivers, sends them over local
UDP, and checks the saved samples. One packet is intentionally missing.
Expect 768 of 1,024 pairs on `rx1_ch005` and all 1,024 on the other three
streams. Open the printed `stats.json` path or inspect the adjacent SigMF files.
Each run gets a fresh directory under `captures/`.

To record and verify synthetic data on localhost, compare two start delays
with a fresh process per trial. This uses up to 100 MB of temporary IQ data
at a time and requires no radio. Use a new output directory on each launch.

```sh
nice -n 10 pluto-bench captures/record-check --record --msps 12.5 \
  --encodings ci12_packed_le --receivers 2 --blocks 480 --strategies poll \
  --warmup-ms 0 50 --seconds 1 --repeat 2 --fresh-process
```

Open `captures/record-check/report.md` for the comparison and graphs
(with the plot extra). See [recording benchmarks](docs/tuning.md#recording-benchmarks)
for CPU placement, file retention and the timing definitions.

Both `pluto-bench --record` and `pluto-receive --output DIR` default to
synchronous recording. Add `--writer async` for buffered writes on a
dedicated thread. Use `pluto-bench --record --writer both --repeat 2`
with your usual output path and rate options for a paired comparison.
See the [15-second comparison](docs/tuning.md#compare-synchronous-and-asynchronous-recording)
for the hft02 script, memory limits and metrics.

The demo needs no SDR driver. Tests for the C++ module skip before the build.
Four additional tests require the [libiio emulator setup](docs/tuning.md#emulator).
For the byte layout and example files see [interfaces](docs/interfaces.md).
For benchmarks, results and hardware commands see [tuning](docs/tuning.md).

---

*Note: most of the code in this project was written with AI coding assistants (Claude Code). All measurements were made on the lab hardware described above.*
