"""Driven by host_test.sh: gatecore-daemon (stub engine) over a pty, through the host SDK. Checks ordering, pipelining,
lost-packet recovery, GC01 faults, the watchdog and the heartbeat. Prints PASS/FAIL per check; exit code 1 on any FAIL."""
import json
import os
import struct
import sys
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "host", "gatecore-python"))
from gatecore import GateCore, GateCoreError  # noqa: E402
from gatecore import protocol as P  # noqa: E402

port, log = sys.argv[1], sys.argv[2]
fails = []


def check(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")
    if not ok:
        fails.append(name)


def frame(i):
    f = np.zeros((320, 320, 3), np.uint8)
    f[0, 0, 0], f[0, 0, 1] = i % 256, i % 200
    return f


def cls_ok(i, d):
    return d is not None and int(d[0, 0]) == (i % 256) % 80 and abs(d[0, 2] - (i % 200) / 512) < 1e-6


gc = GateCore.open(port)
info = gc.device_info()
check("device_info", info["max_inflight"] == 2 and info["firmware_version"].startswith("0.2."), json.dumps(info)[:120])

# 1. one in flight
t = time.perf_counter()
bad = [i for i in range(100) if not cls_ok(i, gc.detect_raw(frame(i)))]
fps1 = 100 / (time.perf_counter() - t)
check("one-in-flight order", not bad, f"{fps1:.1f} FPS, bad {bad[:5]}")

# 2. pipelined, 2 in flight
t = time.perf_counter()
res = list(gc.detect_stream((frame(i) for i in range(300)), inflight=2))
fps2 = 300 / (time.perf_counter() - t)
bad = [i for i, d in enumerate(res) if not cls_ok(i, d)]
check("pipelined order", len(res) == 300 and not bad, f"{fps2:.1f} FPS (stub KPU 16.4 ms -> max 61), bad {bad[:5]}")

# 3. a lost 512-byte packet inside request #50 of a pipelined stream (V3 failure mode)
send0, n = gc._send, [0]


def lossy(fr):
    n[0] += 1
    if n[0] == 50 and len(fr) > 100000:
        fr = fr[:100000] + fr[100512:]
    send0(fr)


gc._send = lossy
s0 = dict(gc.stats)
res = list(gc.detect_stream((frame(i) for i in range(200)), inflight=2))
gc._send = send0
d = {k: gc.stats[k] - s0[k] for k in gc.stats}
bad = [i for i, x in enumerate(res) if not cls_ok(i, x)]
check("lost packet recovered in order", len(res) == 200 and not bad and d["failed"] == 0 and d["retries"] >= 1, str(d))

# 4. GC01 faults (one in flight, raw frames)
raw = b"\0" * 16 + struct.pack("<f", 0.25) + frame(7).tobytes()


def raw_req(b, timeout=1.0):
    gc.port.reset_input_buffer()
    gc._send(b)
    return gc.reader.read(time.monotonic() + timeout)


def code(f):
    return json.loads(f.payload).get("error") if f is not None and f.is_error else None


f = bytearray(P.encode(P.DETECT, 900001, raw, P.BINARY_RESULT, P.RAW_U8_NHWC)); f[-1] ^= 0xFF
r = raw_req(bytes(f)); check("fault bad CRC", code(r) == "CRC_ERROR" and r.seq == 900001, code(r))
f = P.encode(P.DETECT, 900002, raw, P.BINARY_RESULT, P.RAW_U8_NHWC)
t = time.perf_counter(); r = raw_req(f[: len(f) // 2], 1.5)
check("fault truncated", code(r) == "RX_TIMEOUT" and r.seq == 900002, f"{code(r)} after {(time.perf_counter() - t) * 1000:.0f} ms")
r = raw_req(P.encode(P.DETECT, 900003, raw[:-100], P.BINARY_RESULT, P.RAW_U8_NHWC)); check("fault bad length", code(r) == "BAD_LENGTH", code(r))
r = raw_req(os.urandom(3000).replace(b"GC01", b"XXXX") + P.encode(P.PING, 900004))
check("fault garbage then PING", r is not None and r.cmd == P.PING and r.seq == 900004 and not r.is_error)
# pipelined: bad-CRC request followed at once by a good one -> CRC_ERROR(N), then N+1 answered, in order
f = bytearray(P.encode(P.DETECT, 900005, raw, P.BINARY_RESULT, P.RAW_U8_NHWC)); f[-1] ^= 0xFF
gc.port.reset_input_buffer(); gc._send(bytes(f) + P.encode(P.DETECT, 900006, raw, P.BINARY_RESULT, P.RAW_U8_NHWC))
r1 = gc.reader.read(time.monotonic() + 1); r2 = gc.reader.read(time.monotonic() + 1)
check("pipelined bad CRC then good", code(r1) == "CRC_ERROR" and r1.seq == 900005 and r2 is not None and r2.seq == 900006
      and not r2.is_error, f"{code(r1)} {r1.seq if r1 else None} / {r2.seq if r2 else None}")

# 5. watchdog: a frame that "hangs" 3 s in the KPU stage
hang = frame(0); hang[0, 0, 0], hang[0, 0, 1] = 0xAB, 0xCD
t = time.perf_counter()
try:
    gc.detect_raw(hang)
    check("hang -> host failure", False, "no error")
except GateCoreError as e:
    check("hang -> host failure after retry", e.code == "TIMEOUT", f"{e} after {(time.perf_counter() - t) * 1000:.0f} ms")
time.sleep(6.5)                                            # device finishes both hung attempts (stale replies)
gc.ping()
check("recovers after hang", cls_ok(5, gc.detect_raw(frame(5))), str(gc.stats))

info = gc.device_info()
L = info["link"]
check("link counters", L["crc_errors"] >= 3 and L["rx_timeouts"] >= 1 and L["bad_length"] >= 1 and L["tx_drops"] == 0, str(L))
gc.close()

time.sleep(2.5)
text = open(log).read()
check("watchdog stall logged", "WATCHDOG: worker in KPU" in text and "thread" in text and "wchan" in text)
check("watchdog recovery logged", "WATCHDOG: worker moved on" in text)
check("heartbeat", "hb up" in text)
print(f"\none-in-flight {fps1:.1f} FPS, pipelined {fps2:.1f} FPS (stub)")
print("ALL PASS" if not fails else f"FAILED: {fails}")
sys.exit(1 if fails else 0)
