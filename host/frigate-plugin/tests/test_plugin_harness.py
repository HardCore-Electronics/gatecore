"""Exercise the Frigate plugin against a real GateCore without Frigate: minimal stand-ins for frigate.detectors.*
and pydantic, then the plugin's own code path (construct, detect_raw, failure + reconnect).

    python host/frigate-plugin/tests/test_plugin_harness.py [--frames 64]

Not a substitute for running inside Frigate: config validation and Frigate's process model are only tested there.
"""
import argparse
import glob
import importlib.util
import os
import sys
import time
import types

import numpy as np
from PIL import Image

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
os.environ["GATECORE_SDK_PATH"] = os.path.join(ROOT, "host", "gatecore-python")


def install_stubs():
    pyd = types.ModuleType("pydantic")
    pyd.ConfigDict = lambda **k: dict(k)
    pyd.Field = lambda default=None, **k: default
    sys.modules.setdefault("pydantic", pyd)

    class ModelTypeEnum:
        yologeneric = "yolo-generic"
        ssd = "ssd"

    class ModelConfig:
        def __init__(self, width=320, height=320):
            self.width, self.height = width, height

    class BaseDetectorConfig:
        def __init__(self, **kw):
            for k, v in type(self).__dict__.items():          # class-level defaults (Field() stub returns them)
                if not k.startswith("_") and not callable(v) and not isinstance(v, (classmethod, staticmethod)):
                    setattr(self, k, v)
            for k, v in kw.items():
                setattr(self, k, v)
            self.model_post_init(None)                         # pydantic calls it after validation

        def model_post_init(self, context, /):
            pass

    class DetectionApi:                                        # what Frigate's base __init__ does (dev branch)
        def __init__(self, detector_config):
            self.thresh = 0.4
            self.h = detector_config.model.height
            self.w = detector_config.model.width

    for name in ("frigate", "frigate.detectors"):
        sys.modules[name] = types.ModuleType(name)
    da = types.ModuleType("frigate.detectors.detection_api"); da.DetectionApi = DetectionApi
    dc = types.ModuleType("frigate.detectors.detector_config")
    dc.BaseDetectorConfig, dc.ModelTypeEnum = BaseDetectorConfig, ModelTypeEnum
    sys.modules["frigate.detectors.detection_api"] = da
    sys.modules["frigate.detectors.detector_config"] = dc
    return ModelConfig


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--frames", type=int, default=64); a = ap.parse_args()
    ModelConfig = install_stubs()
    spec = importlib.util.spec_from_file_location("gatecore_plugin", os.path.join(ROOT, "host", "frigate-plugin", "gatecore.py"))
    plugin = importlib.util.module_from_spec(spec); spec.loader.exec_module(plugin)

    cfg = plugin.GateCoreDetectorConfig(type="gatecore", model=ModelConfig(320, 320))
    det = plugin.GateCoreDetector(cfg)
    ok = True
    print(f"1. constructed: type_key={det.type_key} device={cfg.device} threshold={det.threshold}")

    imgs = sorted(glob.glob(os.path.join(ROOT, "host", "data", "coco128", "*.jpg")))[: a.frames]
    tensors = [np.array(Image.open(p).convert("RGB").resize((320, 320)), dtype=np.uint8)[None] for p in imgs]  # (1,320,320,3) as Frigate
    lat, n_det = [], 0
    for t in tensors:
        s = time.perf_counter(); r = det.detect_raw(t); lat.append((time.perf_counter() - s) * 1000)
        if r.shape != (20, 6) or r.dtype != np.float32:
            print("   BAD shape/dtype", r.shape, r.dtype); ok = False; break
        valid = r[r[:, 1] > 0]
        if len(valid) and (valid[:, 2:].min() < 0 or valid[:, 2:].max() > 1 or (valid[:, 0] >= 80).any()):
            print("   BAD values", valid[:3]); ok = False
        n_det += len(valid)
    lat.sort()
    print(f"2. detect_raw x{len(tensors)}: (20,6) float32, {n_det} detections, coords in [0,1]; "
          f"p50 {lat[len(lat) // 2]:.1f} ms p95 {lat[int(len(lat) * 0.95)]:.1f} ms")

    direct = det.gc.detect_raw(tensors[0][0], det.threshold)       # same request straight through the SDK
    same = np.allclose(det.detect_raw(tensors[0]), direct)
    print(f"3. plugin result == SDK result: {same}"); ok &= same

    det.gc.port.close()                                              # simulate the device going away mid-stream
    r1 = det.detect_raw(tensors[1])
    empty = not r1.any()
    r2 = det.detect_raw(tensors[1])
    back = det.gc is not None and r2.shape == (20, 6) and r2[:, 1].max() > 0
    print(f"4. failure -> empty result: {empty}; next call reconnected and detected: {back}"); ok &= empty and back
    print("PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
