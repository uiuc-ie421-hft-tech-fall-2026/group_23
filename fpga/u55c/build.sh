#!/usr/bin/env bash
# Use a separate output directory for each Vitis version, platform and target.
set -euo pipefail
src=$(dirname "$(realpath "$0")")

usage() {
    echo "Usage: bash build.sh host OUTPUT_DIR" >&2
    echo "       bash build.sh hw|hw_emu OUTPUT_DIR /path/to/u55c.xpfm" >&2
    exit 2
}
[[ $# -ge 2 ]] || usage
target=$1
out=$(realpath -m "$2")
case "$target" in
    host)
        [[ $# == 2 ]] || usage
        : "${XILINX_XRT:?Source the XRT setup script before compiling the host}"
        mkdir -p "$out"
        g++ -O2 -std=c++17 -Wall -Wextra -isystem "$XILINX_XRT/include" "$src/host.cpp" \
            -L"$XILINX_XRT/lib" -lxrt_coreutil -pthread -o "$out/pfb_xrt"
        exit 0
        ;;
    hw|hw_emu)
        [[ $# == 3 && -f "$3" && "$3" == *.xpfm ]] || usage
        platform=$(realpath "$3")
        ;;
    *) usage ;;
esac
for tool in vivado v++ platforminfo; do
    command -v "$tool" >/dev/null || { echo "Missing tool $tool" >&2; exit 1; }
done
if [[ -e "$out/pfb_ip" || -e "$out/pfb.xclbin" ]]; then
    echo "Use a fresh build directory to avoid reusing old RTL or a different shell." >&2
    exit 1
fi
mkdir -p "$out"
cd "$out"
platforminfo -p "$platform" > platform.txt
if ! grep -qi 'u55c' platform.txt; then
    echo "Expected a U55C platform. Inspect $out/platform.txt" >&2
    exit 1
fi
vivado -mode batch -source "$src/package.tcl"
for kernel in pfb_read pfb_write; do
    v++ -c -t "$target" --platform "$platform" --freqhz=125000000 \
        -k "$kernel" --temp_dir "tmp_$kernel" -o "$kernel.xo" "$src/movers.cpp"
done
# The Alveo shell routes ap_clk to scalable clock 0. The linker takes MHz here.
v++ -l -t "$target" --platform "$platform" --kernel_frequency 0:125 \
    --config "$src/link.cfg" --temp_dir tmp_link -o pfb.xclbin \
    pfb_read.xo pfb_stream.xo pfb_write.xo
if [[ "$target" == hw_emu ]]; then
    emconfigutil --platform "$platform" --od "$out"
fi
