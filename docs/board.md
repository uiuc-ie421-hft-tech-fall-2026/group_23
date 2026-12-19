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
  (RTL8211E/F class), DHCP. Last seen at `10.30.200.22` on the lab network.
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

Settings like these change between boots, which is why I1 records them with
every capture.
