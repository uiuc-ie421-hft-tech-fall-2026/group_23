"""Generate raw IQ or independent, already separated station fixtures."""

import argparse
import math
from pathlib import Path

import numpy as np

from .config import WIDTH, Run, raw_run, recording
from .sigmf_io import stem, to_iq, write_meta


def generate(root, run, *, samples, receivers=2, tones=(), fm=(), bits=12,
             noise=0.0, seed=421, delay=0, phase=0.0):
    if samples < 1 or receivers not in (1, 2) or not 0 <= delay < samples:
        raise ValueError("positive sample count and 0 <= delay < samples required")
    if bits not in (8, 12, 16) or seed < 0 or not math.isfinite(noise) or noise < 0:
        raise ValueError("invalid precision, noise or seed")
    if not tones and not fm:
        tones = [0]
    if any(abs(f) * 2 >= run.rate for f in tones) or any(
        2 * (abs(f) + 76_000) >= run.rate for f in fm
    ):
        raise ValueError("signal must fit within the stream's Nyquist band")
    amplitude = 0.8 * (2 ** (bits - 1) - 1) / (len(tones) + len(fm))
    settings = dict(tone_offsets_hz=tones, fm_offsets_hz=fm, noise_std_counts=noise,
                    seed=seed, rx1_delay_samples=delay, rx1_phase_deg=phase)
    with recording(root, run) as directory:
        for rx, k in run.streams(receivers):
            rng = np.random.default_rng([seed, rx, k])
            with stem(directory, rx, k).with_suffix(".sigmf-data").open("wb") as data:
                for start in range(0, samples, 65536):
                    n = np.arange(start, min(samples, start + 65536)) - rx * delay
                    angle = (2 * np.pi / run.rate) * n
                    wave = np.zeros(len(n), dtype=complex)
                    for offset in tones:
                        wave += np.exp(1j * offset * angle)
                    for offset in fm:
                        # 1 kHz message with 75 kHz peak deviation.
                        wave += np.exp(1j * (offset * angle + 75 * np.sin(1000 * angle)))
                    wave *= amplitude * np.exp(1j * np.deg2rad(rx * phase))
                    wave[n < 0] = 0
                    if noise:
                        wave += rng.normal(0, noise, len(n)) + 1j * rng.normal(0, noise, len(n))
                    data.write(to_iq(wave, bits).tobytes())
            write_meta(directory, run, rx, k, source="synthetic", adc_bits=bits,
                       generator=settings)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    p.add_argument("--config", type=Path, help="run.json, overrides raw run options")
    p.add_argument("--sample-rate", type=int, default=8_000_000)
    p.add_argument("--center-frequency", type=int, default=1_090_000_000)
    p.add_argument("--run-id", type=int, default=1)
    p.add_argument("--encoding", choices=WIDTH, default="ci16_le")
    p.add_argument("--samples", type=int, default=65536, help="per stream")
    p.add_argument("--receivers", type=int, choices=(1, 2), default=2)
    p.add_argument("--bits", type=int, choices=(8, 12, 16), default=12)
    p.add_argument("--tone", type=int, action="append", help="repeatable offset in Hz")
    p.add_argument("--fm", type=int, action="append", help="repeatable FM offset in Hz")
    p.add_argument("--noise", type=float, default=0, help="standard deviation in ADC counts")
    p.add_argument("--seed", type=int, default=421)
    p.add_argument("--delay", type=int, default=0, help="RX1 delay in samples")
    p.add_argument("--phase", type=float, default=0, help="RX1 phase rotation in degrees")
    a = p.parse_args()
    run = Run.load(a.config) if a.config else raw_run(
        a.run_id, a.center_frequency, a.sample_rate, a.encoding)
    generate(a.output, run, samples=a.samples, receivers=a.receivers, tones=a.tone or [],
             fm=a.fm or [], bits=a.bits, noise=a.noise, seed=a.seed, delay=a.delay, phase=a.phase)


if __name__ == "__main__":
    main()
