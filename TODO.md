# TODO

Three workstreams that run in parallel. Each has its own stack, highest
priority first. Tick a task when it's done and move it to Done.

Tags: **board** means the task needs a Pluto+ in hand; **needs X.n** means it
waits on another stream. We don't have the board yet, so each stream lists its
board-free work first. Untagged tasks can start today.

The streams stay unblocked by agreeing on the **interfaces** below early and
building against them with stand-ins (synthetic IQ, simulated senders) until
the real piece arrives.

## Interfaces (agree on these first, as a team; no board needed)

Agreed team format (2026-12-20/21) is in `docs/interfaces.md`. It follows
Oviyan's spec on `oviyan/iq-streaming-and-capture`, and both sets of tools
were verified against each other over UDP.

- [x] **I1. Recordings:** a run directory with `run.json` and `rx{N}_ch{NNN}`
      SigMF pairs, `ci16_le` on disk, `pluto:` namespace, gaps as
      `core:global_index` capture segments.
- [x] **I2. run.json:** JSON v1 FM profile (fs, M, oversampling, output rate,
      optional `receivers` roles, selected bins); v2 adds `mode` (fm/raw) and
      `wire_encoding`.
- [x] **I3. UDP:** 24-byte header, version 2, `sample_format` (ci16 / ci8 /
      packed ci12), port 50000.
- [x] Team test: simulated 2-RX stream with one dropped packet. It passes
      with our tools and Oviyan's at either end.

## A. Link: throughput and latency (`board/`, host tools, `docs/tuning.md`)

Goal: move as many samples per second as possible from the Pluto+ to the host
with no drops and low latency. Needs no PL changes.

- [x] A1. Synthetic IQ generator that writes SigMF (I1): tones and FM-modulated channels at chosen offsets; shared test input for B and C
- [x] A2. Host receiver for the I3 stream with drop/latency counters, tested against a fake UDP sender on the host
- [ ] A3. Host-side tuning with the fake sender over a real NIC (NIC rings, coalescing, CPU isolation, busy-poll); log in `docs/tuning.md`
  - [x] Compare receiver warm-up, CPU placement, packet size and socket buffers on hft02 loopback
  - [x] Measure trace allocation with and without SigMF recording and log the 18 trials in `docs/tuning.md`
  - [x] Preallocate bounded TX/RX timestamp storage and test trace coverage, gaps and saved IQ
  - [x] Repeat the five-second recording test on hft02 with dynamic sizing, then check longer runs
  - [x] Measure synchronous write stalls and implement a bounded asynchronous SigMF writer with regression tests
  - [x] Compare sync and async recording on hft02 with `scripts/compare_writers.sh`
- [x] A4. Capture tool (pyadi-iio → SigMF) with an overflow counter, written now against the pyadi-iio API
- [x] A5. Research Pluto+ firmware for the 7020 and the `iiod` data path; list candidate board-side knobs
- [x] A6. **board** Get the Pluto+ on the network; record firmware version and confirm it reports a Zynq-7020
- [ ] A7. **board** `iperf3` to/from the Pluto+ to find the raw link ceiling
  - [x] Measure Pluto+ → hft02 TCP with different sender CPUs, block sizes and zero-copy
- [ ] A8. **board** Baseline max sustained MSPS with stock firmware, 1 RX and 2 RX
  - [x] Verify hft02 can read the PHY and ADC stream settings through libiio without opening an RX buffer
  - [x] Measure 1 and 2 RX at 2 MSPS, sweep 4–12.5 MSPS and repeat dual RX at 8–10 MSPS
  - [ ] Check continuity and sustained performance over longer runs
- [ ] A9. **board** Board-side tuning one knob at a time: IIO buffers, MTU 9000, IRQ affinity, sample packing
  - [x] Profile active IIOD workers and Ethernet interrupts during three dual RX transfers
  - [x] Build and test temporary per-worker CPU affinity and automatic comparisons locally
  - [x] Compare default scheduling and CPU 1 on hardware in an exclusive window
- [ ] A10. **board** Custom zero-copy streamer on the ARM in place of `iiod` (if A9 hits a wall)
- [ ] A11. **board** End-to-end test with the real channelizer bitstream (**needs B8**)

