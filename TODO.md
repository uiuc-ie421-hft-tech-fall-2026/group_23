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

See [the shared formats and examples](docs/interfaces.md). Section A's optional
raw and variable-width profile requires explicit opt-in.

- [ ] **I2. Channelizer parameters:** fs, M, oversampling factor, output rate
      per channel. B owns the design. A validates the example configuration.

## A. Link: throughput and latency (`board/`, host tools, `docs/tuning.md`)

Goal: move as many samples per second as possible from the Pluto+ to the host
with no drops and low latency. Needs no PL changes.

- [ ] A3. Repeat the [loopback benchmarks](docs/tuning.md) on two hosts over a real NIC, then test rings, coalescing, CPU isolation and busy polling
- [ ] A6. **board** Get the Pluto+ on the network; record firmware version and confirm it reports a Zynq-7020
- [ ] A7. **board** `iperf3` to/from the Pluto+ to find the raw link ceiling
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

- [ ] C1. Run the MATLAB Radar Toolbox bistatic example
- [ ] C2. Model the Chicago geometry: stations on Willis/Hancock, receiver site, O'Hare/Midway approaches
- [ ] C3. Cross-ambiguity function + direct-path cancellation on synthetic data, at the channel rate from I2
- [ ] C4. Find public FM passive-radar datasets to test C3 on real signals before we have the board
- [ ] C5. **board** Two-channel (ref + surveillance) capture of one station at ~1–2.5 MSPS with stock firmware
- [ ] C6. **board** Cross-ambiguity function on real captures
- [ ] C7. ADS-B ground truth with an RTL-SDR at 1090 MHz (needs an RTL-SDR, not the Pluto+)
- [ ] C8. **board** Run on channelized multi-station output (**needs B8, A2**)

## Done

- [x] Repo scaffold, Python reference PFB, and bandwidth budget script
- [x] I1. SigMF recording format, metadata and reader documented in `docs/interfaces.md`
- [x] I3. UDP packet format documented with a byte-level test vector. FPGA producer remains B7.
- [x] A1. Synthetic tones and FM, dual RX delay, phase, noise and SigMF output
- [x] A2. C++ host receiver and sender, gap and ordering counters, loopback latency and throughput tests
- [x] A4. pyadi-iio capture tool, tested with a mock and libiio emulator. Verify overflow register on the board before enabling polling.
- [x] A5. 7020 firmware compatibility checks, `iiod` path and candidate tuning experiments documented in `docs/tuning.md`
