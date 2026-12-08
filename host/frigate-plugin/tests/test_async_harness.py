"""Pipelined plugin path (send_input / receive_output) without Frigate and without hardware: the simulated device
(host/tests/fake_device.py), Frigate stubbed as in test_plugin_harness.py, and Frigate 0.18's two runners copied in
miniature (one request at a time vs AsyncDetectorRunner's send thread + result thread). Three cameras each wait for
their own result before sending the next frame, as Frigate's camera processes do.

    python host/frigate-plugin/tests/test_async_harness.py [--secs 5]
    python host/frigate-plugin/tests/test_async_harness.py --port /dev/gatecore --secs 30   # same, on the devkit

1. runner patch: 'gatecore' with inflight 2 gets AsyncDetectorRunner; inflight 1 and other types keep the original;
   an unexpected AsyncDetectorRunner signature leaves Frigate unpatched
2. throughput, 3 cameras: one request at a time (detect_raw) vs pipelined; every camera gets its own frame's result
3. link lost mid-run: frames get empty results, the plugin reconnects and detections resume; results stay 1:1
"""
import argparse
import glob
import importlib.util
import os
import queue
import sys
import threading
import time
import types

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "host", "tests"))
from test_plugin_harness import install_stubs  # noqa: E402
from fake_device import FakeLink, mark, marker  # noqa: E402

CAMS = ["cam1", "cam2", "cam3"]


def install_base_stub():
    """frigate.object_detection.base with the parts the plugin patches, same names and signatures as Frigate 0.18."""
    base = types.ModuleType("frigate.object_detection.base")

    class DetectorRunner:
        def __init__(self, name, detection_queue, cameras, avg_speed, start_time, config, detector_config,
                     stop_event):
            self.name, self.detector_config = name, detector_config

        def start(self):
            pass

        def is_alive(self):
            return False

    class AsyncDetectorRunner(DetectorRunner):
        pass

    class ObjectDetectProcess:
        def __init__(self, name, detector_config):
            self.name, self.detector_config = name, detector_config
            self.detection_queue = self.cameras = self.config = self.stop_event = None
            self.avg_inference_speed = types.SimpleNamespace(value=0.01)
            self.detection_start = types.SimpleNamespace(value=0.0)
            self.detect_process = None
            self.start_or_restart()

        def stop(self):
            pass

        def start_or_restart(self):                        # Frigate 0.18 ObjectDetectProcess.start_or_restart
            self.detection_start.value = 0.0
            if self.detector_config.type == "memryx":
                self.detect_process = AsyncDetectorRunner(f"frigate.detector:{self.name}", None, None, None, None,
                                                          None, self.detector_config, None)
            else:
                self.detect_process = DetectorRunner(f"frigate.detector:{self.name}", None, None, None, None, None,
                                                     self.detector_config, None)
            self.detect_process.start()

    base.DetectorRunner, base.AsyncDetectorRunner, base.ObjectDetectProcess = (
        DetectorRunner, AsyncDetectorRunner, ObjectDetectProcess)
    od = types.ModuleType("frigate.object_detection")
    od.base = base
    sys.modules["frigate.object_detection"] = od
    sys.modules["frigate.object_detection.base"] = base
    return base


def load_plugin():
    spec = importlib.util.spec_from_file_location("gatecore_plugin", os.path.join(ROOT, "host", "frigate-plugin",
                                                                                  "gatecore.py"))
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)
    return plugin


class RealOpener:
    """GateCore.open() on a real device; links[-1] is the open serial port, sessions[-1] its GateCore."""

    def __init__(self, GateCore, port):
        self.GateCore, self.port, self.links, self.sessions = GateCore, port, [], []

    def open(self, port=None):
        gc = self.GateCore.open(None if self.port == "auto" else self.port)
        self.links.append(gc.port)
        self.sessions.append(gc)
        return gc

    def cut(self, raw=False):
        """Lose the link under the plugin: close the port from this (foreign) thread, as an unplug would end it,
        between two writes. raw=True closes it even under a write blocked in the kernel; Linux then finishes that
        write into the tty after the close, which no unplug does (round 2 suspect, tests/diag_linklost.py)."""
        if raw:
            self.links[-1].close()
        else:
            with self.sessions[-1]._wlock:
                self.links[-1].close()


