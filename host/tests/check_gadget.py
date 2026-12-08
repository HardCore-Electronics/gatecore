r"""Check the GateCore USB gadget from the host: find the CDC-ACM port, then (optionally) an echo round-trip test.

    python host/tests/check_gadget.py              # list GateCore ports (VID 0x29F1 by default)
    python host/tests/check_gadget.py --echo       # + byte-transparency test (T2 payloads + 64 KiB)
    python host/tests/check_gadget.py --echo --port COM17 --serial GC-603A85DD

--echo talks to the dev test service on the device (/etc/init.d/S90gatecore_test, /usr/bin/v3_rx), which owns
/dev/ttyGS0 from boot: each payload is sent as "V3EC" u32 n + n bytes and must come back unchanged.
No adb process control: starting test processes over this image's pty-only adbd was unreliable (2026-10-04).
Exit code 0 = every check passed.
"""
import argparse
import os
import struct
import sys
import threading
import time

import serial
from serial.tools import list_ports

def find_ports(vid, serial_no=None):
    ports = [p for p in list_ports.comports() if p.vid == vid]
    if serial_no:
        ports = [p for p in ports if p.serial_number == serial_no]
    return ports


def round_trip(p, payload, label):
    """Write and read concurrently. Writing a large block before reading deadlocks against an echo loop:
    the device's TX fills up, the loop stops reading, and the host write blocks for good."""
    p.reset_input_buffer()
    t0 = time.perf_counter()
    err = []

    def writer():
        try:
            p.write(b"V3EC" + struct.pack("<I", len(payload)))
            for i in range(0, len(payload), 4096):
                p.write(payload[i:i + 4096])
            p.flush()
        except serial.SerialTimeoutException as e:
            err.append(e)

    w = threading.Thread(target=writer, daemon=True)
    w.start()
    got = b""
    deadline = time.monotonic() + 5.0 + len(payload) / 200_000
    while len(got) < len(payload) and time.monotonic() < deadline:
        got += p.read(min(65536, len(payload) - len(got)))
    w.join(timeout=2)
    if err:
        print(f"  {label:<26} write timeout after {len(got)} B echoed")
    ms = (time.perf_counter() - t0) * 1000
    ok = got == payload
    print(f"  {label:<26} {'OK  ' if ok else 'FAIL'} {len(got):>5}/{len(payload)} B  {ms:7.2f} ms")
    return ok


def echo_test(port):
    with serial.Serial(port, 115200, timeout=0.2, write_timeout=5) as p:
        time.sleep(0.3)
        p.reset_input_buffer()
        ok = round_trip(p, bytes(range(256)), "all 256 byte values")
        ok &= round_trip(p, os.urandom(4096), "4096 B random")
        ok &= all(round_trip(p, os.urandom(64), f"64 B burst {i + 1}/10") for i in range(10))
        ok &= round_trip(p, os.urandom(65536), "64 KiB random")
    return ok


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vid", type=lambda s: int(s, 0), default=0x29F1)
    ap.add_argument("--serial", help="USB serial number to select one dongle (GC-...)")
    ap.add_argument("--port", help="skip discovery and use this port (COMx or /dev/ttyACMx)")
    ap.add_argument("--echo", action="store_true", help="run the byte-transparency test")
    a = ap.parse_args()

    ports = find_ports(a.vid, a.serial)
    print(f"GateCore ports (VID 0x{a.vid:04X}):")
    for p in ports:
        print(f"  {p.device:<14} pid=0x{p.pid:04X} serial={p.serial_number} product={p.product} "
              f"iface={p.location}")
    if not ports and not a.port:
        print("  none found. Is the board booted? In Device Manager / lsusb, look for VID 29F1.")
        sys.exit(1)
    if not a.echo:
        sys.exit(0)

    port = a.port or ports[0].device
    if not a.port and len(ports) > 1:
        print(f"several ports; testing {port} (use --serial or --port to choose)")
    print(f"echo test on {port} (device test service):")
    ok = echo_test(port)
    print(f"OVERALL: {'PASS' if ok else 'FAIL'}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
