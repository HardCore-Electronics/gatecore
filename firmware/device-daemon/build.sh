#!/bin/bash
# Cross-compile gatecore-daemon (run in WSL). Static nncase 2.11.0 runtime, as firmware/tools/v1_kpu.
set -euo pipefail
cd "$(dirname "$0")"
O=$HOME/k230_linux_sdk/output/BPI-CanMV-K230D-Zero_defconfig
CXX=${CXX:-$O/host/bin/riscv64-unknown-linux-gnu-g++}
SYSROOT=$O/host/riscv64-buildroot-linux-gnu/sysroot
VER=${GATECORE_VERSION:-0.2.3-v1}
mkdir -p build
"$CXX" -O2 -std=c++17 -DLINUX_RUNTIME -DGATECORE_VERSION="\"$VER\"" -Wall -Wextra -Wno-multichar -Wno-unused-result \
    -Wno-unused-parameter -march=rv64imafdcv -mabi=lp64d -mcmodel=medany -mcpu=c908v -mtune=c908 -mrvv-v0p10-compatible \
    --sysroot="$SYSROOT" -I"$SYSROOT/usr/include" -I"$SYSROOT/usr/include/nncase" \
    src/main.cpp src/gc01.cpp src/infer.cpp -o build/gatecore-daemon \
    -L"$SYSROOT/usr/lib" -lnncase.rt_modules.k230 -lNncase.Runtime.Native -lfunctional_k230 -lmmz -lz -lpthread
"${CXX%g++}strip" build/gatecore-daemon
file build/gatecore-daemon
