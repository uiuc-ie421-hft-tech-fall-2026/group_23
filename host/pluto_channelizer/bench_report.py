"""Summaries and optional graphs for one pluto-bench sweep."""

import csv
import shlex
from collections import defaultdict
from statistics import median

from .bench_recording import STARTUP_MS

SETTINGS = ("mode", "encoding", "receivers", "packet_samples", "strategy",
            "warmup_ms", "tx_cpu", "rx_cpu", "buffer_bytes", "writer", "writer_cpu",
            "ring_bytes_per_stream", "trace_stride")


def summarize(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(row[k] for k in (*SETTINGS, "target_mbps"))].append(row)

    for group in groups.values():
        first = group[0]
        summary = {k: first[k] for k in (*SETTINGS, "target_mbps", "target_msps_per_rx")}
        summary["trials"] = len(group)
        summary["complete"] = sum(r["lost_samples"] == r["invalid"] == 0 for r in group)
        for key in ("received_mbps", "min_rx_msps", "p50_us", "p99_us", "rx_cpu_pct", "writer_cpu_pct"):
            values = [r[key] for r in group if r[key] is not None]
            summary[key] = median(values) if values else None
        for key in ("ring_peak_bytes", "max_write_ms", "max_rx_pause_ms"):
            summary[key] = max(r[key] for r in group)
        for key in ("write_calls", "write_stalls", "lost_samples", "lost_packets", "invalid", "startup_lost_samples",
                    "later_lost_samples", "verified_iq", "recorded_bytes"):
            summary[key] = sum(r[key] for r in group) if first[key] is not None else None
        drops = [r["socket_drops"] for r in group]
        summary["socket_drops"] = sum(drops) if None not in drops else None
        yield summary


def _label(row):
    tx, rx = (row[k] if row[k] is not None else "auto" for k in ("tx_cpu", "rx_cpu"))
    lead = "no probe" if row["warmup_ms"] is None else f"{row['warmup_ms']} ms"
    writer = row["writer"]
    if writer == "async":
        cpu = row["writer_cpu"] if row["writer_cpu"] is not None else "auto"
        writer += f" (CPU {cpu})"
    return (f"{writer} · {row['encoding']} · {row['receivers']} RX · {row['packet_samples']} pairs · "
            f"{row['strategy']} · {lead} · CPU {tx}/{rx}")


def plot(summary, path, fixed_samples):
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt

    record = summary[0]["mode"] == "record"
    target, xlabel = "target_mbps", "Target payload (Mb/s)"
    rate = ("received_mbps", "Received payload (Mb/s)")
    if fixed_samples:
        target, xlabel = "target_msps_per_rx", "Target per receiver (MSPS)"
        rate = ("min_rx_msps", "Slowest receiver (MSPS)")
    metrics = [rate, ("rx_cpu_pct", "Receiver CPU (% of one core)"),
               ("p99_us", "99th percentile latency (µs)"), ("lost_samples", "Missing IQ pairs")]
    if record:
        metrics.extend([("startup_lost_samples", f"Missing in first {STARTUP_MS} ms"),
                        ("later_lost_samples", f"Missing after {STARTUP_MS} ms")])
    groups = defaultdict(list)
    for row in summary:
        groups[_label(row)].append(row)
    single = len({r[target] for r in summary}) == 1
    height = len(metrics) / 2 * (max(2.4, .34 * len(groups) + 1) if single else 3.5)
    fig, axes = plt.subplots(len(metrics)//2, 2, figsize=(12, height + 1 + .24*len(groups)),
                             layout="constrained")
    for ax, (key, label) in zip(axes.flat, metrics):
        for i, (name, group) in enumerate(groups.items()):
            series = sorted(group, key=lambda r: r[target])
            color = f"C{i%10}"
            if single:
                value = series[0][key]
                if value is not None:
                    ax.barh(i, value, color=color, height=.62)
                    text = f"{value:,}" if key.endswith("samples") else f"{value:,.2f}"
                    ax.annotate(text, (value, i), xytext=(4, 0), textcoords="offset points",
                                va="center", fontsize=9)
            else:
                ax.plot([r[target] for r in series], [r[key] for r in series],
                        label=f"{i+1}. {name}", color=color, marker="o")
        ax.set_title(label, loc="left", fontsize=11)
        ax.grid(alpha=.18, axis="x" if single else "both")
        if single:
            ax.set_yticks(range(len(groups)), [str(j+1) for j in range(len(groups))])
            ax.set_ylim(len(groups)-.5, -.5)
            ax.set_xlim(0, max(1, ax.get_xlim()[1]*1.25))
        else:
            ax.set(xlabel=xlabel, ylim=(0, None))
    mode = "SigMF recording" if record else "discard"
    target_label = f" · {xlabel} {summary[0][target]:g}" if single else ""
    fig.suptitle(f"UDP loopback · {mode}{target_label}\nMedian rates, CPU and latency · total missing pairs")
    if single:
        handles = [plt.Rectangle((0, 0), 1, 1, color=f"C{i%10}") for i in range(len(groups))]
        labels = [f"{i+1}. {name}" for i, name in enumerate(groups)]
    else:
        handles, labels = axes[0, 0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="outside lower center", ncols=min(2, len(groups)), fontsize=8)
    fig.savefig(path, dpi=150)
    plt.close(fig)


