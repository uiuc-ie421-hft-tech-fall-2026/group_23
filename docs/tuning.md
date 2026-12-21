# Throughput and latency tuning

The question for Section A is how many IQ pairs per second **each receiver**
can deliver reliably, and at what delay. Scope every number to a path.
These are different experiments.

| Path | What it tests |
|---|---|
| `pluto-bench` | C++ sender → local UDP stack → C++ receiver, synthetic payload |
| `pluto-send` → `pluto-receive` on two machines | Host NIC and network with the same packet format, optional disk I/O |
| `iperf3` from the board | TCP performance without radio capture |
| `pluto-capture` | AD9361 → programmable logic → DMA → IIO → board's `iiod` → host libiio → pyadi-iio, optional SigMF writes |

The proposed I3 UDP stream and the radio's existing IIO stream use different
protocols. Packing before a network transfer requires support on its sending
end. Packing a recording on the host cannot increase the board's IIO rate.

## Run the local experiments

Build the [Section A tools](../README.md) and activate the virtual environment.
Use a fresh output directory each time. All rates use decimal units and count
IQ payload only. For example, two receivers × 8 MSPS × 4 bytes/pair =
64 MB/s or 512 Mb/s before packet headers. With 12-bit packing this becomes
48 MB/s, and with lossy 8-bit samples it becomes 32 MB/s.

```sh
pluto-bench captures/loopback-comparison --rates 100 400 600 800 --strategies poll drain --repeat 3 --seconds 1 --plot
pluto-bench captures/dual-16bit --rates 150 200 250 300 350 400 --encodings ci16_le --repeat 3 --seconds 2
pluto-bench captures/same-sample-rate --msps 4 6 8 10 --repeat 3 --seconds 2 --plot
pluto-bench captures/large-buffer --msps 6 8 --encodings ci16_le ci12_packed_le --buffer-bytes 2097152 --repeat 3 --seconds 2
```

* `--rates` holds aggregate Mb/s constant. Narrower formats then send more
  packets per second. `--msps` holds pairs/s per receiver constant, the
  fairer way to evaluate a radio feed. Also try `--receivers 1 2` and
  `--blocks 64 128 256`. Each combination gets a separate CSV row.
* The sender packs synthetic 12-bit counts and paces against a monotonic
  clock, spinning for short waits. `poll` waits before every packet.
  `drain` keeps receiving until the socket is empty. The receiver validates
  headers and orders samples. This test skips disk writes and decoding.
  `codecs.json` measures conversions separately, including memory allocation.
* `environment.json` describes the run. `results.csv` includes actual
  socket buffer size, sender/receiver payload rates, aggregate MSPS,
  slowest receiver MSPS, CPU time as percent of one core, losses and
  timing. `--plot` writes `loopback.png`. A target sets the sample count.
  If sending stalls, the run can last longer. Rates use the longer of the
  send interval and the first-to-last receive interval.
* Every 32nd sequence per stream is timed just before send and just after
  receive using one host clock. p50 and p99 include host scheduling and
  queuing for delivered packets only. A sample index tells us relative
  signal time. It cannot measure one-way latency across machines by itself.

## Results · 2026-12-20

These measurements were made at commit `bbcfd3a` using the original 20-byte
header and truncating ci8 conversion. Current runs use the 24-byte header,
round ci8 samples and record the wire version and actual count per receiver
in the CSV. The rates still exclude all header bytes.

macOS 26.6.2 arm64, Python 3.14, Release build, IPv4 loopback, two receivers,
256 pairs per packet, default reported receive buffer 786,896 bytes.
[All 138 trials](results/2026-12-20-loopback.csv) include slower runs and
ones with loss. Identify a row by sweep and run ID. The first two sweeps
predate the per-receiver columns, so those cells are empty. Each row below
summarizes three trials with medians and the number with zero missing pairs.
p99 is the median of the three individual p99 values.

