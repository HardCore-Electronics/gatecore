# frigate-gatecore: Frigate detector plugin for GateCore

`gatecore.py` is a Frigate `DetectionApi` plugin (detector type `gatecore`). Frigate's 320×320 uint8 NHWC frame goes unchanged to the device over USB; the device runs YOLOv9-T, decode and NMS and returns Frigate's (20, 6) detection array. Host cost per frame: one 307 KB write and one 504 B read.

Setup step by step: [quick start](https://gatecore.seenano.nl/quickstart/).

**Install (Docker):** see [`../rig/docker-compose.yml`](https://github.com/HardCore-Electronics/gatecore/blob/main/host/rig/docker-compose.yml).
- Mount `gatecore.py` into `/opt/frigate/frigate/detectors/plugins/`.
- Mount the SDK (`host/gatecore-python`) and set `GATECORE_SDK_PATH`.
- Pass the device (`/dev/gatecore` with the udev rule, or `/dev/ttyACMx`) into the container.

**Config:** see [`../rig/frigate-config/config.yml`](https://github.com/HardCore-Electronics/gatecore/blob/main/host/rig/frigate-config/config.yml).
- Model: 320 × 320, `nhwc`, `rgb`, `int`, `yolo-generic`.
- **`labelmap_path: /labelmap/coco-80.txt`**: Frigate's default labelmap is a 91-class map and would mislabel classes.
- `inflight: 2` (default) pipelines two requests on the device; `inflight: 1` sends one at a time.

**Behaviour:**
- At startup the plugin checks that the device's model input matches `model.width/height`.
- Each request is CRC-checked with one retry (SDK). If a request still fails, that frame gets no detections, the plugin reconnects with backoff (1 s → 30 s) and logs it.

**Pipelining (`inflight: 2`):**
- Frigate 0.18 normally calls a detector one frame at a time. Its two-thread `AsyncDetectorRunner` is selected only for the `memryx` detector type. The plugin extends that choice to `gatecore` when Frigate loads the config, after checking `AsyncDetectorRunner`'s signature. If Frigate's internals differ, it logs "cannot enable pipelining in this Frigate version" and runs one request at a time (≈ 21 det/s).
- Every frame gets exactly one result (empty on failure), so Frigate's timing stays paired.
- Frigate's "inference speed" then includes queueing and reads ≈ 80–100 ms. Judge throughput by detection FPS.
- Measured in Frigate 0.18.0: 21.1 → 25.5 det/s (+20 %), no errors.
- **Known issue:** pipelined, about 1 frame in 400 gets a result slightly different from the same frame sent alone (scores or boxes off by a few percent, occasionally a box near the threshold). Tracking over many frames absorbs it. `inflight: 1` is exact.
- The runner patch is a stopgap; the upstream fix to propose is to select `AsyncDetectorRunner` for any detector that implements `send_input`.

**Tests (no Frigate needed):**
- `tests/test_plugin_harness.py`: the plugin against a real device with Frigate stubbed.
- `tests/test_async_harness.py`: no hardware; a simulated device (`../tests/fake_device.py`) and Frigate's two runners in miniature with 3 cameras.
