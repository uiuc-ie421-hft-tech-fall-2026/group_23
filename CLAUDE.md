# pluto-channelizer: notes for Claude

Team project (Prof. Lariviere): tune an ADALM-Pluto+ SDR and its host for
throughput and latency, build an FPGA polyphase channelizer that extracts N FM
channels, and later do passive bistatic radar. See `README.md`.

## Hardware facts that matter

- The Pluto+ here uses a **Zynq-7020 (XC7Z020-CLG400), not the 7010**. Never
  assume 7010 resource limits, part numbers or stock Pluto bitstreams/device trees.
  The PL has 220 DSP48E1 and 140 BRAM36; the PS is a dual-core Cortex-A9.
- RF frontend is an AD9361 (2R2T, 61.44 MSPS max, 12-bit I/Q).
- Host link is 1 GbE.
- Our unit is a Hamgeek ZYNQSDR (LibreSDR/Pluto+ family), 40 MHz refclk. Its
  device tree claims `Z7010/AD9363` for host compatibility; trust `PSS_IDCODE`
  instead. Its LO range depends on a U-Boot setting. See `docs/board.md`.
- Shared interfaces I1–I3 are specified in `docs/interfaces.md`.

## What to work on

`TODO.md` has three parallel stacks: A (link tuning), B (channelizer),
C (bistatic radar), plus shared interfaces I1–I3. Ask which stream if it isn't
clear, then work on that stream's top unchecked task that isn't blocked
(**needs X.n**, or **board** while we don't have a Pluto+ in hand). Tick finished tasks and add new ones in priority order. Don't
change an interface (I1–I3) silently: the other streams build against it.

## Conventions

- `host/pluto_channelizer/pfb.py` is the golden model. Any HDL change must
  keep matching it (or the fixed-point model once it exists). `uv run pytest`.
- Tuning experiments go in the results table in `docs/tuning.md`, with the
  exact change and the measured number.
- Python is managed with `uv`. Large captures (`*.bin`, `*.iq`, `*.sigmf-data`)
  and Vivado build output stay out of git.
