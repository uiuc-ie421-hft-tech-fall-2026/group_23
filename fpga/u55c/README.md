# PFB channelizer on an Alveo U55C

This add-on reuses the RTL, coefficient ROMs and Python model from
[pluto-channelizer PR #1](https://github.com/AamindMandragora/pluto-channelizer/pull/1).
Run the commands below from the
repository root. The add-on leaves the project's capture and packet formats unchanged.

## What to test first

The first test sends 4,096 synthetic complex samples through the 128-bin
channelizer. At 25.6 MS/s the tones are at +1 MHz and −1 MHz. Bins 5 and 123
each produce 64 outputs. The checker compares all **128 records** against the
fixed-point Python model, including filter startup, signed I/Q, bin and frame.
It reports the first mismatching record.

The XRT host copies a buffer over PCIe to card memory. The HLS reader streams
that buffer into the free-running RTL. An HLS writer puts the selected outputs
in another card buffer, which XRT copies back to the host. The writer starts
first so it can accept the earliest output. Only the two memory movers need
XRT start commands. The installed shell provides PCIe and DMA.

This is a correctness test for independent captures. Each job clears the FIR
history and restarts frame numbering. Processing a file after it reaches the
host does not change the Pluto's Ethernet capture limit.

## 1. Run without a card

With the project's Python dependencies and Icarus Verilog installed, run

```bash
uv run --frozen python fpga/u55c/check.py sim
uv run --frozen pytest -q
```

The simulation sends four jobs through one RTL instance, with input gaps,
output stalls and a forced stall on every final record. It checks all 5,381
records including TLAST. It exercises the wrapper and PFB directly. HLS,
PCIe and the shell enter the test only in subsequent steps.

## 2. Identify the installed platform

On **hft02**, load the lab's XRT environment. A typical installation uses
`source /opt/xilinx/xrt/setup.sh`. Run `xbutil examine` or, on newer
installations, `xrt-smi examine`. Identify the assigned U55C, its XRT device
index and the running shell. Use the lab's compatible DMA-enabled development
platform for that shell. Keep the existing base shell in place.

On **hft06**, load one matching Vitis and Vivado release. Start with 2024.2
if the lab supports that platform with it. Check the tools and platforms.

```bash
vivado -version
v++ --version
platforminfo --list
```

The build needs Vitis with HLS, the Vivado U55C device files, and the matching
U55C development platform (`.xpfm`). If the platform is missing, ask the lab
which development package corresponds to the card's shell before building.

## 3. Build on hft06

Set `PLATFORM` to the absolute path of that .xpfm and `PFB_BUILD` to a fresh
directory on large scratch storage available on hft06. Keep build products out
of the repository and the limited home directory.

```bash
platforminfo -p "$PLATFORM"
bash fpga/u55c/build.sh hw "$PFB_BUILD" "$PLATFORM"
```

Vivado packages the AXI4-Stream RTL as `pfb_stream.xo` with `ap_ctrl_none`.
Vitis compiles the two memory movers and links the three kernels using
`link.cfg`. The requested clock is 125 MHz. Check the link and timing reports
before claiming a clock rate. The expected output is `$PFB_BUILD/pfb.xclbin`.

For hardware emulation, use `hw_emu` in place of `hw` with a separate build
directory and an emulation-capable platform. Build the host there too, then
run the check from step 4 on the emulation machine with
`XCL_EMULATION_MODE=hw_emu`, `EMCONFIG_PATH` set to that directory and device 0.
Use the emulation xclbin only with the emulator.

## 4. Run on hft02

Set `PFB_WORK` to your team data directory. Use a personal
subdirectory and copy the **hw** build's `pfb.xclbin` into it. Use the same
source revision on both machines. With the XRT development environment loaded
and `DEVICE` set to your assigned integer index, run the following when the card
is available to your team. The XRT test loads a user design on that device.

```bash
work="${PFB_WORK:?set the data directory}/$USER/pfb"
mkdir -p "$work"
bash fpga/u55c/build.sh host "$work"
unset XCL_EMULATION_MODE
uv run --frozen python fpga/u55c/check.py xrt --device "${DEVICE:?set the assigned index}" \
    --host "$work/pfb_xrt" --xclbin "$work/pfb.xclbin"
```

Expected result on success is `PASS  4096 samples, 128 exact XRT output records`.
For a short recording, append `--iq "$work/clip.ci16" --bins 5 123`. Supply
one channel of **headerless** little-endian signed 16-bit I then Q. First
decode any packet headers, sample-format fields or other container metadata
with the team's capture software. Use complete 64-sample hops. The reference
checker loads the entire clip into memory, so start with a small file.

## Buffer layout for this test only

| Buffer | Representation |
| --- | --- |
| Input mask | Four little-endian 32-bit words, low word first. Set bit k to select bin k. At least one bit must be set. |
| Input samples | One 32-bit word per sample, low 16 bits I and high 16 bits Q. The reader asserts TLAST on the final sample. |
| Output records | Each 16-byte record uses Python struct format `<hhIQ` for signed I, signed Q, unsigned bin and unsigned frame index. |
| Record count | `(samples / 64) × selected bins`. Records follow the FFT's bit-reversed order within each frame. The final selected bin of the final frame carries TLAST. |

For persistent output, create the test job with `make_job` in `check.py` and
save its first return value as bytes. Run
`pfb_xrt DEVICE XCLBIN INPUT.job OUTPUT.records` with distinct paths. The
ordinary Python checker uses temporary files and deletes them after comparison.

## AMD examples used for the design

- [Free-running RTL kernel between memory movers](https://github.com/Xilinx/Vitis_Accel_Examples/tree/2024.2/rtl_kernels/rtl_streaming_free_running_k2k) shows the stream wiring in `myadder.cfg`. Its host uses OpenCL.
- [Native XRT streaming host](https://github.com/Xilinx/Vitis_Accel_Examples/blob/2024.2/host_xrt/streaming_free_running_k2k_xrt/src/host.cpp) shows buffer banks, transfers and launch order. This host uses the XRT hardware-context API.
- [Packaging an RTL kernel](https://github.com/Xilinx/Vitis-Tutorials/tree/2024.2/Hardware_Acceleration/Feature_Tutorials/01-rtl_kernel_workflow) covers Vivado IP packaging and Vitis linking.

See [the lab results](../../docs/u55c-lab.md) for the completed 2024.2 hardware build, replay measurements and outstanding on-card tests. The lab build uses the same design with ROMs embedded at packaging time.