class FakeOpener:
    """Stands in for GateCore.open(): a fresh simulated device per (re)connect."""

    def __init__(self, GateCore, **link_kw):
        self.GateCore, self.link_kw, self.links = GateCore, link_kw, []

    def open(self, port=None):
        link = FakeLink(**self.link_kw)
        self.links.append(link)
        gc = self.GateCore(link)
        gc.ping()
        return gc

    def cut(self, raw=False):
        self.links[-1].close()


def run_cameras(det, pipelined, secs, on_tick=None, refs=None):
    """Frigate in miniature. Per camera a list of (detected, latency_s, own_result) or (False, 5.0) on a timeout.
    Simulated device: frames carry a marker the result echoes. Real device (`refs`): each camera sends its own fixed
    image and the result must equal that image's reference result."""
    detection_queue = queue.Queue()
    events = {c: threading.Event() for c in CAMS}
    outputs = {c: None for c in CAMS}
    sent = {c: None for c in CAMS}
    stop = threading.Event()
    stats = {c: [] for c in CAMS}
    counter = iter(range(1, 10 ** 9))
    lock = threading.Lock()
    base = np.random.default_rng(1).integers(0, 255, (1, 320, 320, 3), dtype=np.uint8)
    frames = {}

    def camera(c):
        while not stop.is_set():
            with lock:
                n = next(counter)
            frames[c] = refs[c][0] if refs else mark(base.copy(), n)
            sent[c] = n
            events[c].clear()
            t0 = time.perf_counter()
            detection_queue.put(c)
            t_give_up = time.monotonic() + 5                 # Frigate's check_for_update(timeout=5)
            while not events[c].wait(0.05) and not stop.is_set() and time.monotonic() < t_give_up:
                pass
            if stop.is_set():                                # the runner threads stop first: not a result
                return
            if not events[c].is_set():
                stats[c].append((False, 5.0))
                continue
            dets = outputs[c]
            if refs:
                own = np.allclose(dets, refs[c][1], atol=1e-4)
            else:
                own = marker(dets) == n
            ok = (not dets.any()) or own                      # empty (outage) or this camera's own frame
            stats[c].append((ok and bool(dets.any()), time.perf_counter() - t0, ok))

    def sync_runner():                                       # DetectorRunner.run
        while not stop.is_set():
            try:
                c = detection_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            outputs[c] = det.detect_raw(frames[c])
            events[c].set()

    def detect_worker():                                     # AsyncDetectorRunner._detect_worker
        while not stop.is_set():
            try:
                c = detection_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            det.send_input(c, frames[c])

    def result_worker():                                     # AsyncDetectorRunner._result_worker
        while not stop.is_set():
            c, dets = det.receive_output()
            if c is None:
                continue
            outputs[c] = np.array(dets)
            events[c].set()

    workers = [detect_worker, result_worker] if pipelined else [sync_runner]
    threads = [threading.Thread(target=w, daemon=True) for w in workers]
    threads += [threading.Thread(target=camera, args=(c,), daemon=True) for c in CAMS]
    for t in threads:
        t.start()
    t_end = time.monotonic() + secs
    while time.monotonic() < t_end:
        time.sleep(0.05)
        if on_tick:
            on_tick()
    stop.set()
    for t in threads:
        t.join(timeout=6)
    return stats


