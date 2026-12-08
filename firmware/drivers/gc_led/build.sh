#!/bin/bash
# Build gc_led.ko against the SDK kernel that the devkit and board images run (Linux or WSL, SDK in ~/k230_linux_sdk).
#   firmware/drivers/gc_led/build.sh        -> firmware/drivers/gc_led/gc_led.ko
set -e
SDK=${K230_SDK:-~/k230_linux_sdk}
OUT=$SDK/output/${SDK_CONF:-BPI-CanMV-K230D-Zero_defconfig}
KDIR=$(ls -d "$OUT"/build/linux-[0-9a-f]* | head -1)
export PATH=/opt/toolchain/Xuantie-900-gcc-linux-6.6.0-glibc-x86_64-V3.0.2/bin:$PATH
SRC=$(cd "$(dirname "$0")" && pwd)
B=$(mktemp -d)                       # build outside /mnt/d (kbuild on drvfs is slow and picky)
cp "$SRC"/gc_led.c "$SRC"/Makefile "$B"/
make -C "$KDIR" M="$B" ARCH=riscv CROSS_COMPILE=riscv64-unknown-linux-gnu- modules
cp "$B"/gc_led.ko "$SRC"/
modinfo "$SRC"/gc_led.ko | grep -E "vermagic|parm" || true
rm -rf "$B"
