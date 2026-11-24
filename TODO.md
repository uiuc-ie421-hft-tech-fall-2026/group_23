# TODO

Task stack, highest priority first. Tick a task when it's done and move it to Done.

## Now

- [ ] Get a Pluto+ on the network; record its firmware version and confirm it reports a Zynq-7020
- [ ] Baseline: max sustained MSPS over Ethernet with stock firmware (log in `docs/tuning.md`)
- [ ] Baseline host: `iperf3` to/from the Pluto+ to find the raw link ceiling
- [ ] Read up on PFBs (see `docs/channelizer.md` reading list)
- [ ] Run the MATLAB bistatic radar example

## Next

- [ ] Decide on critically sampled vs 2× oversampled PFB; update `pfb.py`
- [ ] Pick fs and M (power of 2) so the bins line up with the 200 kHz FM grid
- [ ] Fixed-point Python model of the PFB matching the planned HDL bit widths
- [ ] Set up a Vivado project from the ADI `projects/pluto` HDL reference, retargeted to the 7020
- [ ] Host receiver for channelized UDP stream

## Later

- [ ] Webserver on the Zynq ARM for picking channels
- [ ] Two-channel (ref + surveillance) capture for bistatic radar
- [ ] Cross-ambiguity function on real captures

## Done

- [x] Repo scaffold, Python reference PFB, and bandwidth budget script
