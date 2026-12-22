#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
mkdir -p build/pack
docker run --rm -i --platform linux/arm/v7 -v "$PWD/board:/src:ro" \
    -v "$PWD/build/pack:/out" alpine:3.23 sh -eu <<'ARM'
apk add --no-cache -q gcc musl-dev binutils
gcc -std=c11 -O3 -Wall -Wextra -Werror -static -mcpu=cortex-a9 -mfpu=neon \
    -mfloat-abi=hard -fno-tree-vectorize -o /out/pack-armv7 /src/pack_bench.c
strip /out/pack-armv7
sha256sum /out/pack-armv7
ARM
python3 scripts/package_pack.py
