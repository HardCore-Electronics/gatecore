"""SDK start_async()/submit() against the simulated device (tests/fake_device.py), no hardware needed.

    python host/tests/test_async_fake.py

1. order + correctness: every submitted frame gets exactly one result, in submit order, carrying its own marker
2. throughput: one in flight vs two (fake link 9 MB/s, 26 ms inference)
3. link faults: lost response, corrupt response, CRC_ERROR, a frame lost twice (-> None), lost last frame (timeout)
4. port closed mid-stream: outstanding frames -> None, submit() raises, results == accepted frames
"""
import os
import sys
import threading
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fake_device import FakeLink, mark, marker  # noqa: E402  (also puts the SDK on sys.path)
from gatecore import GateCore, GateCoreError  # noqa: E402

BASE = np.random.default_rng(0).integers(0, 255, (320, 320, 3), dtype=np.uint8)


def run(link, n, inflight=2, close_after=None):
    """Submit n marked frames from one thread, collect from another. Returns (accepted, results, gc, seconds)."""
    gc = GateCore(link)
    results = gc.start_async(inflight=inflight)
    accepted, got = [], []

    def consume():
        while len(got) < n:
            item = results.get(timeout=5)
            got.append(item)

    t = threading.Thread(target=consume, daemon=True)
    t0 = time.perf_counter()
    t.start()
    for i in range(n):
        if close_after is not None and i == close_after:
            link.close()
        try:
            gc.submit(mark(BASE.copy(), i), tag=i, timeout=5)
            accepted.append(i)
        except GateCoreError:
            pass
    while len(got) < len(accepted) and t.is_alive():
        time.sleep(0.01)
    el = time.perf_counter() - t0
    if close_after is None:
        gc.stop_async()
    return accepted, got, gc, el


def check(accepted, got, expect_none=()):
    tags = [g[0] for g in got]
    ok = tags == accepted
    for tag, dets in got:
        if tag in expect_none:
            ok &= dets is None
        else:
            ok &= dets is not None and marker(dets) == tag
    return ok


def main():
    ok = True

    acc, got, gc, el = run(FakeLink(infer_ms=2, mbps=200), 300)
    r = check(acc, got)
    print(f"1. order + correctness: {len(got)}/{len(acc)} results, in order, own marker: {r}; stats {gc.stats}")
    ok &= r

    fps = {}
    for k in (1, 2):
        acc, got, gc, el = run(FakeLink(infer_ms=26, mbps=9), 60, inflight=k)
        fps[k] = len(got) / el
        ok &= check(acc, got)
    r = fps[2] > fps[1] * 1.3
    print(f"2. throughput (fake 9 MB/s, 26 ms): one in flight {fps[1]:.1f} FPS, two {fps[2]:.1f} FPS: {r}")
    ok &= r

    # frame 5 lost once, 9 corrupt once, 13 CRC_ERROR once: all recovered by the one retry
    acc, got, gc, el = run(FakeLink(infer_ms=2, mbps=200, drop={5: 1}, corrupt={9: 1}, error={13: 1}), 40)
    first = check(acc, got) and gc.stats["retries"] == 3 and gc.stats["failed"] == 0
    # frame 20 lost twice: it fails (None), the frames around it are fine
    acc2, got2, gc2, _ = run(FakeLink(infer_ms=2, mbps=200, drop={20: 2}), 30)
    second = check(acc2, got2, expect_none={20}) and gc2.stats["failed"] == 1
    # the last frame's first request lost: no later response reveals it, so only the 0.4 s timeout does
    acc3, got3, gc3, el3 = run(FakeLink(infer_ms=2, mbps=200, drop={9: 1}), 10)
    third = check(acc3, got3) and gc3.stats["timeouts"] == 1
    r = first and second and third
    print(f"3. faults: lost/corrupt/CRC_ERROR recovered: {first} ({gc.stats}); "
          f"lost twice -> None, rest ok: {second}; last frame lost -> timeout + retry: {third} ({el3:.2f} s); {r}")
    ok &= r

    acc, got, gc, el = run(FakeLink(infer_ms=26, mbps=9), 80, close_after=30)
    nones = sum(d is None for _, d in got)
    r = ([g[0] for g in got] == acc and 28 <= len(acc) <= 32 and nones >= 1 and gc.async_error is not None
         and all(d is None or marker(d) == t for t, d in got))
    print(f"4. port closed after 30: accepted {len(acc)}, results {len(got)} ({nones} None), "
          f"error {gc.async_error!r}: {r}")
    ok &= r

    print("PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
