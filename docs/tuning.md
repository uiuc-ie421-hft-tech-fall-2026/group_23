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

## Stream A tools

All speak the interfaces in `docs/interfaces.md`.

```sh
uv run pluto-synth --out captures/synth --seconds 1 --wideband --channels  # A1: SigMF test input
uv run pluto-recv --run run1.json --out captures/rx                        # A2: receive I3, count loss/lag
uv run pluto-send --write-run run1.json --seconds 10                       # fake board, real-time
uv run pluto-send --max-rate --pool 64 --seconds 20                        # stress: replayed payloads
uv run pluto-send --drop 1:5:100                                           # drop rx 1, ch 5, seq 100
```

The receiver reports per-stream lost packets and the exact missing sample
ranges, kernel UDP drops (`RcvbufErrors`, system-wide) and arrival-lag
spread against the sample clock (only meaningful when the sender is paced
in real time).

## Results log

| Date | Change | MSPS sustained | Notes |
|---|---|---|---|
| 2026-12 | Prof. Lariviere's observation, Pluto+ → host over GbE, method not yet known | ~12.5 (≈50 MB/s, 400 Mb/s) | Reported as the current practical ceiling; he attributes it to the board's network path. Confirm how it was measured (tool, buffer size, 1 or 2 RX) and re-measure from a lab host (see `docs/board.md`, remote access). |
| 2026-12-19 | Baseline, host loopback only (no NIC, no board): Python `pluto-recv`, 32 MB SO_RCVBUF, 4 streams × 256 ci16/pkt, `pluto-send --max-rate --pool 64` | ~25 (≈100k pkts/s received) | Intel Core Ultra 7 258V laptop. Sender hit 145k pkts/s; receiver lost 40,468 of 125,000, exactly equal to kernel RcvbufErrors. Real-time 2 RX × 2 ch (6.25k pkts/s): 0 loss, lag spread 13 ms (mostly the Python sender's pacing). Need for 8 ch × 2 RX: 25k pkts/s. |