def summary(stats, secs):
    rows = [r for c in CAMS for r in stats[c]]
    good = sum(r[0] for r in rows)
    wrong = sum(not r[2] for r in rows if len(r) > 2)
    lat = sorted(r[1] for r in rows if r[0])
    p50 = lat[len(lat) // 2] * 1000 if lat else 0
    return good / secs, p50, wrong, len(rows) - good


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--secs", type=float, default=5)
    ap.add_argument("--port", help="real GateCore (e.g. /dev/gatecore, COM17, auto) instead of the simulated one")
    a = ap.parse_args()
    ModelConfig = install_stubs()
    base = install_base_stub()
    plugin = load_plugin()
    sys.path.insert(0, os.path.join(ROOT, "host", "gatecore-python"))
    from gatecore import GateCore
    ok = True

    def make_opener():
        return RealOpener(GateCore, a.port) if a.port else FakeOpener(GateCore, infer_ms=26, mbps=9)

    refs = None
    if a.port:                                     # one coco128 image per camera + its one-at-a-time result
        from PIL import Image
        gc = make_opener().open()
        imgs = sorted(glob.glob(os.path.join(ROOT, "host", "data", "coco128", "*.jpg")))[:len(CAMS)]
        refs = {}
        for c, path in zip(CAMS, imgs):
            t = np.array(Image.open(path).convert("RGB").resize((320, 320)), dtype=np.uint8)[None]
            refs[c] = (t, gc.detect_raw(t[0], 0.25))
        gc.close()

    # 1. runner patch (applied by model_post_init of a config with inflight > 1)
    original = base.ObjectDetectProcess.start_or_restart
    cfg2 = plugin.GateCoreDetectorConfig(type="gatecore", model=ModelConfig(320, 320))
    cfg1 = plugin.GateCoreDetectorConfig(type="gatecore", model=ModelConfig(320, 320), inflight=1)
    other = types.SimpleNamespace(type="cpu")
    r2 = type(base.ObjectDetectProcess("gatecore", cfg2).detect_process) is base.AsyncDetectorRunner
    r1 = type(base.ObjectDetectProcess("gatecore", cfg1).detect_process) is base.DetectorRunner
    ro = type(base.ObjectDetectProcess("cpu", other).detect_process) is base.DetectorRunner
    base.ObjectDetectProcess.start_or_restart = original           # now a Frigate whose runner signature differs
    plugin._async_patched = False
    saved = base.AsyncDetectorRunner.__init__
    base.AsyncDetectorRunner.__init__ = lambda self, name, queue_, cameras: None
    plugin.GateCoreDetectorConfig(type="gatecore", model=ModelConfig(320, 320))
    rs = base.ObjectDetectProcess.start_or_restart is original
    base.AsyncDetectorRunner.__init__ = saved
    r = r2 and r1 and ro and rs
    print(f"1. runner patch: inflight 2 -> AsyncDetectorRunner {r2}; inflight 1 -> DetectorRunner {r1}; "
          f"other type untouched {ro}; unexpected signature -> not patched {rs}: {r}")
    ok &= r

    # 2. throughput, 3 cameras (fake link 9 MB/s, 26 ms inference)
    res = {}
    for pipelined, cfg in ((False, cfg1), (True, cfg2)):
        opener = make_opener()
        det = make_detector(plugin, cfg, opener)
        stats = run_cameras(det, pipelined, a.secs, refs=refs)
        res[pipelined] = summary(stats, a.secs)
        det.shutdown()
    (f1, p1, w1, b1), (f2, p2, w2, b2) = res[False], res[True]
    gain = 1.1 if a.port else 1.3                  # YOLOv9-T devkit trial 2026-10-06: 25.2 -> 29.6 FPS
    r = f2 > f1 * gain and w1 == w2 == 0 and b1 == b2 == 0
    print(f"2. 3 cameras ({'device ' + a.port if a.port else 'simulated device'}): one at a time {f1:.1f} det/s (p50 {p1:.0f} ms); pipelined {f2:.1f} det/s "
          f"(p50 {p2:.0f} ms); wrong results {w1 + w2}, empty {b1 + b2}: {r}")
    ok &= r

    # 3. link lost mid-run, pipelined
    opener = make_opener()
    det = make_detector(plugin, cfg2, opener)
    t_cut = time.monotonic() + a.secs / 3
    cut = []

    def tick():
        if not cut and time.monotonic() > t_cut:
            opener.cut()
            cut.append(time.monotonic())

    stats = run_cameras(det, True, a.secs, tick, refs=refs)
    rows = [r for c in CAMS for r in stats[c]]
    empty = sum(not r[0] for r in rows)
    wrong = sum(not r[2] for r in rows if len(r) > 2)
    timeouts = sum(len(r) == 2 for r in rows)
    late = [r for c in CAMS for r in stats[c][-5:]]
    resumed = len(opener.links) >= 2 and all(r[0] for r in late)
    r = resumed and wrong == 0 and timeouts == 0 and 1 <= empty <= 10
    print(f"3. link lost: {empty} empty results, reconnects {len(opener.links) - 1}, camera timeouts {timeouts}, "
          f"wrong {wrong}, detections resumed {resumed}; plugin failures {det._failed}: {r}")
    det.shutdown()
    ok &= r

    print("PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


def make_detector(plugin, cfg, opener):
    """GateCoreDetector whose `from gatecore import GateCore` gets the simulated-device opener."""
    saved = sys.modules.get("gatecore")
    sys.modules["gatecore"] = types.SimpleNamespace(GateCore=opener)
    try:
        return plugin.GateCoreDetector(cfg)
    finally:
        sys.modules["gatecore"] = saved


if __name__ == "__main__":
    main()
