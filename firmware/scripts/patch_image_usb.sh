#!/bin/bash
# Patch a K230D SD image with the GateCore USB gadget init (run in WSL; needs sudo for losetup/mount).
#
#   firmware/scripts/patch_image_usb.sh IN.img.gz [OUT.img.gz]
#
# In the rootfs partition it:
#   - installs /etc/init.d/S41gatecore_usb, /etc/init.d/S90gatecore_test (755) and /etc/gatecore/usb.conf (644)
#     from firmware/config/, and /usr/bin/v3_rx from firmware/tools/v3_rx/ (dev test service)
#   - moves the stock /etc/init.d/S41adb_mtp to /etc/gatecore/S41adb_mtp.stock, so rcS no longer runs it
#     (it sets up MTP, and the image has no umtprd)
# The input image is not modified. OUT defaults to IN with _gcusb before .img.gz.
set -euo pipefail

IN=$(realpath "$1")
OUT=${2:-${IN%.img.gz}_gcusb.img.gz}
HERE=$(cd "$(dirname "$0")" && pwd)
CFG=$(realpath "$HERE/../config")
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

TOOLS=$(realpath "$HERE/../tools")
for f in S41gatecore_usb S90gatecore_test usb.conf; do
    [ -f "$CFG/$f" ] || { echo "missing $CFG/$f" >&2; exit 1; }
    if grep -q $'\r' "$CFG/$f"; then echo "$CFG/$f has CRLF line endings; fix before patching" >&2; exit 1; fi
done

echo "unpacking $(basename "$IN") ..."
gunzip -c "$IN" > "$WORK/img"
LOOP=$(sudo losetup -fP --show "$WORK/img")
sudo partprobe "$LOOP" 2>/dev/null || true
mkdir -p "$MNT"

ROOTP=""
for p in "${LOOP}"p*; do
    t=$(sudo blkid -o value -s TYPE "$p" 2>/dev/null || true)
    case "$t" in ext2|ext3|ext4) ;; *) continue ;; esac
    sudo mount "$p" "$MNT"
    if [ -d "$MNT/etc/init.d" ] && [ -x "$MNT/usr/bin/adbd" ]; then ROOTP=$p; break; fi
    sudo umount "$MNT"
done
[ -n "$ROOTP" ] || { echo "no rootfs partition with /etc/init.d and adbd found" >&2; exit 1; }
echo "rootfs: $ROOTP"

sudo mkdir -p "$MNT/etc/gatecore"
if [ -f "$MNT/etc/init.d/S41adb_mtp" ]; then
    sudo mv "$MNT/etc/init.d/S41adb_mtp" "$MNT/etc/gatecore/S41adb_mtp.stock"
    echo "stock S41adb_mtp -> /etc/gatecore/S41adb_mtp.stock"
fi
sudo install -m 755 -o root -g root "$CFG/S41gatecore_usb" "$MNT/etc/init.d/S41gatecore_usb"
sudo install -m 644 -o root -g root "$CFG/usb.conf" "$MNT/etc/gatecore/usb.conf"
sudo install -m 755 -o root -g root "$CFG/S90gatecore_test" "$MNT/etc/init.d/S90gatecore_test"
[ -x "$TOOLS/v3_rx/v3_rx" ] || { echo "missing $TOOLS/v3_rx/v3_rx: run firmware/tools/v3_rx/build.sh" >&2; exit 1; }
sudo install -m 755 -o root -g root "$TOOLS/v3_rx/v3_rx" "$MNT/usr/bin/v3_rx"
echo "GateCore USB gadget, patched $(date -u +%Y-%m-%dT%H:%MZ) from $(basename "$IN")" | sudo tee "$MNT/etc/gatecore/IMAGE_INFO" >/dev/null
for f in "$MNT"/etc/init.d/S41* "$MNT"/etc/init.d/S90* "$MNT"/usr/bin/v3_rx; do ls -la "$f"; done
sync
sudo umount "$MNT"
sudo losetup -d "$LOOP"; LOOP=""

echo "compressing -> $(basename "$OUT") ..."
gzip -c "$WORK/img" > "$OUT"
ls -la "$OUT"