| Test and encoding | Target Mb/s | Received Mb/s | p99 ms | Loss-free trials |
|---|---:|---:|---:|---:|
| 1 s, poll, 16-bit | 400 | 391.31 | 28.192 | 0/3 |
| 1 s, drain, 16-bit | 400 | 393.92 | 20.446 | 1/3 |
| 2 s, drain, 16-bit | 300 | 300.00 | 0.128 | 3/3 |
| 2 s, drain, 16-bit | 350 | 349.03 | 5.302 | 0/3 |
| 2 s, drain, 16-bit | 400 | 396.05 | 2.370 | 1/3 |
| 6 MSPS/RX, 12-bit | 288 | 286.94 | 16.438 | 0/3 |
| 6 MSPS/RX, 12-bit, 2 MiB buffer | 288 | 288.00 | 7.728 | 3/3 |
| 8 MSPS/RX, 16-bit | 512 | 495.26 | 30.907 | 0/3 |
| 8 MSPS/RX, 12-bit | 384 | 380.59 | 20.472 | 0/3 |
| 8 MSPS/RX, 8-bit | 256 | 247.38 | 56.264 | 0/3 |
| 8 MSPS/RX, 12-bit, 2 MiB buffer | 384 | 371.11 | 91.092 | 0/3 |

![At matched sample rates the loss and latency rise, even for narrower payloads](results/2026-12-20-sample-rate.png)

**What to take to the board.** At 8 MSPS/RX all three encodings need
62,500 packets/s at this block size. Saving bytes leaves that cost unchanged.
Packed 12-bit had no conversion error for any signed 12-bit input, and
8-bit had up to 15 counts of error per component. A larger buffer helped
in the 6 MSPS/RX comparison but increased delay in the 8 MSPS/RX test.
Timing varied across runs. Longer trials on two physical hosts are needed
before choosing a default or claiming a sustainable rate. These tests say
nothing definitive about the cause of the reported 50–60 MB/s on the Pluto+.

## Two-host test without the radio

Use two hosts on the same wired test link. Start the receiver first, replacing
`RECEIVER_IP` with its interface address on both machines. These commands
send 8 million pairs on each of two streams, packed 12-bit, targeting
384 Mb/s for about one second.

```sh
pluto-receive docs/examples/raw/run.json --bind RECEIVER_IP --initial-ms 60000 \
  --expected-samples 8000000 --buffer-bytes 1048576
# On the sender
pluto-send docs/examples/raw/run.json --destination RECEIVER_IP \
  --traffic-samples 8000000 --mbps 384
```

Save each command's JSON output separately. Repeat with `--output captures/nic-01`
on the receiver to include decoding and disk writes. For a longer trial,
increase both sample counts together. On Linux, record `ip -s link`,
`ethtool -S IFACE`, `ethtool -g IFACE`, `ethtool -c IFACE`, `/proc/interrupts`
and `/proc/net/snmp` before and after. Compare interface drops, UDP receive
buffer errors, CPU load and application gaps. First vary socket buffers
and `--strategy`. Then test CPU pinning, NIC rings, interrupt coalescing,
offloads and busy polling individually on a dedicated host where supported.
Keep the original settings for rollback. No script changes NIC or kernel settings.

## Lab inventory

The first SSH session was read-only. Other groups were using the board.
We recorded the negotiated link speed and left the settings unchanged.
Actual throughput and capture rates still need measurements in A7 and A8.

| Component | Observed during inspection |
|---|---|
| Pluto+ silicon | Zynq-7020, two ARMv7 cores online (`0-1`), 1005 MiB RAM |
| Firmware | `device-fw v0.37-dirty`, HDL `dev_prj_2018_r1-1763-ge5660-dirty` |
| Kernel | `5.10.0-98725-g3eae70065be9-dirty`, built October 5, 2023 |
| Ethernet | 1000 Mb/s negotiated, MTU 1500 |
| Board tools | `ad9361-phy` and `cf-ad9361-lpc` present. IIO tools available. No `iperf3` found on PATH. |
| Lab host | Ubuntu x86-64, two Xeon E5-2643 v3 sockets, 12 physical cores, 24 logical CPUs, two NUMA nodes, 62 GiB RAM |
| Host toolchain | CMake 3.22.1, G++ 11.4, Git 2.34.1, Python 3.10.12, pip and `iperf3`. No `uv` or IIO command-line tools found on PATH. |

