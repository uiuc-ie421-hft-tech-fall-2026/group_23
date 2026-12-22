"""Finite AD9361 capture through pyadi-iio. Hardware imports are lazy."""

import argparse
from contextlib import ExitStack, nullcontext
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import time

import numpy as np

from .config import raw_run, recording
from .sigmf_io import stem, to_iq, write_meta


def attribute(device, channel, name, output=False):
    try:
        return device.find_channel(channel, output).attrs[name].value
    except (AttributeError, KeyError, OSError):
        return None


def check_frequency(available, frequency):
    if not available:
        return
    # IIO reports [min step max] for a continuous tuning range.
    match = re.fullmatch(r"\[\s*(\d+)\s+(\d+)\s+(\d+)\s*\]", available.strip())
    if match:
        low, step, high = map(int, match.groups())
        if frequency < low or frequency > high or (step and (frequency - low) % step):
            raise ValueError(f"RX LO {frequency} Hz outside available settings {available}")


class OverflowMonitor:
    """Count observed sticky overflow intervals on a confirmed ADI AXI ADC register map."""
    status = 0x80000088
    overflow = 1 << 2

    def __init__(self, device):
        self.device = device
        self.count = 0
        self.error = None
        if device is not None:
            self.poll()  # Acknowledge any stale indication before the first buffer.
            self.count = 0

    def poll(self):
        if self.device is None:
            return
        try:
            if self.device.reg_read(self.status) & self.overflow:
                self.count += 1
                self.device.reg_write(self.status, self.overflow)
        except (AttributeError, OSError, RuntimeError) as exc:
            self.error = str(exc)
            self.device = None


def capture(radio, output, *, run_id, frequency, rate, samples, receivers=2,
            buffer_size=65536, bandwidth=None, gain=None, gain_mode=None,
            check_overflow=False, extra=None):
    if samples < 1 or buffer_size < 1 or receivers not in (1, 2):
        raise ValueError("invalid sample count, buffer size or receiver count")
    if gain is not None and gain_mode not in (None, "manual"):
        raise ValueError("manual gain conflicts with automatic gain control")
    if output is not None and Path(output).exists():
        raise FileExistsError(output)
    raw_run(run_id, frequency, rate)  # Validate requested values before configuring the radio.
    phy = radio.ctx.find_device("ad9361-phy")
    adc = radio.ctx.find_device("cf-ad9361-lpc")
    available = attribute(phy, "altvoltage0", "frequency_available", True)
    check_frequency(available, frequency)
    radio.rx_enabled_channels = list(range(receivers))
    radio.rx_buffer_size = min(buffer_size, samples)
    radio.sample_rate = rate
    radio.rx_lo = frequency
    if bandwidth is not None:
        radio.rx_rf_bandwidth = bandwidth
    if gain is not None:
        gain_mode = "manual"
    for rx in range(receivers):
        if gain_mode is not None:
            setattr(radio, f"gain_control_mode_chan{rx}", gain_mode)
        if gain is not None:
            setattr(radio, f"rx_hardwaregain_chan{rx}", gain)

    # Save readback values, including any rounding done by the device.
    run = raw_run(run_id, int(radio.rx_lo), int(radio.sample_rate))
    attrs = {k: str(getattr(v, "value", v)) for k, v in radio.ctx.attrs.items()}
    hardware = {
        "model": attrs.get("hw_model") or radio.ctx.description,
        "serial_number": attrs.get("hw_serial", attrs.get("serial")),
        "firmware_version": attrs.get("fw_version"),
        "context": attrs, "available_lo_hz": available,
        "rf_bandwidth_hz": int(radio.rx_rf_bandwidth),
        "extra_settings": extra or {},
    }
    settings = []
    for rx in range(receivers):
        channel = f"voltage{rx}"
        settings.append(dict(
            gain_mode=getattr(radio, f"gain_control_mode_chan{rx}"),
            gain_db=float(getattr(radio, f"rx_hardwaregain_chan{rx}")),
            rf_port=attribute(phy, channel, "rf_port_select"),
            bias_tee=attribute(phy, channel, "bias_tee_en"),
        ))
    with recording(output, run) if output is not None else nullcontext() as directory:
        with ExitStack() as stack:
            files = []
            if directory:
                for rx in range(receivers):
                    path = stem(directory, rx, 0).with_suffix(".sigmf-data")
                    files.append(stack.enter_context(path.open("wb")))
            monitor = OverflowMonitor(adc if check_overflow else None)
            if check_overflow and adc is None:
                monitor.error = "cf-ad9361-lpc unavailable"
            stack.callback(radio.rx_destroy_buffer)
            start_time = datetime.now(timezone.utc).isoformat()
            start = time.perf_counter()
            done = 0
            while done < samples:
                data = radio.rx()
                arrays = [data] if receivers == 1 else data
                if len(arrays) != receivers or any(
                    np.ndim(a) != 1 or not np.iscomplexobj(a) or len(a) != radio.rx_buffer_size
                    for a in arrays
                ):
                    raise ValueError("unexpected receiver count, type or buffer length")
                monitor.poll()
                count = min(len(arrays[0]), samples - done)
                for writer, values in zip(files, arrays):
                    writer.write(to_iq(values[:count]).tobytes())
                done += count
        elapsed = time.perf_counter() - start
        stats = dict(run_id=run_id, receivers=receivers, samples_per_rx=done,
                     requested_rate_hz=rate, requested_center_frequency_hz=frequency,
                     configured_rate_hz=run.rate, center_frequency_hz=run.channels[0],
                     seconds=elapsed, payload_MB_s=done * 4 * receivers / elapsed / 1e6,
                     delivered_msps_per_rx=done / elapsed / 1e6,
                     buffer_samples=radio.rx_buffer_size, host_start_utc=start_time,
                     # Preserve known overflows even if a later status read failed.
                     overflow_intervals=monitor.count if monitor.device is not None or monitor.count else None,
                     overflow_error=monitor.error, overflow_requested=check_overflow,
                     recording=bool(directory))
        if directory:
            for rx in range(receivers):
                write_meta(directory, run, rx, 0, source="pyadi-iio", hardware=hardware,
                           receiver=settings[rx], capture=stats)
        stats.update(hardware=hardware, receiver_settings=settings)
        if directory:
            (directory / "stats.json").write_text(json.dumps(stats, indent=2, allow_nan=False) + "\n")
        return stats


