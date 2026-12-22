# PFB channelizer

The FM receiver accepts a 25.6 MSPS complex input and extracts stations on a
200 kHz grid. Each selected station produces one complex baseband sample per
64 input samples. Eight stations from two receivers use 204.8 Mb/s of I/Q
payload at 16 bits each for I and Q.

## Run configuration (I2)

| Parameter | FM profile |
| --- | --- |
| Number of bins | 128, numbered in FFT order |
| Bin spacing | 200 kHz |
| Oversampling | 2× |
| Output sample rate | 400,000 complex samples/s per selected bin |
| Prototype | 2,048-tap Kaiser FIR, 16 taps per branch, beta 8, 125 kHz cutoff |

Tune the LO to a station on the grid. For bins 0–63, add `k × 200 kHz` to
the LO. For bins 64–127, add `(k − 128) × 200 kHz`. At an LO of 98.1 MHz,
bin 5 carries 99.1 MHz and bin 123 carries 97.1 MHz.

Use one `run.json` per run, shared by both receivers. The version-1 fields
are required integers. Channel IDs must be unique and agree with the packet
header. Start a new run ID when the configuration changes or the capture
restarts. [Example run.json](run.example.json)

At 2×, a channel's output Nyquist frequency is 200 kHz. This leaves room for
the FIR transition beyond a station's ±100 kHz band. The floating-point
prototype response is −0.067 dB at 100 kHz and −94.6 dB at the adjacent
station center, 200 kHz away. These figures describe a tone at the specified
offset. Spectral content where neighboring stations overlap passes according
to the same filter response.

## Python reference

`channelize(x, m)` retains the original critically sampled behavior. For the
FM profile, use `oversampling=2`. Keep a `Channelizer` instance across
capture blocks so that an arbitrary block boundary preserves FIR history,
partial hops and channel phase.

```python
import numpy as np
from pluto_channelizer.pfb import Channelizer

n = np.arange(8192)
iq = 900 * np.exp(2j*np.pi*5*n/128) + 450 * np.exp(-2j*np.pi*5*n/128)
pfb = Channelizer(128, oversampling=2)
stations = pfb.process(iq)[[5, 123]]
print(stations.shape)                         # (2, 128)
print(np.abs(stations[:, 32:]).mean(axis=1))  # about [900, 450] ADC counts
```

For output index `j`, the newest input sample is `n = 64(j + 1) − 1`.
The reference for bin `k` is a complex mixer at `−k × fs/128`, followed by
the prototype FIR and sampling at those indices. The PFB computes the same
result by folding the FIR by input index modulo 128 and applying a forward FFT.
Half-hop frames alternate their starting phase by 64. Correcting that rotation
keeps odd-bin center tones at DC. History starts at zero. Frame 31 is the
first with a full FIR window. The linear-phase FIR delay is 1,023.5 input
samples (39.98 µs).

## Fixed point and programmable logic

`channelize_fixed(iq)` in `host/pluto_channelizer/pfb_fixed.py` takes an
integer array shaped `(input_samples, 2)` and returns signed 16-bit values
shaped `(128, complete_hops, 2)`. The last axis holds I followed by Q.

| Stage | Arithmetic |
| --- | --- |
| Input | Signed 16-bit I and Q in ADC counts. Sign-extend the AD9361's 12-bit values. |
| FIR | 18-bit signed coefficients with 16 fractional bits, rounded from `128 × h`. Accumulate 16 products per component in 38 bits. |
| FFT | 24-bit signed values with 6 fractional bits. Seven radix-2 DIF stages, each divided by two. Twiddles use 18 signed bits with 16 fractional bits. |
| Output | Round to integer ADC counts and saturate each component to [−32768, 32767]. |

ROM generation rounds to nearest, ties to even. Arithmetic shifts round to
nearest with ties toward positive infinity. The FIR scale of 128 compensates
for the seven FFT divisions. A settled bin-center tone retains its amplitude.

