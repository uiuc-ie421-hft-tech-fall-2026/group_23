# The board we actually have

From a teammate's inspection over SSH (`NOTES_plutoplus_config.md`) and
Prof. Lariviere's IIO dumps, Dec 2026. Update this when firmware or U-Boot
settings change.

## Identity

- **Hamgeek AD936X ZYNQSDR**: third-party board in the LibreSDR / Pluto+
  family. Zynq-7020 + AD9361.
- **Silicon is XC7Z020**, rev 2: `devmem 0xf8000530` → `PSS_IDCODE 0x23727093`
  (device ID `0x3727`; a 7010 would be `0x3722`); `/sys/bus/soc/devices/soc0/soc_id`
  → `0x7`.
- **The device tree lies**: `/proc/device-tree/model` says
  `Analog Devices PlutoSDR Rev.C (Z7010/AD9363)` so stock host software
  recognises it. Tools that record hardware must read `PSS_IDCODE`, not the
  model string. **Never flash a Z7010 `BOOT.BIN`/`boot.frm`**; use a Z7020
  LibreSDR/Pluto+ target.
- Reference clock: **40 MHz** external TCXO (`clocks/*/clock-frequency` =
  `0x02625a00`), `adi,xo-disable-use-ext-refclk-enable`.
- 2R2T enabled in the device tree (`adi,2rx-2tx-mode-enable`); U-Boot's
  `adi_loadvals` sets `compatible = "ad9361"`.

## Network

- `eth0`: Zynq GEM0 (`ethernet@e000b000`), external RGMII PHY at MDIO 1
  (RTL8211E/F class), DHCP. Seen at `10.30.200.22` during inspection and at
  `10.30.200.47` from hft02 (2026-12-21). It's DHCP, so check the address each session.
- `usb0`: USB gadget, static `192.168.2.1` (stock Pluto).

## Firmware (`/opt/VERSIONS`)

```text
device-fw v0.37-dirty
hdl dev_prj_2018_r1-1763-ge5660-dirty
buildroot 2021.02.7-adi-6643-g0d5db4-dirty
linux adi-xilinx-2020.1-98725-g3eae700-dirty
u-boot-xlnx v0.20-PlutoSDR-25-g90401c-dirty
```

Vendor LibreSDR v0.37 build (2023-10-05) of ADI `plutosdr-fw` with local
changes in every submodule (hence `-dirty`): LibreSDR device tree (GEM0, 2R2T,
ext refclk), Z7020 block design, MIO init for GbE, DHCP on `eth0`. Source
lineage: `hz12008/LibreSDR`; newer Z7020 firmware: `F5OEO/tezuka_fw`,
`plutoplus/plutoplus`. The `.dtb` was built with `dtc -@` (`__symbols__`
present), so overlays work.

To keep a copy for rebuilding firmware:

```sh
scp root@<board>:/sys/firmware/fdt ./hamgeek_7020.dtb
dtc -I dtb -O dts -o hamgeek_7020.dts hamgeek_7020.dtb
ssh root@<board> "zcat /proc/config.gz" > ./hamgeek_7020.config
```

## IIO view (as last seen)

- `cf-ad9361-lpc` (`iio:device4`): scan elements `in_voltage0..3` =
  RX1 I, RX1 Q, RX2 I, RX2 Q, each `le:S12/16>>0` (12-bit sign-extended in
  int16 LE). `sampling_frequency` was 8 MSPS.
- `ad9361-phy`: `in_voltage0_gain_control_mode = manual`,
  `hardwaregain = 71 dB`, range `[-1 1 73]` dB. Input port so far always
  `A_BALANCED`.
- **RX LO range was `[325000000 1 3800000000]`**, the AD9363 limits. The FM
  band (88–108 MHz) is out of reach in that mode. A different U-Boot setting
  (and a reboot) gets it down to 70 MHz; an FPGA/firmware change reportedly
  gets ~40–45 MHz. The exact setting still needs recording here.