## B. Channelizer: PFB on the Zynq-7020 PL (`host/pluto_channelizer/`, `fpga/`, `docs/channelizer.md`)

Goal: extract N chosen FM channels in the PL so the link carries only those.
Nearly all of it runs in simulation against `pfb.py`.

**Direction change (Prof. Lariviere, 2026-12-20):** he prefers the channelizer
on the **Alveo U55C** over the Pluto+, as a Vitis/XRT-compatible kernel in
the standard shell, with data to and from the host over PCIe. Build it on
hft06; the U55C is on hft02 (currently not visible to `xrt-smi`). Jaymil
owns this stream, so B5–B9 are his to re-plan. See `docs/board.md`.

- [ ] B5. Vivado project from the ADI `projects/pluto` HDL reference, retargeted to the 7020; build the stock design unchanged
- [ ] B7. Packetizer emitting I3, simulated against A2's receiver parser
- [ ] B8. **board** Integrate into the ADI design and run on the Pluto+
- [ ] B9. **board** Webserver on the Zynq ARM for picking channels

## C. Bistatic radar (`matlab/bistatic/`, `docs/bistatic-radar.md`)

Goal: detect aircraft using FM broadcast as the illuminator. Starts in MATLAB
on synthetic data.

- [ ] C3e. Turn bistatic range (+ AoA from the 2-element surveillance array, or a second station) into positions with `bistaticposest`; compare to ADS-B once C7 has data
- [ ] C2b. Pick the receiver site with `pluto-geometry` (far from the towers, view of the approach, roof access). Station data is now from FCC records, including ATSC
- [ ] C5b. ATSC illuminator path: notch the 8-VSB pilot and measure the self-ambiguity of a real WCIU-TV capture (sync sidelobes) before detection; usable now, since UHF is inside the current LO range
- [ ] C5. **board** Two-channel (ref + surveillance) capture of one station at ~1–2.5 MSPS with stock firmware (needs a board with working RX1 + RX2, FM antennas left connected, and A6a)
- [ ] C6. **board** Cross-ambiguity function on real captures
- [ ] C7. ADS-B ground truth at 1090 MHz: ask for Prof. Lariviere's multichannel ADS-B recordings first, otherwise an RTL-SDR
- [ ] C8. **board** Run on channelized multi-station output (**needs B8, A2**)

## Done

- [x] Repo scaffold, Python reference PFB, and bandwidth budget script
- [x] **I2. Channelizer parameters:** fs, M, oversampling factor, output rate
- [x] B1. Read up on PFBs (see `docs/channelizer.md` reading list)
- [x] B2. Decide on critically sampled vs 2× oversampled PFB; update `pfb.py` and tests
- [x] B3. Pick fs and M (power of 2) so the bins line up with the 200 kHz FM grid; publish as I2
- [x] B4. Fixed-point Python model of the PFB matching the planned HDL bit widths
- [x] B6. HDL PFB + channel select, simulated bit-exact against the fixed-point model; DSP48/BRAM count vs 220/140
- [x] C3d. Kalman tracker in (range, range rate) + end-to-end geometry → IQ → ECA/CAF/CFAR → tracks simulation (`pluto-sim`)
- [x] C3c. ECA stress test at 60–100 dB direct/echo with clutter and 12-bit quantization: cancellation ~51 dB, works to ~80 dB at the ADC; batched ECA erases slow targets in the tap window, so solve over the whole CPI (`eca_stress.py`)
- [x] C2. Chicago geometry model + link budget for any receiver site (`pluto-geometry`), checked against `bistaticFreeSpacePath`
- [x] C4. Public FM passive-radar datasets: none usable (the passiveRadar recording link is dead); record our own (C5). See `docs/bistatic-radar.md`
- [x] C1. Radar Toolbox bistatic TX/RX/target example run headless (`matlab/bistatic/c1_toolbox_example.m`)
- [x] C3. ECA + CAF in MATLAB (`eca.m`, `caf_batches.m`, `read_sigmf_stream.m`), matching the Python reference cell for cell (`tests/test_matlab.py`)
- [x] C3 (Python). ECA + CAF + CFAR reference with `pluto-caf` CLI, tested on synthetic echoes (`docs/bistatic-radar.md`)
