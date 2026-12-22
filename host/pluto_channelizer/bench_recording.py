"""Check the synthetic sender's repeating packet pattern against saved SigMF streams."""

import numpy as np

from .sigmf_io import read_iq, stem

STARTUP_MS = 20


def verify_recording(directory, run, receivers, samples, block, stats):
    """Count gaps in sample time, including initial loss and a missing short tail."""
    # Independent reference for send_streams() in host/cpp/stream.cpp.
    values = (np.arange(2 * block) * 73) % 4096 - 2048
    if run.encoding == "ci8":
        values = np.clip((values + 8) // 16, -128, 127) * 16
    pattern = values.astype("<i2").reshape(block, 2)
    boundary = min(samples, round(run.rate * STARTUP_MS / 1000))
    verified = early = 0
    for rx, channel in run.streams(receivers):
        name = f"rx{rx}_ch{channel:03d}"
        iq, meta = read_iq(stem(directory, rx, channel))
        fields = meta["global"]
        expected = {"core:sample_rate": run.rate, "pluto:run_id": run.id, "pluto:rx_id": rx,
                    "pluto:channel_id": channel, "pluto:wire_encoding": run.encoding,
                    "pluto:expected_samples": samples, "pluto:missing_samples": samples - len(iq)}
        if (any(fields.get(k) != v for k, v in expected.items())
                or len(iq) != stats[name]["samples"] or len(iq) > samples):
            raise ValueError(f"{name}: inconsistent sample counts or SigMF metadata")

        spans = [(c["core:sample_start"], c["core:global_index"]) for c in meta["captures"]]
        spans.append((len(iq), samples))
        if spans[0][0] != 0:
            raise ValueError(f"{name}: missing initial segment")
        for (pos, start), (stop, next_start) in zip(spans, spans[1:]):
            size = stop - pos
            full, tail = divmod(size, block)
            if (start < 0 or start % block or not 0 < size <= next_start - start
                    or (tail and start + size != samples)):
                raise ValueError(f"{name}: invalid sample segment at {pos}")
            early += min(size, max(0, boundary - start))
            # Bound temporary allocations even for long, gap-free recordings.
            chunk = max(1, 1_000_000 // block)
            packets = iq[pos:stop-tail].reshape(full, block, 2)
            for i in range(0, full, chunk):
                if not np.all(packets[i:i+chunk] == pattern):
                    raise ValueError(f"{name}: IQ mismatch in chunk starting at {pos + i*block}")
            if tail and not np.array_equal(iq[stop-tail:stop], pattern[:tail]):
                raise ValueError(f"{name}: IQ mismatch in final packet")
        verified += len(iq)

    streams = len(stats)
    missing = streams * boundary - early
    return dict(verified_iq=verified, recorded_bytes=verified * 4,
                startup_lost_samples=missing,
                later_lost_samples=streams * samples - verified - missing)
