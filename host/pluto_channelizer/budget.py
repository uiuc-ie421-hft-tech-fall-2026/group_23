"""Link-budget arithmetic: will a given stream fit on gigabit Ethernet?"""

GBE_USABLE_BPS = 940e6  # realistic TCP/UDP goodput on 1 GbE
BYTES_PER_IQ = 4        # 16-bit I + 16-bit Q (AD9361 is 12-bit, sign-extended)


def stream_bps(sample_rate: float, n_rx: int = 1, n_channels: int = 1) -> float:
    """Bits per second for n_channels x n_rx complex streams at sample_rate."""
    return sample_rate * BYTES_PER_IQ * 8 * n_rx * n_channels


def main() -> None:
    cases = [
        ("Stock ~10 MSPS, 1 RX", 10e6, 1, 1),
        ("FM band 25 MSPS, 1 RX", 25e6, 1, 1),
        ("FM band 25 MSPS, 2 RX", 25e6, 2, 1),
        ("AD9361 max 61.44 MSPS, 1 RX", 61.44e6, 1, 1),
        ("8 FM channels @ 250 kSPS, 2 RX", 250e3, 2, 8),
        ("100 FM channels @ 250 kSPS, 2 RX", 250e3, 2, 100),
    ]
    print(f"{'stream':38} {'Mb/s':>9} {'% of GbE':>9}")
    for name, fs, rx, ch in cases:
        bps = stream_bps(fs, rx, ch)
        flag = "" if bps <= GBE_USABLE_BPS else "  <- too much"
        print(f"{name:38} {bps / 1e6:9.1f} {100 * bps / GBE_USABLE_BPS:8.1f}%{flag}")


if __name__ == "__main__":
    main()
