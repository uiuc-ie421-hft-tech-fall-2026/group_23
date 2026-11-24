# Throughput and latency tuning

Goal: sustain well beyond the ~10 MSPS stock limit from Pluto+ to host over
GbE, and reduce end-to-end latency. Apply HFT habits: measure first, change
one thing at a time, and record every result.

## Measure first

- Sustained MSPS with no dropped samples (`iio_readdev -b <bufsize> -s ...`,
  pyadi-iio with an overflow counter).
- CPU load on both A9 cores during streaming (`top`, `mpstat`).
- Host side: NIC drops (`ethtool -S`), softirq load, `iperf3` baseline on
  the same link.

## Board-side knobs

- Firmware: Pluto+ firmware build for the **Zynq-7020** (not the 7010).
- IIO buffer size/count, DMA burst size, `iiod` vs. a custom zero-copy streamer.
- Network: MTU 9000 (jumbo frames, if the PHY/MAC support it), UDP vs TCP,
  socket buffer sizes, IRQ affinity to the second A9 core.
- Do data reduction in the PL (the channelizer) so the ARM moves fewer bytes.
- Sample packing: 12-bit samples in 16-bit containers waste 25%.

## Host-side knobs

- NIC: ring buffer size (`ethtool -G`), interrupt coalescing (`ethtool -C`),
  disable GRO/LRO when you care about latency.
- CPU: `isolcpus`/`nohz_full`, pin the receiver thread, `performance`
  governor, busy-poll (`SO_BUSY_POLL`), possibly AF_XDP.

## Results log

| Date | Change | MSPS sustained | Notes |
|---|---|---|---|
