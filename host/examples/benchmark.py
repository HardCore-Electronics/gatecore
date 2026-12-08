"""GateCore benchmark: N simulated cameras, each at a fixed detect rate, sharing one device (test plan T0).

    python host/examples/benchmark.py                      # 3 cameras x 5 FPS for 10 min
    python host/examples/benchmark.py --cams 3 --fps 5 --secs 600 [--images DIR]
    python host/examples/benchmark.py --fps 0 --secs 60                    # flat out, one in flight
    python host/examples/benchmark.py --inflight 2 --secs 60               # flat out, pipelined (daemon v1)

Each camera is a thread with its own frame stream and schedule. The SDK keeps one request in flight, so the
threads share the device through a lock, like Frigate's single detector process. Reports per-camera achieved FPS,
the aggregate, and latency (wait for the device + request) p50/p95/max. --fps 0 runs every camera flat out.
--inflight N (N > 1) is a flat-out throughput test of the pipelined path (SDK detect_stream; --cams/--fps ignored):
latency there runs from the frame being handed to the SDK, which happens when a device slot is free, to its result.
"""
import argparse
import glob
import os
import sys
import threading
import time

import numpy as np
from PIL import Image

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "host", "gatecore-python"))
from gatecore import GateCore  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cams", type=int, default=3)
    ap.add_argument("--fps", type=float, default=5, help="detect rate per camera")
    ap.add_argument("--secs", type=float, default=600)
    ap.add_argument("--images", default=os.path.join(ROOT, "host", "data", "coco128"))
    ap.add_argument("--port")
    ap.add_argument("--inflight", type=int, default=1, help="> 1: pipelined flat-out test (daemon v1)")
    a = ap.parse_args()

    paths = sorted(glob.glob(os.path.join(a.images, "*.jpg")) + glob.glob(os.path.join(a.images, "*.png")))
    if paths:
        frames = [np.array(Image.open(p).convert("RGB").resize((320, 320)), dtype=np.uint8) for p in paths[:96]]
    else:                                                         # no image folder: synthetic frames (timing only)
        print(f"no images in {a.images}: using 32 synthetic frames (throughput/latency only, no real detections)")
        rng = np.random.default_rng(0)
        frames = [rng.integers(0, 256, (320, 320, 3), dtype=np.uint8) for _ in range(32)]

    gc = GateCore.open(a.port)
    info = gc.device_info()
    print(f"GateCore fw {info.get('firmware_version')}, model {info.get('active_model')}, {info.get('temperature_c', 0):.1f} C")
    if a.inflight > 1:
        return stream(gc, frames, a)
    lock = threading.Lock()
    lat = [[] for _ in range(a.cams)]
    count = [0] * a.cams
    dev = []                                                      # request-only latency (inside the lock)
    t_end = time.perf_counter() + a.secs
    errors = []                                                   # (cam, elapsed s, exception): any entry = FAIL

    def camera(i):
        try:
            _camera(i)
        except Exception as e:                                    # e.g. the COM port vanished: record it, don't pass
            errors.append((i, time.perf_counter() - t0, e))

    def _camera(i):
        period = 1.0 / a.fps if a.fps > 0 else 0.0
        nxt = time.perf_counter() + i * period / a.cams          # stagger the cameras
        k = i * 31
        while True:
            now = time.perf_counter()
            if now >= t_end:
                return
            if now < nxt:
                time.sleep(nxt - now)
            nxt += period
            t = time.perf_counter()
            with lock:
                td = time.perf_counter()
                gc.detect_raw(frames[k % len(frames)])
                dev.append((time.perf_counter() - td) * 1000)
            lat[i].append((time.perf_counter() - t) * 1000)
            count[i] += 1; k += 1

    t0 = time.perf_counter()
    threads = [threading.Thread(target=camera, args=(i,), daemon=True) for i in range(a.cams)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    el = time.perf_counter() - t0

    for i in range(a.cams):
        s = sorted(lat[i]) or [0]
        print(f"cam{i + 1}: {count[i] / el:5.2f} FPS  p50 {s[len(s) // 2]:5.1f}  p95 {s[int(len(s) * 0.95)]:5.1f}  max {s[-1]:6.1f} ms")
    s = sorted(x for l in lat for x in l) or [0]
    agg = sum(count) / el
    print(f"aggregate: {agg:.2f} FPS (target {a.cams * a.fps:g}{', flat out' if a.fps <= 0 else ''})  p50 {s[len(s) // 2]:.1f}  p95 {s[int(len(s) * 0.95)]:.1f} ms; "
          f"client {gc.stats}")
    d = sorted(dev) or [0]
    print(f"device request only: p50 {d[len(d) // 2]:.1f}  p95 {d[int(len(d) * 0.95)]:.1f}  max {d[-1]:.1f} ms")
    ran_full = el >= 0.98 * a.secs
    for i, t, e in errors:
        print(f"ERROR cam{i + 1} stopped at {t:.1f} s: {type(e).__name__}: {e}")
    if not ran_full:
        print(f"ERROR ran {el:.1f} s of the requested {a.secs:g} s")
    ok = not errors and ran_full and gc.stats["failed"] == 0
    if a.fps > 0:
        # Flat out, the camera threads starve each other on the (unfair) lock, so wait+request latency is not meaningful.
        ok = ok and agg >= 0.95 * a.cams * a.fps and s[int(len(s) * 0.95)] < 200
    print("PASS" if ok else "FAIL")
    try:
        gc.close()
    except Exception:
        pass
    sys.exit(0 if ok else 1)


def stream(gc, frames, a):
    t_pull = []

    def source():
        t_end = time.perf_counter() + a.secs
        k = 0
        while time.perf_counter() < t_end:
            t_pull.append(time.perf_counter())
            yield frames[k % len(frames)]
            k += 1

    lat = []
    t0 = time.perf_counter()
    for k, d in enumerate(gc.detect_stream(source(), inflight=a.inflight)):
        lat.append((time.perf_counter() - t_pull[k]) * 1000)
    el = time.perf_counter() - t0
    s = sorted(lat) or [0]
    print(f"pipelined x{min(a.inflight, gc.max_inflight)} (device max_inflight {gc.max_inflight}): {len(lat) / el:.2f} FPS "
          f"flat out over {el:.0f} s; latency p50 {s[len(s) // 2]:.1f}  p95 {s[int(len(s) * 0.95)]:.1f}  max {s[-1]:.1f} ms; "
          f"client {gc.stats}")
    print("PASS" if gc.stats["failed"] == 0 else "FAIL")
    gc.close()


if __name__ == "__main__":
    main()
