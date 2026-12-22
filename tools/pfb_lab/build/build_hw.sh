#!/usr/bin/env bash
# The launcher runs this script inside a new, private directory.
set -e
umask 077
work=$PWD
vivado_settings=$1
vitis_settings=$2
pfb_platform=$3
pfb_action=${4:-build}
finish_build() {
    rc=$?
    if [[ $rc -eq 0 && -s "$work/PFB_Card.zip" ]]; then
        echo SUCCESS > "$work/result.tmp"
        echo "SUCCESS   $work/pfb.xclbin"
    else
        if [[ $rc -eq 0 ]]; then rc=1; fi
        echo "FAILED (exit $rc)" > "$work/result.tmp"
        echo "FAILED    See $work/build.log"
    fi
    mv "$work/result.tmp" "$work/result"
    trap - EXIT
    exit "$rc"
}
trap finish_build EXIT
echo "Loading the 2024.2 tools"
date -u
df -h .
set +e
source "$vivado_settings"
source "$vitis_settings"
if [[ -r /opt/xilinx/xrt/setup.sh ]]; then
    source /opt/xilinx/xrt/setup.sh
fi
set -eo pipefail
cd "$work"
command -v vivado v++ platforminfo
vivado -version
v++ --version
platforminfo -p "$pfb_platform" > platform.txt
echo "Target  $pfb_platform"
if [[ "$pfb_action" == relink ]]; then
    echo "Reusing pfb_stream.xo, pfb_read.xo and pfb_write.xo from $(cat reused-from.txt)"
else
    echo "1/4   Packaging the free-running PFB"
    vivado -mode batch -source package.tcl
    test -s pfb_stream.xo
    echo "2/4   Compiling the memory-to-stream reader"
    v++ -c -t hw --platform "$pfb_platform" --freqhz=125000000 --temp_dir tmp_read \
        -k pfb_read -o pfb_read.xo movers.cpp
    test -s pfb_read.xo
    echo "3/4   Compiling the stream-to-memory writer"
    v++ -c -t hw --platform "$pfb_platform" --freqhz=125000000 --temp_dir tmp_write \
        -k pfb_write -o pfb_write.xo movers.cpp
    test -s pfb_write.xo
fi
echo "4/4   Linking and implementing the design for U55C"
# On this Alveo platform the shared ap_clk uses scalable clock 0, in MHz.
v++ -l -t hw --platform "$pfb_platform" --kernel_frequency 0:125 --config link.cfg \
    --temp_dir tmp_link -o pfb.xclbin pfb_read.xo pfb_stream.xo pfb_write.xo
test -s pfb.xclbin
if command -v xclbinutil >/dev/null; then
    if ! xclbinutil --info --input pfb.xclbin > xclbin-info.txt; then
        echo "The optional xclbinutil report was unavailable. Check compatibility before running."
    fi
fi
/usr/bin/python3 -I make_card.py
date -u
