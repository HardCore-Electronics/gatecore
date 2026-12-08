"""Frigate detector plugin for the GateCore USB AI accelerator (Kendryte K230D, YOLOv9-T (MIT) @ 320 on the device).

Install: mount this file into Frigate's container as /opt/frigate/frigate/detectors/plugins/gatecore.py and make the
GateCore SDK importable (pip install gatecore, or mount host/gatecore-python and set GATECORE_SDK_PATH to it).

config.yml:
    detectors:
      gatecore:
        type: gatecore
        device: auto                 # or /dev/ttyACM0 (pass the device into the container)
    model:
      width: 320
      height: 320
      input_tensor: nhwc
      input_pixel_format: rgb
      input_dtype: int
      model_type: yolo-generic
      labelmap_path: /labelmap/coco-80.txt   # COCO-80 class ids (not Frigate's default 91-class SSD map)

The device runs the whole model + YOLOv8 decode + NMS and returns Frigate's (20, 6) array
[class_id, score, ymin, xmin, ymax, xmax] (normalised), so detect_raw only transports the tensor
(GC01 v0.3 over USB CDC-ACM; CRC32 + one retry per request; architecture/USB_PROTOCOL.md).
If the device fails, the frame gets an empty result (no detections) and the plugin reconnects with backoff:
Frigate keeps running and the outage shows in the log.

Pipelining (`inflight: 2`, the default): Frigate 0.18 runs a detector through its two-thread AsyncDetectorRunner
(send_input / receive_output) only for type "memryx" (frigate/object_detection/base.py,
ObjectDetectProcess.start_or_restart). _enable_async_runner() extends that choice to "gatecore" when the config is
loaded, so two requests are on the device at once. If Frigate's internals don't match, it logs a warning and the
plugin runs one request at a time through detect_raw, as with `inflight: 1`.
"""
import inspect
import logging
import os
import queue
import sys
import time
from typing import ClassVar, Literal

import numpy as np
from pydantic import ConfigDict, Field

from frigate.detectors.detection_api import DetectionApi
from frigate.detectors.detector_config import BaseDetectorConfig, ModelTypeEnum

if os.environ.get("GATECORE_SDK_PATH"):
    sys.path.insert(0, os.environ["GATECORE_SDK_PATH"])

logger = logging.getLogger(__name__)

DETECTOR_KEY = "gatecore"
EMPTY = np.zeros((20, 6), np.float32)


class GateCoreDetectorConfig(BaseDetectorConfig):
    """GateCore USB AI accelerator (Kendryte K230D). Runs YOLOv9-T (MIT, default since 2026-10-06) on the device and returns final detections."""

    model_config = ConfigDict(title="GateCore")

    device_spec_field: ClassVar[str] = "device"
    device_spec_type: ClassVar[type] = str

    type: Literal[DETECTOR_KEY]
    device: str = Field(
        default="auto",
        title="GateCore device",
        description="Serial device of the GateCore (e.g. /dev/ttyACM0), or 'auto' to find it by USB VID.",
    )
    threshold: float = Field(
        default=0.25,
        ge=0.01,
        le=0.99,
        title="Device score threshold",
        description="Minimum score the device returns; Frigate applies its own min_score/threshold on top.",
    )
    inflight: int = Field(
        default=2,
        ge=1,
        le=4,
        title="Requests in flight",
        description="2 pipelines requests on the device (daemon v1 and later); 1 sends one at a time.",
    )

    def model_post_init(self, context, /):
        super().model_post_init(context)
        if self.inflight > 1:
            _enable_async_runner()


_RUNNER_ARGS = ["self", "name", "detection_queue", "cameras", "avg_speed", "start_time", "config", "detector_config",
                "stop_event"]
_async_patched = False


def _enable_async_runner():
    """Make Frigate run 'gatecore' detectors with inflight > 1 through AsyncDetectorRunner. Called while the config
    is validated, in Frigate's main process, after all of Frigate is imported (importing object_detection.base when
    this plugin loads would be circular). Idempotent."""
    global _async_patched
    if _async_patched:
        return
    _async_patched = True
    try:
        from frigate.object_detection import base
        process_cls, runner = base.ObjectDetectProcess, base.AsyncDetectorRunner
        args = list(inspect.signature(runner.__init__).parameters)
        if args != _RUNNER_ARGS:
            raise TypeError(f"AsyncDetectorRunner arguments are {args}")
    except Exception as e:  # noqa: BLE001
        logger.warning("GateCore: cannot enable pipelining in this Frigate version (%s); one request at a time", e)
        return
    original = process_cls.start_or_restart

    def start_or_restart(self):
        cfg = self.detector_config
        if cfg.type != DETECTOR_KEY or getattr(cfg, "inflight", 1) <= 1:
            return original(self)
        # same as Frigate's own memryx branch
        self.detection_start.value = 0.0
        if self.detect_process is not None and self.detect_process.is_alive():
            self.stop()
        self.detect_process = runner(
            f"frigate.detector:{self.name}", self.detection_queue, self.cameras, self.avg_inference_speed,
            self.detection_start, self.config, cfg, self.stop_event,
        )
        self.detect_process.start()

    process_cls.start_or_restart = start_or_restart


