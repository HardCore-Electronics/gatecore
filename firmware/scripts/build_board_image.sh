#!/bin/bash
# Build a GateCore_V1.0 rev A SD image from the devkit gcusb image (run in WSL; needs sudo for losetup/mount).
#
#   firmware/scripts/build_board_image.sh [--no-uboot] [--dtb-only] IN_gcusb.img.gz [OUT.img.gz]
#
#   --dtb-only   only compile the board DTB (and the U-Boot DT unless --no-uboot) and stop; no image, no sudo
#   --no-uboot   keep the devkit SPL/U-Boot (banks 4/5 IO voltage then stays at the devkit's 3.3 V setting)
#   --no-app     don't install gatecore-daemon, its boot services, usb.conf and the v1.0 kmodel into the rootfs
#
# What it does (details and rationale: firmware/board/gatecore_v1/README.md):
#   1. Kernel DTB: cpp + dtc of firmware/board/gatecore_v1/k230d-gatecore-v1.dts against the SDK kernel tree
#      (same include paths and dtc as the kernel's own dtbs build; reproduces the SDK devkit DTB bit-for-bit
#      when pointed at bananapi-canmv-k230d-zero.dts).
#   2. U-Boot/SPL (default on): the IO mux and bank voltages are set by SPL/U-Boot from an EMBEDDED DT
#      (CONFIG_OF_EMBED), so a new DT means rebuilding u-boot.bin + u-boot-spl.bin. This is done in a COPY of
#      the SDK's built U-Boot tree ($GC_BUILD/uboot-2022.10, incremental, ~1 min); the SDK is never modified.
#      Then the SDK's post-image packaging is replicated (firmware header, k230 gzip, mkimage).
#   3. Image: in a copy of IN,
#        boot partition (p1, ext4): adds k230d-gatecore-v1.dtb and points force_dtb at it (U-Boot's
#          k230_set_dtb reads force_dtb, then "ext4load mmc 1:1 ... /${dtb}"); the devkit DTB stays as a
#          fallback (write its name back into force_dtb to boot a devkit with this card)
#        raw area: SPL at 1 MiB and 1.5 MiB, U-Boot at 2 MiB (same offsets as genimage.cfg)
#        rootfs (p2): installs the inference app (unless --no-app): /usr/bin/gatecore-daemon,
#          /etc/init.d/S39gatecore_led + S41gatecore_usb + S90gatecore_test + S95gatecore_daemon, /etc/gatecore/usb.conf,
#          the status-LED module /lib/modules/<kver>/extra/gc_led.ko (D4)
#          (GC_DAEMON=yes), /usr/share/gatecore/<v1.0 kmodel>; then appends a line to /etc/gatecore/IMAGE_INFO
#   The input image is not modified. OUT defaults to IN with _gcv1 before .img.gz.
#
# Env: K230_SDK (default ~/k230_linux_sdk), SDK_CONF (default BPI-CanMV-K230D-Zero_defconfig),
#      GC_BUILD (default ~/gatecore_build; U-Boot copy + build outputs).
set -euo pipefail

DO_UBOOT=1
DO_APP=1
DTB_ONLY=0
while [ $# -gt 0 ]; do
    case "$1" in
        --no-uboot) DO_UBOOT=0; shift ;;
        --dtb-only) DTB_ONLY=1; shift ;;
        --no-app) DO_APP=0; shift ;;
        -h|--help) sed -n '2,30p' "$0"; exit 0 ;;
        --) shift; break ;;
        -*) echo "unknown option $1" >&2; exit 2 ;;
        *) break ;;
    esac