The device tree reported `Analog Devices PlutoSDR Rev.C (Z7010/AD9363)`.
The [Linux Zynq driver](https://github.com/torvalds/linux/blob/v5.10/arch/arm/mach-zynq/common.c#L108-L111)
exposes a hardware-derived `soc_id`. The board returned `0x7` at
`/sys/bus/soc/devices/soc0/soc_id`, which maps to 7Z020 in
[AMD's device ID table](https://docs.amd.com/r/en-US/ug585-zynq-7000-SoC-TRM/Register-PSS_IDCODE-Details).
The SoC ID identifies the processor/FPGA chip. It does not identify the RF
chip, distinguish the two lab units or establish which firmware image the
professor wants tested next.

The lab host needs a user-local Python 3.11+ environment for this project.
Build and test without the `sdr` extra first. The host has native libiio
0.23, while the locked `sdr` extra selects pylibiio 1.0. Verify a compatible
pair in isolation before A8. The home filesystem had about 25 GiB free
during inspection. Confirm capture storage before starting long recordings.

## Board test plan

Use the following steps during a coordinated test window. Check the board
identity again if the unit or image changes.

1. **Inventory the exact image.** Get the board revision, image build ID,
   FPGA part and bitstream/device tree from the professor. Our target is
   XC7Z020 with AD9361. The public [Pluto+ repository](https://github.com/plutoplus/plutoplus)
   describes a 7010/AD9363 design, and [ADI's firmware](https://github.com/analogdevicesinc/plutosdr-fw)
   is a build reference. Neither establishes compatibility with the lab unit.
   CPU count alone cannot establish the FPGA part. Record the existing image
   and recovery procedure before considering any firmware changes.
2. **Check Ethernet independently.** Run `iperf3 -s` on the board if
   available. [Reverse mode](https://software.es.net/iperf/invoking.html)
   makes the board the sender, the direction of interest. Compare both
   directions and watch board CPU load. Use the board's actual SSH account,
   hostname and network interface below.
3. **Measure IIO separately.** The [IIO daemon](https://developer.analog.com/docs/libiio/main/iiod/)
   exposes local IIO devices over the network. `ad9361-phy` configures
   the receiver. `cf-ad9361-lpc` supplies samples. Check the enabled scan
   layout on the running image. In the professor's example, the latter's
   `voltage0/1` and `voltage2/3` represent the two I/Q pairs, and
   `le:S12/16>>0` means signed 12-bit counts in little-endian 16-bit
   containers. The PHY's `voltage0` and `voltage1` instead configure
   separate receivers. A reported LO range starting at 325 MHz excludes
   broadcast FM. Check readback before trying the 98.1 MHz example.

```sh
mkdir -p captures
ssh BOARD 'sh -s' < board/inspect_device.sh > captures/board-info.txt
sh board/benchmark_network.sh BOARD captures/network-01

# Host with native libiio and the sdr extra, after getting exclusive RX access
pluto-capture --uri ip:BOARD --run-id 101 --center-frequency 1090000000 \
  --sample-rate 8000000 --samples 8000000 --receivers 2 --buffer-size 65536 \
  --output captures/board-101
sh board/benchmark_capture.sh ip:BOARD 1090000000 8000000 110 captures/discard-01 discard
sh board/benchmark_capture.sh ip:BOARD 1090000000 8000000 120 captures/record-01 record
```

`pluto-capture` configures live RX settings using [pyadi-iio](https://analogdevicesinc.github.io/pyadi-iio/buffers/index.html).
It saves actual LO and rate, plus a snapshot of each receiver's settings
and device identity where available. Use `--gain 50` for a manual setting
or `--gain-mode slow_attack` for AGC. `--bandwidth` sets RF bandwidth
in Hz. `--extra settings.json` records arbitrary additional settings from a
JSON object, such as antenna IDs or a verified bitstream revision. Review
context attributes and serial numbers before sharing recordings.

Each capture sweep uses six consecutive run IDs and about five seconds of
samples per run at the chosen rate. It covers 1 and 2 RX with 4096, 16384
and 65536 pairs per buffer. At 8 MSPS, allow about 1.45 GB for a recording
sweep. `discard` includes pyadi-iio's conversions and skips the file writer.
Compare delivered MSPS per RX with the configured rate. Finite timings include
startup, the last full buffer read, and shutdown. Repeat with larger sample
counts and several rates before declaring a limit.

**Overflow monitoring is opt-in.** Only after confirming the image's
[AXI ADC status map](https://analogdevicesinc.github.io/hdl/user_guide/ip_cores/axi_adc/index.html)
and [IIO register access](https://ez.analog.com/linux-software-drivers/f/q-a/109254/libiio-and-ad9361-testing-for-overflows-underflows),
use `--check-overflow` or set `CHECK_OVERFLOW=1` for the sweep.
This reads `0x80000088`, acknowledges sticky UI_OVF with mask 4, clears
stale status before capture and polls after each buffer. The extra calls
can affect throughput. `overflow_intervals` counts reads showing overflow.
It cannot count lost samples, identify their exact position or prove a
gap-free recording. A null value means unavailable or disabled. Check
`overflow_error` and `overflow_requested`. Keep suspect runs out of
phase-sensitive analysis.

**Next decisions.** Compare TCP throughput with IIO discard and record
rates, CPU load on both A9s, IRQ locations and host drops. If TCP is also
slow, investigate link negotiation, CPU and Ethernet settings. If only IIO
is slow, vary buffer sizes/counts and check DMA overruns, copies and daemon
CPU. If only recording is slow, profile host conversions and disk writes.
Test a larger MTU only if the entire path supports it. The current I3 packets
already fit a standard MTU. Evaluate packing on the board or an ARM streamer
only after identifying the limiting stage. Repeat the same tests on each
candidate image and record its identity with the results.

## Emulator

The normal tests include an in-memory radio with injected read failures,
gain settings and overflow flags. For driver and replay tests, build the
[libiio v1.0.0 emulator](https://github.com/analogdevicesinc/libiio/tree/v1.0.0)
locally. This example used macOS, Homebrew dependencies including libxml2
and zstd, and the project's locked `sdr` extra. It leaves system drivers alone.

```sh
git clone --depth 1 --branch v1.0.0 https://github.com/analogdevicesinc/libiio.git build/libiio-src
cmake -S build/libiio-src -B build/libiio -DOSX_FRAMEWORK=OFF -DWITH_EMU_BACKEND=ON \
  -DWITH_USB_BACKEND=OFF -DWITH_SERIAL_BACKEND=OFF -DWITH_ZSTD=ON -DHAVE_DNS_SD=OFF \
  -DCMAKE_PREFIX_PATH=/opt/homebrew -DCMAKE_BUILD_TYPE=Release
cmake --build build/libiio --target iio --parallel 4
DYLD_LIBRARY_PATH=$PWD/build/libiio PLUTO_EMU_XML=$PWD/build/libiio-src/tests/resources/xmls/fmcomms2.xml .venv/bin/python -m pytest -q
```

On Linux use the appropriate library search path (`LD_LIBRARY_PATH`) and
omit the macOS and Homebrew options. The tests use an FMCOMMS2 device
description with known IQ bytes and verify both receiver counts through
the actual Python driver, including a partial final buffer and UDP replay. They exercise
the IIO API and file layout. They cannot simulate FPGA timing, physical RF,
board networking or real overflows.