def write_report(rows, output, environment, fixed_samples):
    summary = list(summarize(rows))
    with (output / "summary.csv").open("w", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=summary[0].keys())
        writer.writeheader()
        writer.writerows(summary)

    options = environment["options"]
    record = options["record"]
    lines = [
        "# Synthetic UDP loopback",
        "",
        f"{len(rows)} trials · {options['seconds']:g} s target per trial · "
        f"{'SigMF recording' if record else 'discard'} · trace stride {environment['trace_stride']} "
        f"· Python {environment['python']}",
        "",
        "Rates count IQ payload only. Rates, receiver CPU and per-trial p99 are medians. "
        "Loss and verification counts are totals. A complete trial has no missing pairs "
        "or invalid packets. Warm-up and verification are outside the timed interval.",
        "",
        "Configuration (TX/RX CPUs) | Target Mb/s | Received Mb/s | Complete | RX CPU % | p99 µs | Missing"
        + (f" | First {STARTUP_MS} ms | Later | Verified" if record else ""),
        "---|---:|---:|---:|---:|---:|---:" + ("|---:|---:|---:" if record else ""),
    ]
    for r in summary:
        p99 = "—" if r["p99_us"] is None else f"{r['p99_us']:.2f}"
        line = (f"{_label(r)} | {r['target_mbps']:g} | {r['received_mbps']:.2f} | "
                f"{r['complete']}/{r['trials']} | {r['rx_cpu_pct']:.1f} | {p99} | {r['lost_samples']:,}")
        if record:
            line += f" | {r['startup_lost_samples']:,} | {r['later_lost_samples']:,} | {r['verified_iq']:,}"
        lines.append(line)
    if record:
        lines.extend(["", "## Recording performance", "",
                      "Configuration | Writer CPU % | Write calls | Writes ≥1 ms | Max write ms | Max RX interval ms | Peak bytes / ring capacity",
                      "---|---:|---:|---:|---:|---:|---:"])
        for r in summary:
            cpu = f"{r['writer_cpu_pct']:.1f}" if r["writer"] == "async" else "included in RX"
            peak = f"{r['ring_peak_bytes']:,} / {r['ring_bytes_per_stream']:,}" if r["ring_bytes_per_stream"] else "—"
            lines.append(f"{_label(r)} | {cpu} | {r['write_calls']:,} | {r['write_stalls']:,} | "
                         f"{r['max_write_ms']:.3f} | {r['max_rx_pause_ms']:.3f} | {peak}")
        lines.extend(["", "All retained pairs were checked against the synthetic pattern. "
                      "Writes may be cached. This measures neither durable disk throughput nor the radio link."])
    if options["plot"]:
        plot(summary, output / "loopback.png", fixed_samples)
        lines.extend(["", "![Loopback comparison](loopback.png)"])
    lines.extend(["", "## Reproduce", "", "Choose a fresh output directory when repeating this command.",
                  "", "```sh", shlex.join(["pluto-bench", *environment["argv"]]), "```", "",
                  "[Trials](results.csv) · [Summary](summary.csv) · [Environment](environment.json) "
                  "· [Codec measurements](codecs.json)", ""])
    (output / "report.md").write_text("\n".join(lines))