done
if [ "$DTB_ONLY" = 0 ]; then
    [ $# -ge 1 ] || { echo "usage: $0 [--no-uboot] [--dtb-only] IN_gcusb.img.gz [OUT.img.gz]" >&2; exit 2; }
    IN=$(realpath "$1")
    OUT=${2:-${IN%.img.gz}_gcv1.img.gz}
fi

HERE=$(cd "$(dirname "$0")" && pwd)
BOARD=$(realpath "$HERE/../board/gatecore_v1")
DTS="$BOARD/k230d-gatecore-v1.dts"
UDTS="$BOARD/uboot/k230d_gatecore_v1.dts"
DTB_NAME=k230d-gatecore-v1.dtb
UDT_NAME=k230d_gatecore_v1

SDK=${K230_SDK:-$HOME/k230_linux_sdk}
CONF=${SDK_CONF:-BPI-CanMV-K230D-Zero_defconfig}
O="$SDK/output/$CONF"
GCB=${GC_BUILD:-$HOME/gatecore_build}
OUTDIR="$GCB/out"
mkdir -p "$OUTDIR"

KSRC=""
for d in "$O"/build/linux-*/; do
    [ -f "$d/arch/riscv/boot/dts/canaan/k230.dtsi" ] && { KSRC=${d%/}; break; }
done
[ -n "$KSRC" ] || { echo "kernel tree with canaan/k230.dtsi not found under $O/build" >&2; exit 1; }
USRC="$O/build/uboot-2022.10"
XC="$O/host/bin/riscv64-unknown-linux-gnu-"

for f in "$DTS" "$UDTS"; do
    [ -f "$f" ] || { echo "missing $f" >&2; exit 1; }
    if grep -q $'\r' "$f"; then echo "$f has CRLF line endings; fix before building" >&2; exit 1; fi
done

# ---------------------------------------------------------------- 1. kernel DTB
build_kernel_dtb() {
    local pre="$OUTDIR/k230d-gatecore-v1.pre.dts" log="$OUTDIR/k230d-gatecore-v1.dtc.log"
    echo "== kernel DTB ($(basename "$KSRC"))"
    cpp -nostdinc -undef -D__DTS__ -x assembler-with-cpp \
        -I "$KSRC/arch/riscv/boot/dts/canaan" -I "$KSRC/include" -I "$KSRC/scripts/dtc/include-prefixes" \
        "$DTS" -o "$pre"
    if ! "$KSRC/scripts/dtc/dtc" -I dts -O dtb -W no-unit_address_vs_reg -o "$OUTDIR/$DTB_NAME" "$pre" 2> "$log"; then
        cat "$log" >&2; echo "dtc FAILED" >&2; exit 1
    fi
    echo "   $OUTDIR/$DTB_NAME ($(stat -c %s "$OUTDIR/$DTB_NAME") B), dtc warnings: $(grep -c 'Warning' "$log" || true) (log: $log)"
    grep -o 'Warning ([a-z_]*)' "$log" | sort | uniq -c | sed 's/^/     /' || true
    # sanity: the properties this board depends on
    local d; d=$("$KSRC/scripts/dtc/dtc" -I dtb -O dts "$OUTDIR/$DTB_NAME" 2>/dev/null)
    echo "$d" | grep -q 'dr_mode = "peripheral"' || { echo "DTB check: usb0 dr_mode missing" >&2; exit 1; }
    echo "$d" | awk '/usb@91540000 \{/{f=1} f&&/status/{print; exit}' | grep -q disabled \
        || { echo "DTB check: usb@91540000 not disabled" >&2; exit 1; }
}

# ---------------------------------------------------------------- 2. U-Boot / SPL with the GateCore DT
build_uboot() {
    local ub="$GCB/uboot-2022.10"
    echo "== U-Boot/SPL with DT $UDT_NAME (copy of SDK tree: $ub)"
    [ -f "$USRC/.config" ] || { echo "SDK U-Boot tree not built: $USRC" >&2; exit 1; }
    mkdir -p "$GCB"
    # Refresh the copy from the SDK (incremental; never writes into the SDK).
    rsync -a --exclude '.git' "$USRC/" "$ub/"
    install -m 644 "$UDTS" "$ub/arch/riscv/dts/$UDT_NAME.dts"
    # dtb-y must be set before the "dtbs:" rule is parsed, so insert it ahead of the Makefile.dts include.
    grep -q "$UDT_NAME.dtb" "$ub/arch/riscv/dts/Makefile" || \
        sed -i "s|^include \$(srctree)/scripts/Makefile.dts|dtb-y += $UDT_NAME.dtb  # GateCore, copy only\n&|" "$ub/arch/riscv/dts/Makefile"
    grep -q "$UDT_NAME.dtb" "$ub/arch/riscv/dts/Makefile" || { echo "could not add $UDT_NAME.dtb to the U-Boot dts Makefile" >&2; exit 1; }
    PATH="$O/host/bin:$PATH" make -s -j"$(nproc)" -C "$ub" \
        CROSS_COMPILE="$XC" ARCH=riscv \
        HOSTCC="/usr/bin/gcc -O2 -isystem $O/host/include" \
        HOSTLDFLAGS="-L$O/host/lib -Wl,-rpath,$O/host/lib" \
        DEVICE_TREE="$UDT_NAME" all
    # The embedded DT (dts/dt.dtb -> u-boot.bin, dts/dt-spl.dtb -> u-boot-spl.bin) must be ours in both stages.
    # (The U-Boot build also writes an sd.iso inside the copy, from arch/riscv/cpu/k230/config.mk; unused.)
    local f
    "$ub/scripts/dtc/dtc" -I dtb -O dts "$ub/dts/dt.dtb" 2>/dev/null | grep -q 'GateCore V1.0' \
        || { echo "embedded DT check failed: dts/dt.dtb is not the GateCore DT" >&2; exit 1; }
    for f in "$ub/u-boot.bin" "$ub/spl/u-boot-spl.bin"; do
        grep -aq 'GateCore V1.0' "$f" || { echo "embedded DT check failed: $f has no GateCore DT" >&2; exit 1; }
    done
    package_uboot "$ub"
}

# Same steps as the SDK's board/canaan/k230-soc/post-image.sh gen_uboot_bin (non-secure "-n" images only).
package_uboot() {
    local ub="$1" w="$OUTDIR/uboot"
    local fwgen="python3 $ub/tools/firmware_gen_no_securiy.py" mkimage="$ub/tools/mkimage"
    local base
    base=$(awk '/CONFIG_MEM_LINUX_SYS_BASE/{print $3}' "$ub/board/canaan/common/sdk_autoconf.h")
    rm -rf "$w"; mkdir -p "$w"
    (
        cd "$w"
        cp "$ub/u-boot.bin" "$ub/spl/u-boot-spl.bin" .
        # SPL: firmware header only
        cp u-boot-spl.bin u-boot-spl.bin.t; $fwgen -i u-boot-spl.bin.t -o fn_u-boot-spl.bin -n >/dev/null; rm -f u-boot-spl.bin.t
        # U-Boot: k230 gzip (+ first-byte fix), U-Boot legacy header, firmware header
        local gz="$SDK/tools/k230_priv_gzip" n
        for n in 8 9 7 6 5 4; do "$gz" -n$n -f -k u-boot.bin && break; done
        sed -i -e "1s/\x08/\x09/" u-boot.bin.gz
        "$mkimage" -A riscv -C gzip -O u-boot -T firmware -a "$base" -e "$base" -n uboot -d u-boot.bin.gz ug_u-boot.bin >/dev/null
        cp ug_u-boot.bin ug_u-boot.bin.t; $fwgen -i ug_u-boot.bin.t -o fn_ug_u-boot.bin -n >/dev/null; rm -f ug_u-boot.bin.t
    )
    # Slots in genimage.cfg: SPL 1 MiB and 1.5 MiB (512 KiB each), U-Boot 2 MiB (1 MiB, env at 3 MiB).
    [ "$(stat -c %s "$w/fn_u-boot-spl.bin")" -le $((0x80000)) ] || { echo "SPL too big for its 512 KiB slot" >&2; exit 1; }
    [ "$(stat -c %s "$w/fn_ug_u-boot.bin")" -le $((0x100000)) ] || { echo "U-Boot too big for its 1 MiB slot" >&2; exit 1; }
    echo "   $w/fn_u-boot-spl.bin ($(stat -c %s "$w/fn_u-boot-spl.bin") B), $w/fn_ug_u-boot.bin ($(stat -c %s "$w/fn_ug_u-boot.bin") B)"
}

build_kernel_dtb
[ "$DO_UBOOT" = 1 ] && build_uboot
if [ "$DTB_ONLY" = 1 ]; then echo "done (--dtb-only)"; exit 0; fi

# ---------------------------------------------------------------- 3. image
WORK=$(mktemp -d "$HOME/gcimg.XXXX")
MNT="$WORK/mnt"
LOOP=""
cleanup() {
    set +e
    mountpoint -q "$MNT" && sudo umount "$MNT"
    [ -n "$LOOP" ] && sudo losetup -d "$LOOP"
    rm -rf "$WORK"
}
trap cleanup EXIT

echo "== image: unpacking $(basename "$IN") ..."
gunzip -c "$IN" > "$WORK/img"

if [ "$DO_UBOOT" = 1 ]; then
    echo "   raw: SPL @1M and @1.5M, U-Boot @2M"
    dd if="$OUTDIR/uboot/fn_u-boot-spl.bin" of="$WORK/img" bs=512 seek=$((0x100000/512)) conv=notrunc status=none
    dd if="$OUTDIR/uboot/fn_u-boot-spl.bin" of="$WORK/img" bs=512 seek=$((0x180000/512)) conv=notrunc status=none
    dd if="$OUTDIR/uboot/fn_ug_u-boot.bin"  of="$WORK/img" bs=512 seek=$((0x200000/512)) conv=notrunc status=none
fi

LOOP=$(sudo losetup -fP --show "$WORK/img")
sudo partprobe "$LOOP" 2>/dev/null || true
mkdir -p "$MNT"

BOOTP=""; ROOTP=""
for p in "${LOOP}"p*; do
    t=$(sudo blkid -o value -s TYPE "$p" 2>/dev/null || true)
    case "$t" in ext2|ext3|ext4) ;; *) continue ;; esac
    sudo mount "$p" "$MNT"
    if [ -f "$MNT/force_dtb" ] && [ -f "$MNT/Image" ]; then BOOTP=$p
    elif [ -d "$MNT/etc/init.d" ]; then ROOTP=$p
    fi
    sudo umount "$MNT"
