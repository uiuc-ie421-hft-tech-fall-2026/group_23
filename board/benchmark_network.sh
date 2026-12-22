#!/bin/sh
# Host side. Start iperf3 -s on the board first.
set -eu
if [ "$#" -ne 2 ]; then
    echo "usage: sh board/benchmark_network.sh BOARD_HOST NEW_RESULT_DIR" >&2
    exit 2
fi
command -v iperf3 >/dev/null
mkdir "$2"
iperf3 -c "$1" -R -t 15 -J > "$2/board-to-host.json"
iperf3 -c "$1" -t 15 -J > "$2/host-to-board.json"