def main():
    p = argparse.ArgumentParser(description=__doc__)
    dest = p.add_mutually_exclusive_group(required=True)
    dest.add_argument("--output", type=Path)
    dest.add_argument("--discard", action="store_true", help="measure without recording to disk")
    p.add_argument("--uri", required=True)
    p.add_argument("--run-id", required=True, type=int)
    p.add_argument("--center-frequency", type=int, required=True)
    p.add_argument("--sample-rate", type=int, required=True)
    p.add_argument("--samples", type=int, required=True)
    p.add_argument("--buffer-size", type=int, default=65536)
    p.add_argument("--receivers", type=int, choices=(1, 2), default=2)
    p.add_argument("--bandwidth", type=int)
    p.add_argument("--gain", type=float, help="manual dB, applies to each input")
    p.add_argument("--gain-mode", choices=("manual", "fast_attack", "slow_attack", "hybrid"))
    p.add_argument("--check-overflow", action="store_true",
                   help="poll and acknowledge ADI AXI ADC UI_OVF after each read")
    p.add_argument("--extra", type=Path, help="JSON object with additional hardware settings")
    a = p.parse_args()
    extra = json.loads(a.extra.read_text()) if a.extra else {}
    if not isinstance(extra, dict):
        p.error("--extra requires a JSON object")
    try:
        import adi
    except (ImportError, OSError) as exc:
        p.error(f"install native libiio and the sdr extra: {exc}")
    with adi.ad9361(uri=a.uri) as radio:
        result = capture(radio, a.output, run_id=a.run_id, frequency=a.center_frequency,
                         rate=a.sample_rate, samples=a.samples, receivers=a.receivers,
                         buffer_size=a.buffer_size, bandwidth=a.bandwidth, gain=a.gain,
                         gain_mode=a.gain_mode, check_overflow=a.check_overflow, extra=extra)
    print(json.dumps(result, indent=2))