- **IIO naming.** `voltageN` means different things on the two devices.
  On `ad9361-phy` (gain, AGC, port), `in_voltage0`/`in_voltage1` are the
  **RX1/RX2 SMA inputs**. On `cf-ad9361-lpc` (the sample stream), `voltage0..3`
  are **RX1 I, RX1 Q, RX2 I, RX2 Q**.

Settings like these change between boots, which is why I1 records them with
every capture.

## Status from Prof. Lariviere (Dec 2026)

- **There are two boards.** One has a **defect on RX1**, which took a week
  or two to troubleshoot. We don't yet know which board, or whether its RX2
  still works. Passive radar needs RX1 + RX2 on the same board.
- **There's an external 10 MHz reference:** rubidium → Si5386 → the 10 MHz
  reference input, working for the first time. The clock source can
  therefore be the 40 MHz TCXO or the external 10 MHz, and I1 metadata
  records which (`refclk_source`). If both boards share it, that's 4
  coherent channels (useful for AoA, task C3e).
- **Measured GbE throughput is about 50 MB/s (400 Mb/s), not 1 Gb/s**, which
  he attributes to an inefficient network path on the board. At 4 B/sample
  that's ~12.5 MSPS total, ~9.4 MSPS with 12-bit packing. One RX of the full
  FM band at 25.6 MSPS (102 MB/s, 77 MB/s packed) doesn't fit, so the
  channelizer (B) is required for wideband work, and raw captures (C5) must
  stay at a few MSPS.
- **A "new advanced image"** is ready to test. Its changes and source are
  unknown so far.
- He records **multichannel ADS-B** now and needs higher sample rates for
  it. That's a possible source of ground truth for C7.
- **Manavi Chaudhry** (repo collaborator) works on related projects.

## Remote access

The whole team works remotely (Oviyan is in India, about 11.5 h ahead of
Chicago), so the board is used over the network.

**Path (2026-12-21):** browser → Guacamole → SSH session on the lab host
**hft02** → `ssh root@10.30.200.47` (the Pluto+). Guacamole itself is
the standard Apache gateway for browser-based remote access. The hft02
setup is the course's own, so we have no direct SSH or VPN from home.
In practice:

- Everything that talks to the board (`iio_*`, `pluto-radar-capture`, iperf3)
  runs **on hft02**, with `--uri ip:10.30.200.47`.
- Copy and paste go through Guacamole's side menu (Ctrl+Alt+Shift).
  Getting files out depends on whether its file-transfer drawer is enabled
  for hft02. If it isn't, move code in with `git pull` on hft02 and results
  out with `git push` (small files only).

What hft02 has, per Oviyan's read-only inspection on 2026-12-21:
- Ubuntu x86-64, 2× Xeon E5-2643 v3 (24 threads, 2 NUMA nodes), 62 GiB
  RAM, about 25 GiB free in home.
- Python 3.10, `iperf3`, native libiio **0.23** (no IIO command-line
  tools), no `uv`.
- Other groups use the same board, so coordinate a window before captures
  or setting changes.

From Prof. Lariviere on Discord, 2026-12-20:
- **Put data on `/mnt/hd2/fa26-ie421-grp23`.** `/home` on hft02 has
  very little space.
- **The team also has hft06** through Guacamole: 16 cores up to 5.8 GHz,
  with Vivado 2024.2 and 2025.1 installed. Build FPGA designs there.
- **hft02 has an Alveo U55C** that XRT should control. As of 2026-12-20
  evening, `xrt-smi examine` showed zero devices on hft02. The professor
  may move us to another machine for it.
- **He'd rather the channelizer target the U55C than the Pluto+** ("there
  isn't 'one' Pluto+"). It should be Vitis/XRT compatible so it loads in
  the standard shell, taking data to and from the host over PCIe. AMD's
  official GitHub examples of adding custom IP to an XRT shell design are
  the starting point. Jaymil has the PFB built on hft06.
