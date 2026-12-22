#!/bin/sh
# Build for the lab board without needing a toolchain on the host or SDR.
set -eu
cd "$(dirname "$0")/.."
mkdir -p build/affinity
docker run --rm -i --platform linux/arm/v7 -v "$PWD/board:/src:ro" \
    -v "$PWD/build/affinity:/out" alpine:3.23 sh -eu <<'ARM'
apk add --no-cache -q gcc musl-dev binutils
gcc -std=c11 -Wall -Wextra -Werror -Os -static -s \
    -march=armv7-a -mfpu=vfpv3-d16 -mfloat-abi=hard \
    -o /out/iio-affinity-armv7 /src/iio_affinity.c
readelf -h /out/iio-affinity-armv7 | grep Machine
sha256sum /out/iio-affinity-armv7
ARM
python3 scripts/package_affinity.py
