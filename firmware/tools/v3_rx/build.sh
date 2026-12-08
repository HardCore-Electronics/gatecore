#!/bin/bash
# Cross-compile v3_rx for the K230D image (run in WSL).
set -euo pipefail
cd "$(dirname "$0")"
CC=${CC:-$HOME/k230_linux_sdk/output/BPI-CanMV-K230D-Zero_defconfig/host/bin/riscv64-unknown-linux-gnu-gcc}
"$CC" -O2 -Wall -Wextra -o v3_rx v3_rx.c
"${CC%gcc}strip" v3_rx
file v3_rx
