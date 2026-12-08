# GateCore quick-start: Frigate on Linux

GateCore is a USB AI accelerator for Frigate. It runs **YOLOv9-T (MIT) at 320×320** on the device and returns finished detections. Expect about **25 detections/s**, enough for 3 cameras at 5 FPS with headroom. It needs no driver, because it shows up as a USB serial port.

**You need:**
- a Linux host with Docker and Frigate **0.18** (other versions are untested);
- a **direct** USB port on the host. Avoid hubs and adapters in the GateCore path: an adapter caused link stalls in testing;
- this repository on the host: `git clone https://github.com/HardCore-Electronics/gatecore ~/gatecore` (the examples use `~/gatecore/host`).

## 1. udev rule (once)

The rule makes the GateCore appear as `/dev/gatecore`, whatever `ttyACM` number it gets. It also keeps ModemManager off the port.

```bash
cd ~/gatecore/host/rig
sudo cp 99-gatecore.rules /etc/udev/rules.d/
sudo udevadm control --reload && sudo udevadm trigger
sudo usermod -aG dialout $USER     # then log out and back in
```

## 2. Plug in and check

Plug the GateCore in and wait about 20 s for it to boot.

```bash
ls -l /dev/gatecore                # -> ttyACMx, group dialout
```

Optional host-side check (about 1 min). It must print `PASS` at about 15 FPS:

```bash
python3 -m venv ~/gc-venv && source ~/gc-venv/bin/activate
pip install -r ~/gatecore/host/requirements.txt -e ~/gatecore/host/gatecore-python
python ~/gatecore/host/examples/benchmark.py --port /dev/gatecore --secs 60
```

## 3. Add GateCore to Frigate's compose file

Add these to the `frigate` service. Paths are relative to the compose file; `host/rig/docker-compose.yml` is a complete example.

```yaml
    devices:
      - /dev/gatecore:/dev/ttyACM0
    environment:
      GATECORE_SDK_PATH: /opt/gatecore-sdk
    volumes:
      - ~/gatecore/host/frigate-plugin/gatecore.py:/opt/frigate/frigate/detectors/plugins/gatecore.py:ro
      - ~/gatecore/host/gatecore-python:/opt/gatecore-sdk:ro
```

## 4. Frigate config

In Frigate's `config.yml`, replace any existing `detectors:` and `model:` sections:

```yaml
detectors:
  gatecore:
    type: gatecore
    device: /dev/ttyACM0     # the path inside the container
    inflight: 2              # 2 = pipelined (about +20 % throughput); 1 = one request at a time

model:                       # must match the model on the device
  width: 320
  height: 320
  input_tensor: nhwc
  input_pixel_format: rgb
  input_dtype: int
  model_type: yolo-generic
  labelmap_path: /labelmap/coco-80.txt   # required: Frigate's default labelmap is a different 91-class map
```

Set `detect: fps: 5` per camera.

## 5. Start and verify

```bash
docker compose up -d
docker compose logs frigate | grep -E "GateCore connected|pipelined"
```

You should see both lines:
- `GateCore connected: fw 0.2.3-v1, model gatecore_yolov9t_320_v1.kmodel …`
- `GateCore pipelined: 2 requests in flight`

Then, in the Frigate UI, open **System → General**:
- The detector `gatecore` should be listed.
- Judge throughput by **detection FPS**, not inference speed. With `inflight: 2`, Frigate's inference speed includes queueing and reads ~80–100 ms. That is normal.

## Known limits (alpha)

- **One model:** YOLOv9-T @ 320 only (COCO 80 classes).
- **Pipelining** works by patching how Frigate 0.18 picks its detector runner. After a Frigate upgrade, check the log for the `pipelined` line. If it reads "cannot enable pipelining", the plugin runs one request at a time, which still works at about 21 det/s.
- **Pipelined results:** about 1 frame in 400 gets a result slightly different from the same frame sent alone (scores or boxes off by a few percent). Tracking absorbs it. `inflight: 1` is exact.
- **Replugging:** if the GateCore comes back on a different `ttyACM` number, restart the Frigate container (`docker compose restart frigate`). A device reboot on the same port recovers by itself.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `/dev/gatecore` missing | `lsusb \| grep 29f1`. If nothing, check the cable and port, wait for boot, and re-check the udev rule |
| `ValueError: GateCore not available` | The `devices:` line is missing, or the device isn't booted. Run the step 2 check on the host |
| Unknown detector type `gatecore` | The plugin volume mount is missing or its path is wrong |
| No detections, or wrong labels | `labelmap_path: /labelmap/coco-80.txt`; look for "GateCore detect failed" in the log |
| Detection FPS below ~20 | Hub or adapter in the path; move to a direct port. Check the log for "GateCore detect failed" or "reconnect" lines |

More detail: `frigate-plugin/README.md` (plugin), `gatecore-python/README.md` (Python SDK), `rig/docker-compose.yml` (complete compose example). Questions and reports: GitHub Discussions and Issues.
