#!/bin/sh
# Host side. Each invocation uses one fixed sample rate and both RX counts.
set -eu
if [ "$#" -ne 6 ]; then
    echo "usage: sh board/benchmark_capture.sh URI CENTER_HZ RATE_HZ FIRST_RUN_ID NEW_RESULT_DIR discard|record" >&2
    exit 2
fi
case "$6" in
    discard|record) ;;
    *) echo "choose discard or record" >&2; exit 2 ;;
esac
uri=$1
center=$2
rate=$3
run=$4
root=$5
mode=$6
for value in "$center" "$rate" "$run"; do
    case "$value" in ''|*[!0-9]*) echo "expected numeric rate, center, run ID" >&2; exit 2 ;; esac
done
command -v pluto-capture >/dev/null
mkdir "$root"
for receivers in 1 2; do
    for size in 4096 16384 65536; do
        name="$root/run-$run-rx$receivers-b$size"
        # Work in whole buffers for comparable throughput measurements.
        samples=$(( (5 * rate / size + 1) * size ))
        if [ "$mode" = record ]; then
            set -- --output "$name"
        else
            set -- --discard
        fi
        if [ "${CHECK_OVERFLOW:-0}" = 1 ]; then
            set -- "$@" --check-overflow
        fi
        pluto-capture --uri "$uri" --center-frequency "$center" --sample-rate "$rate" \
            --receivers "$receivers" --samples "$samples" --buffer-size "$size" \
            --run-id "$run" "$@" > "$name.json"
        run=$((run + 1))
    done
done
