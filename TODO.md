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

Draft v1 of all three is in `docs/interfaces.md`. Tick each once all three
streams sign off.

- [ ] **I1. Capture format:** SigMF, one stream per file, `ci16_le`/`ci8` on
      disk, hardware identity + all RF settings in a `plutoch:` namespace, gaps as
      `core:global_index` capture segments. All three streams read and write this.
- [ ] **I2. Channelizer parameters:** `run.json` (fs, M, oversampling, output
      rate, receivers and roles, selected bins). Owned by B; C designs its
      processing around the output rate.
- [ ] **I3. Channelized stream wire format:** UDP, 24-byte header with
      `sample_format` (ci16 / ci8 / packed ci12), rx/channel/run ids, per-stream
      `seq` and 64-bit sample index. B produces it, A carries and receives it.
- [ ] Team test from `docs/interfaces.md`: simulated 2-RX stream with one
      dropped packet, detected by A and located by C in MATLAB (**needs A1, A2**)

## A. Link: throughput and latency (`board/`, host tools, `docs/tuning.md`)

Goal: move as many samples per second as possible from the Pluto+ to the host
with no drops and low latency. Needs no PL changes.

- [ ] A0. **board** Remote access: SSH to the board and to a lab host on the same LAN (all link measurements run from there); questions in `docs/board.md`
- [ ] A2b. Faster receiver path if A3 needs it (`recvmmsg` batching or a small C/Rust receiver); Python tops out ~100k pkts/s on loopback
- [ ] A3. Host-side tuning with the fake sender over a real NIC (NIC rings, coalescing, CPU isolation, busy-poll); log in `docs/tuning.md`
- [ ] A4. Capture tool (pyadi-iio → SigMF) with an overflow counter, written now against the pyadi-iio API
- [ ] A5. Research Pluto+ firmware for the 7020 and the `iiod` data path; list candidate board-side knobs
- [ ] A6a. **board** Get the RX LO below 325 MHz (it reports AD9363 limits, so the FM band is unreachable); record the exact U-Boot setting in `docs/board.md`
- [ ] A7. **board** `iperf3` to/from the Pluto+ from the lab host to find the raw link ceiling; the reported practical figure is ~50 MB/s
- [ ] A8. **board** Baseline max sustained MSPS with stock firmware, 1 RX and 2 RX
- [ ] A9. **board** Board-side tuning one knob at a time: IIO buffers, MTU 9000, IRQ affinity, sample packing
- [ ] A10. **board** Custom zero-copy streamer on the ARM in place of `iiod` (if A9 hits a wall)
- [ ] A11. **board** End-to-end test with the real channelizer bitstream (**needs B8**)

## B. Channelizer: PFB on the Zynq-7020 PL (`host/pluto_channelizer/`, `fpga/`, `docs/channelizer.md`)

Goal: extract N chosen FM channels in the PL so the link carries only those.
Nearly all of it runs in simulation against `pfb.py`.

- [ ] B1. Read up on PFBs (see `docs/channelizer.md` reading list)
- [ ] B2. Decide on critically sampled vs 2× oversampled PFB; update `pfb.py` and tests
- [ ] B3. Pick fs and M (power of 2) so the bins line up with the 200 kHz FM grid; publish as I2
- [ ] B4. Fixed-point Python model of the PFB matching the planned HDL bit widths
- [ ] B5. Vivado project from the ADI `projects/pluto` HDL reference, retargeted to the 7020; build the stock design unchanged
- [ ] B6. HDL PFB + channel select, simulated bit-exact against the fixed-point model; DSP48/BRAM count vs 220/140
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
- [x] A1. Synthetic FM generator writing SigMF (`pluto-synth`): wideband for B, per-channel for C, surveillance RX with a delayed/Doppler echo
- [x] A2. I3 receiver with loss/lag counters (`pluto-recv`), tested against a fake sender (`pluto-send`); the team test passes on the host side
- [x] C3d. Kalman tracker in (range, range rate) + end-to-end geometry → IQ → ECA/CAF/CFAR → tracks simulation (`pluto-sim`)
- [x] C3c. ECA stress test at 60–100 dB direct/echo with clutter and 12-bit quantization: cancellation ~51 dB, works to ~80 dB at the ADC; batched ECA erases slow targets in the tap window, so solve over the whole CPI (`eca_stress.py`)
- [x] C2. Chicago geometry model + link budget for any receiver site (`pluto-geometry`), checked against `bistaticFreeSpacePath`
- [x] C4. Public FM passive-radar datasets: none usable (the passiveRadar recording link is dead); record our own (C5). See `docs/bistatic-radar.md`
- [x] C1. Radar Toolbox bistatic TX/RX/target example run headless (`matlab/bistatic/c1_toolbox_example.m`)
- [x] C3. ECA + CAF in MATLAB (`eca.m`, `caf_batches.m`, `read_sigmf_stream.m`), matching the Python reference cell for cell (`tests/test_matlab.py`)
- [x] C3 (Python). ECA + CAF + CFAR reference with `pluto-caf` CLI, tested on synthetic echoes (`docs/bistatic-radar.md`)
- [x] A6. Pluto+ on the network; firmware recorded and XC7Z020 confirmed via `PSS_IDCODE` (`docs/board.md`)