class GateCoreDetector(DetectionApi):
    type_key = DETECTOR_KEY
    supported_models = [ModelTypeEnum.yologeneric, ModelTypeEnum.ssd]

    def __init__(self, detector_config: GateCoreDetectorConfig):
        super().__init__(detector_config)
        from gatecore import GateCore  # the SDK; imported here so a missing SDK fails with a clear message

        self._GateCore = GateCore
        self.port = None if detector_config.device in ("", "auto") else detector_config.device
        self.threshold = detector_config.threshold
        self.inflight = getattr(detector_config, "inflight", 1)
        self.width = detector_config.model.width
        self.height = detector_config.model.height
        self.gc = None
        self._retry_at = 0.0
        self._backoff = 1.0
        self._failed = 0
        self._results = queue.Queue()      # pipelined path: (connection_id, dets) for receive_output
        self._async = False                # set by the first send_input (Frigate's AsyncDetectorRunner)
        self._stop_event = None
        self._connect(raise_on_error=True)

    def _connect(self, raise_on_error=False):
        try:
            self.gc = self._GateCore.open(self.port)
            info = self.gc.device_info()
            shape = info.get("input_shape", [1, self.height, self.width, 3])
            if shape[1] != self.height or shape[2] != self.width:
                logger.error(
                    "GateCore model input is %dx%d but Frigate's model config is %dx%d: set model.width/height to match",
                    shape[2], shape[1], self.width, self.height,
                )
            logger.info(
                "GateCore connected: fw %s, model %s, %s, %.1f C",
                info.get("firmware_version"), info.get("active_model"), info.get("protocol"), info.get("temperature_c", -1),
            )
            if self._async:
                self._start_async()
            self._backoff = 1.0
            return True
        except Exception as e:  # noqa: BLE001
            if self.gc is not None:
                try:
                    self.gc.close()
                except Exception:  # noqa: BLE001
                    pass
            self.gc = None
            self._retry_at = time.monotonic() + self._backoff
            self._backoff = min(self._backoff * 2, 30.0)
            if raise_on_error:
                raise ValueError(
                    f"GateCore not available ({e}). Check the USB connection, that the serial device is passed into the "
                    "container, and that the gatecore SDK is importable."
                ) from e
            logger.warning("GateCore reconnect failed (%s); next try in %.0f s", e, self._backoff)
            return False

    def _drop(self, e):
        self._failed += 1
        logger.warning("GateCore detect failed (%s); %d failures so far, reconnecting", e, self._failed)
        try:
            self.gc.close()
        except Exception:  # noqa: BLE001
            pass
        self.gc = None
        self._retry_at = time.monotonic()

    # -- one request at a time (Frigate's DetectorRunner) ----------------------------------------------------------
    def detect_raw(self, tensor_input):
        if self.gc is None:
            if time.monotonic() < self._retry_at or not self._connect():
                return EMPTY
        try:
            return self.gc.detect_raw(tensor_input, self.threshold)
        except Exception as e:  # noqa: BLE001  (device unplugged, timeout after retry, protocol error)
            self._drop(e)
            return EMPTY

    # -- pipelined (Frigate's AsyncDetectorRunner: one thread sends, one receives) ---------------------------------
    # Every send_input produces exactly one receive_output result, so Frigate's per-request timing stays paired.
    def _start_async(self):
        self.gc.start_async(self._results, self.inflight, self.threshold)
        logger.info("GateCore pipelined: %d requests in flight", self.gc.async_inflight)

    def send_input(self, connection_id, tensor_input):
        if not self._async:
            self._async = True
            if self.gc is not None:
                try:
                    self._start_async()
                except Exception as e:  # noqa: BLE001
                    self._drop(e)
        if self.gc is not None and self.gc.async_error is not None:
            self._drop(self.gc.async_error)
        if self.gc is None and (time.monotonic() < self._retry_at or not self._connect()):
            self._results.put((connection_id, EMPTY))
            return
        try:
            self.gc.submit(tensor_input, connection_id, timeout=5)
        except Exception as e:  # noqa: BLE001  (session stopped: no result follows from the SDK)
            self._drop(e)
            self._results.put((connection_id, EMPTY))

    def receive_output(self):
        try:
            connection_id, dets = self._results.get(timeout=1.0)
        except queue.Empty:
            return None, None                  # lets Frigate's result thread check its stop event
        if dets is None:                       # failed after its retry, or the link went down
            self._failed += 1
            logger.warning("GateCore detect failed for %s; %d failures so far", connection_id, self._failed)
            dets = EMPTY
        return connection_id, dets

    def set_stop_event(self, stop_event):
        self._stop_event = stop_event

    def shutdown(self):
        if self.gc is not None:
            try:
                self.gc.close()
            except Exception:  # noqa: BLE001
                pass
            self.gc = None

    def __del__(self):
        if getattr(self, "gc", None) is not None:
            try:
                self.gc.close()
            except Exception:  # noqa: BLE001
                pass
