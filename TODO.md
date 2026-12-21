# TODO

Three workstreams that run in parallel. Each has its own stack, highest
priority first. Tick a task when it's done and move it to Done.

**board** marks work that needs the Pluto+. **needs X.n** marks a dependency
on another stream. We have SSH access to a shared board. Coordinate a test
window before starting captures, load tests or configuration changes.

Use synthetic IQ and simulated senders to test the shared interfaces
independently of the board and the other workstreams.

## Shared interfaces

See [the shared formats and examples](docs/interfaces.md). Section A's optional
raw and variable-width profile requires explicit opt-in.

- [ ] **I2. Channelizer parameters:** fs, M, oversampling factor, output rate
      per channel. B owns the design. A validates the example configuration.

## A. Link: throughput and latency (`board/`, host tools, `docs/tuning.md`)

Move as many samples per second as possible from the Pluto+ to the host
with no drops and low latency. Start with the existing FPGA image.

- [ ] A3. Measure and tune host throughput and latency over a physical NIC
  - [x] Run 138 macOS loopback trials comparing packet handling, formats and socket buffers. [Results](docs/tuning.md#results--2026-12-20) use the original 20-byte header.
  - [x] Check the [lab host and installed tools](docs/tuning.md#lab-inventory) over SSH.
  - [ ] Build the 24-byte implementation in a user-local Python 3.11+ environment and run the Linux tests.
  - [ ] Compare Linux loopback with a wired two-host baseline, then test rings, coalescing, CPU pinning and busy polling individually.
- [ ] A7. **board** Measure the raw link ceiling in both directions. The host has `iperf3`. Confirm a compatible test endpoint on the board.
- [ ] A8. **board** Verify the host's Python bindings against libiio 0.23. Measure sustained MSPS for 1 RX and 2 RX on the current image, with and without disk writes.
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
- [x] I3. Document the [24-byte UDP header](docs/interfaces.md#i3--udp-payload) and test vector. Verified both directions against `advay/link-tools` using `--wire-version 1` for all three encodings. FPGA producer remains B7.
- [x] A1. Synthetic tones and FM, dual RX delay, phase, noise and SigMF output
- [x] A2. C++ sender and receiver with format and length checks, packet reordering, separate upstream and network loss counters, and loopback latency and throughput tests
- [x] A4. pyadi-iio capture tool, tested with a mock and libiio emulator. Verify overflow register on the board before enabling polling.
- [x] A5. 7020 firmware compatibility checks, `iiod` path and candidate tuning experiments documented in `docs/tuning.md`
- [x] A6. Confirmed SSH access to the [Pluto+](docs/tuning.md#lab-inventory), Zynq-7020 (`soc_id=0x7`), firmware `v0.37-dirty` and a negotiated 1 Gb/s Ethernet link.
