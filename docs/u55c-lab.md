# Pluto channelizer on the Alveo U55C

Jaymil Parikh · IE 421 · Group 23

The team is exploring FM broadcast signals for passive radar. This work covers a polyphase filter bank (PFB) and a U55C port. The original Zynq design is the source of the streaming RTL. In this experiment a Linux host receives a recording from the Pluto over Ethernet. The accelerator sits downstream of that transfer. Reducing the channel count on the U55C can reduce subsequent processing or storage, but cannot reduce the sample rate already sent over Ethernet.

## Reproduce the demo without hardware

From the repository root, use Python 3.11 or newer with NumPy, SciPy and pytest. Install Icarus Verilog for the RTL tests. With uv installed, run

```bash
uv sync --frozen --group dev
uv run --frozen pytest -q
uv run --frozen python tools/pfb_lab/demo.py
uv run --frozen python fpga/u55c/check.py sim
uv run --frozen python tools/pfb_lab/pack.py
python3 tools/pfb_lab/dist/PFB_U55C.zip sim
python3 tools/pfb_lab/test_rx.py
```

The demo generates a two-tone input and compares integer outputs against known amplitudes. It also calculates power asymmetry using [the 128 measured bins](pfb_results/power.csv). The values are rounded to the precision in the [exported spectrum](pfb_results/spectrum.svg). The radio recording and the Vivado build tree remain on lab storage. No radio or U55C is required for these commands.

## Design

The [Python and RTL specification](channelizer.md) gives the filter shape, coefficient widths and phase conventions. In both runs the filter has 128 branches of 16 taps each. The hop is 64 samples. One output appears per hop in each selected bin. After startup, filter history is shared between successive frames of the same capture. Independent jobs reset the history.

| Parameter | FM design example | Pluto replay |
| --- | ---: | ---: |
| Complex samples per second | 25,600,000 | 2,000,000 |
| Bin spacing | 200,000 Hz | 15,625 Hz |
| Sample rate per selected bin | 400,000 S/s | 31,250 S/s |
| Selected bins | 5 and 123 for the two-tone test | All 128 |

At 25.6 MS/s, one receiver produces 102.4 MB/s of raw signed 16-bit I/Q pairs. Eight selected channels would contain 12.8 MB/s of sample payload at 400 kS/s each. This excludes headers and metadata. The diagnostic XRT format stores a full 16-byte record with every output. Its overhead is intentionally different from that payload calculation.

The [U55C code](../fpga/u55c/README.md) uses stock PCIe and DMA support. The host supplies a 128-bit mask and I/Q samples. The HLS reader, free-running RTL and HLS writer form a stream. The host starts the writer first and compares the returned signed I/Q, bin and frame number with the CPU model. The offline job format is independent of the team's network packet headers.

## What ran

| Check | Evidence | Scope |
| --- | --- | --- |
| Python and hardware simulation | 19 project tests passed with Icarus installed | Includes direct mixing, FIR history, quantization, stalls and reset |
| U55C streaming wrapper | 4 consecutive jobs, 5,381 exact simulated records with TLAST | Independent of the physical shell |
| Two-tone standalone regression | 4,096 inputs, 128 matching simulated records | Bins 5 and 123 settle at 900 and 450 counts |
| Hardware build | Vitis 2024.2 created pfb.xclbin in a successful hardware link | U55C platform xilinx_u55c_gen3x16_xdma_3_202210_1, 125 MHz requested |
| Host | C++ host compiled on hft02 with XRT 2.19.194. Image checksum matched. | XRT reported zero devices. No on-card throughput or correctness claim. |
| Pluto receive | 8,388,608 bytes received in 1.052 s, 7.972 MB/s reported by the capture tool | One pair at 2 MS/s. Short transfer, with no guarantee of continuity or peak speed. |
| CPU replay | 32,768 frames, 4,194,304 records | Real input, 32,737 settled frames used for power |

The recorded xclbin SHA-256 was `e954611e90436adf710538417b71ea56345c77454ef626ae9ebe028482d12458`. Review the routed timing report before claiming an achieved clock.

## Independent signal check

![Mean power after channelization](pfb_results/spectrum.svg)

Bin 4 at +62.5 kHz averaged 1.44888 counts², while bin 124 at −62.5 kHz averaged 0.82170 counts². The ratio is +2.46 dB. Every other mirrored pair was within 0.19 dB. An independent 8,192-point Hann FFT on the original I/Q data found +3.205 dB asymmetry over equal-width bands. Their filter weights and rounding differ from the PFB. Removing the recording mean changed center-band power from 5.73885 to 5.73925 counts², so a constant offset alone cannot explain that energy.

A separate 65,536-point FFT found a maximum at +63,934.33 Hz relative to the 1,574,919,998 Hz LO. All 32 slice maxima in the band fell within two FFT bins (61.04 Hz) of that line. This establishes that the feature was present at the input. It does not identify the source. The optional GPS L1 C/A search found no PRN meeting the two-block criteria in the first 40 ms. This narrow screen cannot exclude GPS signals.

## Portable build and replay

`tools/pfb_lab/pack.py` assembles three Python ZIP applications in `tools/pfb_lab/dist` using source from this tree. It embeds the ROMs into the standalone RTL and generates the known two-tone vectors. See [build instructions](../tools/pfb_lab/build/README.md) and [card test instructions](../tools/pfb_lab/build/CARD.md). Use an authorized lab data directory for PFB_WORK. Set PFB_RADIO to the assigned Pluto address without an ip prefix. The capture uses existing receiver settings. Leave --capture off for a metadata-only check.

```bash
python3 tools/pfb_lab/pluto_rx.py
python3 tools/pfb_lab/pluto_rx.py --capture
# Set CAPTURE to the directory printed above. Use the 2 MS/s profile for the probe.
python3 tools/pfb_lab/dist/PFB_Replay.zip "$CAPTURE"
python3 tools/pfb_lab/pluto_check.py "$CAPTURE"
python3 tools/pfb_lab/dist/Pluto_Probe.zip "$CAPTURE" --gps
```

On a compatible build server run `python3 PFB_U55C.zip build`, followed by `python3 PFB_U55C.zip status`. Copy PFB_Card.zip from the successful build to the card host. Source the XRT setup script and run `xrt-smi examine`. The `host` action compiles only. For a fresh build, copy its SHA-256 from the trusted build log into IMAGE_SHA. Run the device test only on an available assigned card with a matching shell.

```bash
source /opt/xilinx/xrt/setup.sh
xrt-smi examine
python3 PFB_Card.zip host
# Both device and image must be selected explicitly for this on-card test.
python3 PFB_Replay.zip "$CAPTURE" --card PFB_Card.zip \
  --expected-sha256 "${IMAGE_SHA:?set to the trusted build digest}" \
  --device "${DEVICE:?set the assigned XRT index}"
```

The final command loads a user image through XRT, tests two tones first, and then compares all capture records against a fresh CPU reference. This is the outstanding physical verification step. See the [signal probe notes](../tools/pfb_lab/probe/README.md) for sources and screening limits.