done
[ -n "$BOOTP" ] || { echo "no boot partition with force_dtb + Image found" >&2; exit 1; }
[ -n "$ROOTP" ] || { echo "no rootfs partition found" >&2; exit 1; }
echo "   boot: $BOOTP  rootfs: $ROOTP"

sudo mount "$BOOTP" "$MNT"
OLD_DTB=$(tr -d '\r\n' < "$MNT/force_dtb")
sudo install -m 644 -o root -g root "$OUTDIR/$DTB_NAME" "$MNT/$DTB_NAME"
echo "$DTB_NAME" | sudo tee "$MNT/force_dtb" >/dev/null
echo "   force_dtb: $OLD_DTB -> $(cat "$MNT/force_dtb")"
ls -la "$MNT"
sync; sudo umount "$MNT"

sudo mount "$ROOTP" "$MNT"
[ -x "$MNT/etc/init.d/S41gatecore_usb" ] || echo "WARNING: input has no /etc/init.d/S41gatecore_usb (not a gcusb image?)" >&2
sudo mkdir -p "$MNT/etc/gatecore"
REPO=$(realpath "$HERE/../..")
APP_NOTE="no app"
if [ "$DO_APP" = 1 ]; then
    DAEMON="$REPO/firmware/device-daemon/build/gatecore-daemon"
    MODEL="$REPO/models/kmodel/gatecore_yolov9t_320_v1.kmodel"
    LEDKO="$REPO/firmware/drivers/gc_led/gc_led.ko"
    for f in "$DAEMON" "$MODEL" "$LEDKO" "$REPO/firmware/config/S39gatecore_led" "$REPO/firmware/config/S41gatecore_usb" "$REPO/firmware/config/S90gatecore_test"              "$REPO/firmware/config/S95gatecore_daemon" "$REPO/firmware/config/usb.conf"; do
        [ -f "$f" ] || { echo "missing $f (build the daemon with firmware/device-daemon/build.sh, or use --no-app)" >&2; exit 1; }
    done
    grep -q '^GC_DAEMON=yes' "$REPO/firmware/config/usb.conf" || echo "WARNING: firmware/config/usb.conf has GC_DAEMON != yes" >&2
    sudo install -m 755 -o root -g root "$DAEMON" "$MNT/usr/bin/gatecore-daemon"
    KVER=$(ls "$MNT/lib/modules" | head -1)
    [ -n "$KVER" ] || { echo "no /lib/modules/<kver> in the rootfs" >&2; exit 1; }
    sudo mkdir -p "$MNT/lib/modules/$KVER/extra"
    sudo install -m 644 -o root -g root "$LEDKO" "$MNT/lib/modules/$KVER/extra/gc_led.ko"
    for s in S39gatecore_led S41gatecore_usb S90gatecore_test S95gatecore_daemon; do
        sed 's/\r$//' "$REPO/firmware/config/$s" | sudo tee "$MNT/etc/init.d/$s" >/dev/null
        sudo chmod 755 "$MNT/etc/init.d/$s"
    done
    sed 's/\r$//' "$REPO/firmware/config/usb.conf" | sudo tee "$MNT/etc/gatecore/usb.conf" >/dev/null
    sudo mkdir -p "$MNT/usr/share/gatecore"
    sudo install -m 644 -o root -g root "$MODEL" "$MNT/usr/share/gatecore/$(basename "$MODEL")"
    APP_NOTE="app: gatecore-daemon $(sha256sum "$DAEMON" | cut -c1-12), model $(sha256sum "$MODEL" | cut -c1-12), gc_led $(sha256sum "$LEDKO" | cut -c1-12)"
    echo "   installed: $APP_NOTE"
fi
UB_NOTE="devkit SPL/U-Boot"; [ "$DO_UBOOT" = 1 ] && UB_NOTE="SPL/U-Boot DT $UDT_NAME"
echo "GateCore_V1.0 rev A board image, built $(date -u +%Y-%m-%dT%H:%MZ) from $(basename "$IN"): DTB $DTB_NAME, $UB_NOTE, $APP_NOTE" \
    | sudo tee -a "$MNT/etc/gatecore/IMAGE_INFO" >/dev/null
cat "$MNT/etc/gatecore/IMAGE_INFO"
sync; sudo umount "$MNT"
sudo losetup -d "$LOOP"; LOOP=""

echo "== compressing -> $(basename "$OUT") ..."
gzip -c "$WORK/img" > "$OUT"
ls -la "$OUT"
if [ "$DO_UBOOT" = 1 ]; then
    echo "NOTE: this image's SPL/U-Boot programs IO banks 4/5 for 1.8 V. GateCore board only: do NOT boot it on the"
    echo "      devkit (its banks 4/5 run at 3.3 V). To try the board DTB on the devkit, build with --no-uboot."
fi