- He was burning a microSD with a new board image.
- Jaymil confirmed `ssh root@10.30.200.47` from hft02 reaches the Pluto+.

Probe from hft02 (2026-12-21): the board still runs v0.37-dirty (not the
new image yet). The LO range is still `[325000000 1 3800000000]` on both
LOs, so FM is unreachable. RX sampling range is 520,833 S/s to 30.72 MS/s.
pyadi-iio with pylibiio 0.25 works against hft02's libiio 0.23.

That means:

- **Throughput and host tuning (A3, A7–A9) must run on a host on the same
  LAN as the board.** Measuring from home measures the home connection.
- **Captures are written on that lab host** and processed there, or
  decimated before copying.
- **Physical changes need someone in the lab:** antennas, cables,
  power-cycling, and recovery from a bad flash (DFU needs USB).

## Open questions for Prof. Lariviere

The step-by-step plan for the first session is in `docs/board-session.md`.

Most important first. 1–3 decide whether remote work is practical; 4–5
decide whether FM capture is possible at all.

1. ~~Access path.~~ Answered: Guacamole → hft02 → `root@10.30.200.47`.
   Still open: can we get file transfer, or plain SSH to hft02?
2. **Lab host (hft02).** Do we have sudo there to tune the NIC
   (`ethtool`, IRQ affinity, `isolcpus`) and install `libiio-utils`?
   (Storage is answered: `/mnt/hd2/fa26-ie421-grp23`.) Why does
   `xrt-smi` see no U55C on hft02?
3. **What we can't do remotely.** Who reboots or power-cycles (is there a
   smart plug or remote reset)? What's the recovery plan for a failed
   flash? Can we change U-Boot settings ourselves?
4. **LO below 325 MHz.** What's the exact U-Boot setting for 70 MHz, or does
   the new image do it? Until then the FM band can't be reached.
5. **Which board has the bad RX1,** and what are the symptoms? Can he leave
   FM antennas on both RX inputs of a good board: a dipole for reference
   and something directional for surveillance, back toward the towers?
6. **Existing recordings** (two-channel FM, ADS-B) we can reach on a lab
   machine, and their format.
7. **The new image.** What does it change (network path, LO range, FPGA
   design)? Is the source or HDL available (B5/B8 need a baseline design)?
   Does it use the 10 MHz reference? Can both boards share it?
8. **How the 50 MB/s was measured** (tool, buffer size, 1 or 2 RX), to log
   it as the A baseline.
9. **Access window.** How long do we have it, and which slots? Other
   projects use the same board (Oviyan saw them on it on 2026-12-21).
10. **Overlap and deliverables.** What is Manavi working on, and what are
    the deadline and the expected demo?

## Why FM is out of range, and the likely fix (checked 2026-12-22)

Read-only checks over ssh:

- `dmesg`: `Machine model: Analog Devices PlutoSDR Rev.C (Z7010/AD9363)`, then
  `ad9361_probe : enter (ad9363a)`. The driver runs the chip as an AD9363,
  and the AD9363's LO range is exactly the 325 MHz–3.8 GHz we see.
- `fw_printenv`: `attr_name=compatible`, `attr_val=ad9361`, `mode=2r2t`,
  `maxcpus=2`. `adi_loadvals` ends with
  `fdt set /amba/spi@e0006000/ad9361-phy@0 compatible ad9361`. That's the
  standard Pluto unlock to 70 MHz–6 GHz.
- Uptime is 11 days. The setting is saved but wasn't in effect at the last
  boot.

So a **reboot** of the board will very likely unlock FM, with no new SD
image needed. This is untested. The board is shared (the GPS group, the
team) and gets its address by DHCP, so a reboot needs agreement first, and
someone should check the board's IP afterwards. After a reboot, verify with
`pluto-radar-capture --probe-only | grep -A1 frequency_available` (expect
`[70000000 1 6000000000]`) and check dmesg for `(ad9361)`.