`fpga/pfb_channelizer.sv` implements one receiver. The clock target is
125 MHz with synchronous active-high reset. A 128-word input FIFO buffers
samples while the FIR scans each hop. The seven FFT stages use delay feedback.
Empty FFT frames drain the pipeline after a finite input burst. A selection
mask discards unwanted bins before the output interface.

| Port | Contract |
| --- | --- |
| `s_axis_tdata[31:0]` | One complex sample, I in bits 15:0, Q in bits 31:16. Transfer on valid and ready. |
| `channel_mask[127:0]` | Set bit `k` to keep bin `k`. Hold constant for the run. An empty mask produces no transfers. |
| `m_axis_tdata[31:0]` | Selected I/Q, packed like the input. Serializing the low byte first gives `ci16_le`. |
| `m_axis_tid[6:0]` | Natural channel ID. The FFT visits IDs in bit-reversed order within each output frame. |
| `m_axis_tuser[63:0]` | Per-channel output sample index. Starts at zero, advances once per hop and feeds I3's first-sample index. |
| `m_axis_tvalid`, `m_axis_tready` | A transfer requires both high. Payload and tags hold during stalls. |

Use one instance per RX and synchronize their resets and input sample zero.
The board adapter must preserve I/Q alignment, cross clock domains as needed
and record any ADC overflow. Backpressure can fill a finite FIFO. The DMA or
packetizer must capture the channel ID and index alongside the samples. For
I3, group transfers by RX and channel and take the index from the first
transfer in each packet.

## Verification and resource use

From the repository root, run the tests with Icarus Verilog (`iverilog` and
`vvp`) on the path. Pytest reports the RTL cases as skipped if either is missing.

```sh
uv run pytest -q
uv run python -m pluto_channelizer.pfb_fixed fpga  # regenerate both coefficient files
```

The float tests compare the PFB to independent direct mixing and filtering.
The RTL tests compare every transferred I/Q word, channel ID and sample index
against the integer reference. Cases include a continuous 25.6 MSPS source
at a simulated 125 MHz fabric clock, FIFO backpressure, reset during a stall,
clipping, a finite burst and an empty selection.

Yosys 0.52 mapped one receiver core to the following 7-series primitives.
The ADC, DMA, packetizer and board design are outside this count.

| Resource | One core | XC7Z020 capacity |
| --- | ---: | ---: |
| DSP48E1 | 52 | 220 |
| RAMB36E1 / RAMB18E1 | 0 / 0 | 140 BRAM36 equivalents |
| Distributed RAM primitives | 700 RAM64M + 46 RAM32M | — |

```sh
(cd fpga && yosys -p 'read_verilog -sv pfb_fft_stage.sv pfb_channelizer.sv; synth_xilinx -family xc7 -top pfb_channelizer -noiopad -noclkbuf; stat -tech xilinx')
vivado -mode batch -source fpga/synth_pfb.tcl -tclargs /tmp/pfb-ooc
```

The Vivado script targets `xc7z020clg400-1` by default and accepts a second
argument for the actual part/speed grade. It writes routed utilization and
timing reports for the standalone core. Timing closure and board throughput
remain to be measured. Board integration starts with a working baseline for
the team's Pluto+ pinout and PS configuration. Insert the PFB between the
aligned ADC I/Q stream and the receive DMA/packetizer. [ADI Pluto HDL reference](https://developer.analog.com/docs/hdl/projects/pluto/)

## Reading

- harris, *Multirate Signal Processing for Communication Systems*.
- Harris, Dick and Rice, “Digital Receivers and Transmitters Using Polyphase Filter Banks for Wireless Communications,” *IEEE TMTT* (2003), especially the twice-oversampled receiver. [Paper](https://doi.org/10.1109/TMTT.2003.809176)
- CASPER PFB/FFT blocks for radio astronomy.
