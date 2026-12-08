# firmware/config: files installed on the device

| File | On device | Purpose |
|---|---|---|
| `S39gatecore_led` | `/etc/init.d/S39gatecore_led` (755) | Loads the status-LED module `gc_led` (`/lib/modules/<kver>/extra/gc_led.ko`): dim blue until the daemon serves |
| `S41gatecore_usb` | `/etc/init.d/S41gatecore_usb` (755) | USB gadget at boot. Replaces the SDK's `S41adb_mtp`. |
| `usb.conf` | `/etc/gatecore/usb.conf` (644) | Gadget settings: mode `dev`/`prod`, VID/PID, strings, serial. Owner of `ttyGS0`: `GC_DAEMON=yes` / `GC_TEST_SERVICE=no` (default), `GC_MODEL` |
| `S95gatecore_daemon` | `/etc/init.d/S95gatecore_daemon` (755) | Starts `gatecore-daemon` at boot, restarts it if it exits (see `../device-daemon/README.md`) |
| `S90gatecore_test` | `/etc/init.d/S90gatecore_test` (755) | Dev test service (`/usr/bin/v3_rx`) for `check_gadget.py --echo` and `v3_throughput.py`; only with `GC_TEST_SERVICE=yes` |

## USB gadget (`S41gatecore_usb`)

- **dev** (default): CDC-ACM + ADB, 5 of the DWC2's 7 endpoints. **prod**: CDC-ACM only (3).
- **No MTP.** It doesn't fit the endpoint budget with ACM (T2), and this image has no `umtprd`. The stock script still sets MTP up, which can block the whole gadget from binding.
- Built atomically: every function is created before the UDC is bound (T2). In dev mode it waits for adbd's FunctionFS (`ep1`) before binding.
- CDC-ACM is the first function, so it gets interfaces 0/1 in both modes.
- Device class EF/02/01 (IAD composite). Windows binds `usbser.sys` with no INF.
- **Per-device USB serial**, used by the host to tell several dongles apart. Source, in order: device-tree serial, then SD/eMMC card serial, then MAC; all as `GC-…`. Override it with `GC_USB_SERIAL`.
- `ttyGS0` starts in `raw -echo` for manual tests. **gatecore-daemon must set its own termios (cfmakeraw).**
- On the device: `/etc/init.d/S41gatecore_usb status | restart | stop`. Messages go to dmesg as `gatecore-usb:`.

## Getting it onto the devkit

The stock image's ADB may not come up (MTP with no daemon), so patch the image instead of pushing over adb:

```
# WSL or Linux, from the repo's firmware/ folder
bash scripts/patch_image_usb.sh images/BPI-CanMV-K230D-Zero_sdk-ea816b2_nncase-2.11.0_2026-10-02.img.gz
# -> ..._gcusb.img.gz next to it. The stock S41adb_mtp is moved to /etc/gatecore/S41adb_mtp.stock.
```

Flash `…_gcusb.img.gz` with Rufus (DD mode). Boot, then on the host:

```
python host/tests/check_gadget.py            # COM port, serial number
python host/tests/check_gadget.py --echo     # byte transparency incl. 64 KiB (needs GC_TEST_SERVICE=yes, GC_DAEMON=no)
```

To update a running board later (dev mode, adb working): `adb push S41gatecore_usb /etc/init.d/`, `adb push usb.conf /etc/gatecore/`, `adb shell sync`, then `adb shell reboot`.

## Verified on the devkit, 2026-10-04 (BPI-CanMV-K230D-Zero, `…_gcusb.img.gz`, fresh 128 GB card)

- Gadget bound at 14.5 s, UDC `91500000.usb` state `configured`.
- Windows: composite `USB\VID_29F1&PID_0105\GC-603A85DD`; CDC-ACM = MI_00 → COM17 (usbser, no INF); ADB = MI_02. `adb devices` shows `GC-603A85DD`.
- `python host/tests/check_gadget.py --echo` **PASS**:
  - 256 B: 1.3 ms
  - 4 KiB: 1.5 ms
  - 10 × 64 B: 0.4–1.4 ms
  - 64 KiB: 6.2 ms (≈ 10 MB/s each way through a shell `cat` loop; V3 measures the real one-way throughput)
- `/etc/gatecore/usb-boot.log` is written 15 s after the bind.

Pitfalls found on the way:
- **Large echo writes deadlock** if the host writes the whole block before reading. The host test now writes and reads concurrently, with write timeouts.
- **adbd here is pty-only.**
  - Send only single-line commands through `adb shell`; a multi-line command left it waiting.
  - Killing a hung `adb shell` wedges the shell service until reboot (`adb devices` still works).
- **busybox has no `pkill`.** The echo helpers in `host/tests/device/` use a PID file.
- **Never `kill` a token list that might contain 0**: `kill 0` takes the adb session down.
- **After replugging J2** (board powered from J1), wait about 10 s before checking; enumeration is slower than on a fresh boot.
- **The first attempt showed nothing on J2** and then "USB device not recognized" on replug. With the same image on a fresh flash it worked, so the cause was most likely the cable/port at the time, not the script.
