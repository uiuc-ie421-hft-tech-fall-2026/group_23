#!/bin/sh
# Run on the Pluto+ via sh. Read selected attributes only, never invoke controls.
set -eu

date -u
uname -a
for path in /etc/os-release /etc/version /etc/firmware_version \
            /sys/firmware/devicetree/base/model /sys/firmware/devicetree/base/compatible \
            /sys/devices/soc0/soc_id /sys/devices/soc0/revision \
            /sys/class/fpga_manager/fpga0/state /proc/cpuinfo /proc/net/dev /proc/interrupts
do
    if [ -r "$path" ]; then
        printf '\n%s\n' "$path"
        tr '\000' '\n' < "$path"
    fi
done

for dev in /sys/bus/iio/devices/iio:device*; do
    [ -r "$dev/name" ] || continue
    printf '\n%s %s\n' "$dev" "$(cat "$dev/name")"
    for path in "$dev"/in_voltage*hardwaregain "$dev"/in_voltage*gain_control_mode \
                "$dev"/in_voltage*rf_port_select "$dev"/in_voltage*sampling_frequency* \
                "$dev"/in_voltage*rf_bandwidth* "$dev"/out_altvoltage0*frequency* \
                "$dev"/scan_elements/in_voltage*_type "$dev"/scan_elements/in_voltage*_index
    do
        [ -r "$path" ] || continue
        printf '%s ' "$path"
        cat "$path"
    done
done

if command -v ip >/dev/null; then ip -s link; fi
if command -v ethtool >/dev/null; then ethtool "${1:-eth0}" || true; fi
if command -v iperf3 >/dev/null; then iperf3 --version; fi
if command -v iio_info >/dev/null; then iio_info -V || true; fi
