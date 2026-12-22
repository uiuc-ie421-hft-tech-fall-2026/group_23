# pluto-channelizer

Low-latency, high-throughput tuning of the **ADALM-Pluto+** SDR and its host,
plus an on-FPGA **polyphase filter bank (PFB) channelizer** that pulls N chosen
FM channels out of a wideband capture so the gigabit Ethernet link isn't
saturated. The longer-term goal is **passive bistatic radar**: using broadcast
FM transmitters (e.g. on the Willis/Sears Tower and John Hancock Center) as
illuminators to detect aircraft.

Advisor: Prof. David Lariviere. Team: Oviyan Gandhi, Advayth Pashupati, Jaymil Parikh.

## Hardware: read this before asking an LLM anything

- **SoC: Xilinx Zynq-7020 (XC7Z020), not the 7010** that stock Pluto docs and
  most LLMs assume. The 7020 has about 3× the logic, 220 DSP48E1 slices (vs 80) and
  140 BRAM36 (vs 60), plus a dual-core Cortex-A9.
- RF: Analog Devices AD9361 (2T2R, 70 MHz–6 GHz, up to 56 MHz bandwidth,
  61.44 MSPS max, 12-bit).
- Host link: 1 Gb/s Ethernet (and USB 2.0).

## Why this is hard (bandwidth budget)

| Stream | Rate | Link load |
|---|---|---|
| 20 MHz FM band, 1 RX, 16-bit I/Q at 25 MSPS | 100 MB/s | **800 Mb/s**: ~at GbE practical limit |
| 2 RX (ref + surveillance) at 25 MSPS | 200 MB/s | **1.6 Gb/s**: doesn't fit |
| N=8 FM channels, 2 RX, at 250 kSPS each | 16 MB/s | 128 Mb/s: easy |

The group has seen roughly 50–60 MB/s in the current recording workflow.
At 4 bytes per IQ pair, 50 MB/s is 12.5 MSPS total, or 6.25 MSPS per input
with two receivers. The limiting stage still needs measurement on our board.
Run `uv run pluto-budget` to recompute the bandwidth budget.

## Workstreams

The three run in parallel, decoupled by shared interfaces (capture format,
channelizer parameters, stream wire format). Per-stream task stacks are in
`TODO.md`.

1. **Throughput / latency tuning:** firmware, kernel, IIO buffers, DMA, NIC and
   host (IRQ affinity, ring buffers, busy-polling, CPU isolation). Measure
   first, then tune. See `docs/tuning.md`.
2. **PFB channelizer:** prototype in Python (`host/pluto_channelizer/pfb.py`),
   then port to the Zynq PL in `fpga/`. See `docs/channelizer.md`.
3. **Bistatic radar:** MATLAB Radar Toolbox model first
   (<https://www.mathworks.com/help/radar/bistatic-radar.html>), then real
   captures. See `docs/bistatic-radar.md`.

## Layout

```
host/pluto_channelizer/  Python: reference PFB, bandwidth math, capture tools
host/cpp/                C++17 UDP sender, receiver and IQ codecs
tests/                   pytest for DSP, recording, networking and device emulation
fpga/                    HDL / Vivado / HLS for the Zynq-7020 PL
board/                   Pluto+ firmware, device tree, ARM-side config
matlab/bistatic/         MATLAB bistatic radar models
docs/                    design notes and research
```

## Getting started

```sh
uv sync                  # creates .venv with numpy/scipy/pytest
uv run pytest            # checks the reference channelizer
uv run pluto-budget      # prints the link-budget table
uv run pluto-synth --help  # synthetic SigMF recordings; see docs/tuning.md for send/recv
uv sync --extra sdr      # adds pyadi-iio (needs libiio installed)
```

## Section A · Try the stream without a board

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

The [I3 sender and receiver](docs/interfaces.md#i3--udp-payload) use a
24-byte header on UDP port 50000. Rebuild the C++ module after updating.
Both tools default to wire version 2. To exchange packets with
`advay/link-tools`, add `--wire-version 1` to the tool on this branch.
The previous 20-byte protocol is retired.

The demo needs no SDR driver. Tests for the C++ module skip before the build.
Four additional tests require the [libiio emulator setup](docs/tuning.md#emulator).
For the byte layout and example files see [interfaces](docs/interfaces.md).
For benchmarks, results and hardware commands see [tuning](docs/tuning.md).
