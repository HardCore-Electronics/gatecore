# GateCore

**The open USB AI detector for Frigate.** Plug it into any Linux box (Raspberry Pi, mini PC, NAS, a VM with USB passthrough) and it runs object detection for your cameras. It draws about 1 W and needs no driver.

Website and docs: **https://gatecore.seenano.nl**

<p align="center"><img src="docs/assets/img/gatecore-cnc-hero.webp" alt="GateCore in its CNC aluminium case (3D render)" width="640"></p>

> **Status: prototype.** GateCore V1.0 rev A boards run real Frigate today; rev B (the version to be sold) is in progress. Everything below is measured. Feedback, questions and bug reports are welcome in [Discussions](../../discussions) and [Issues](../../issues).

## What it does

![How GateCore works with Frigate](docs/assets/gatecore-flow.svg)

GateCore is a small USB device built around the Kendryte K230D RISC-V chip and its neural accelerator (KPU). Frigate hands it each 320×320 frame over USB; GateCore runs the detector model on the device and sends back finished detections. The host does no inference work.

| | Measured (rev A board, or the devkit with the same chip and software) |
|---|---|
| Model | YOLOv9-T (MIT licence), 320×320, COCO 80 classes; mAP50-95 0.365 on coco128 (a 128-image COCO subset) |
| Throughput in Frigate 0.18 | ≈ 21 detections/s one request at a time, ≈ 25 det/s pipelined: 3 cameras at 5 FPS with headroom |
| Latency | ≈ 48 ms per frame, host to host |
| Power (from USB) | 0.80 W idle, 1.01 W at 15 FPS, 1.10 W flat out |
| Endurance | 24 h on 3 real cameras: 0 detector errors, no reboot, flat memory |
| Host side | USB CDC-ACM serial port: no kernel driver, works in Docker and VMs |

<p align="center"><img src="docs/assets/img/gatecore-revA-top.webp" alt="GateCore V1.0 rev A prototype board" width="560"><br><em>Rev A prototype board (photo). The CNC aluminium case above is in progress (3D render).</em></p>

## Quick start (Frigate on Linux)

```bash
git clone https://github.com/HardCore-Electronics/gatecore ~/gatecore
```

Then follow [`host/QUICKSTART.md`](host/QUICKSTART.md): a udev rule, two lines in your compose file and a detector block in Frigate's config.

## What's in this repo

| Path | What | Licence |
|---|---|---|
| [`host/gatecore-python/`](host/gatecore-python/) | Python SDK: `GateCore.open()`, `detect_raw()`, pipelining | Apache-2.0 |
| [`host/frigate-plugin/`](host/frigate-plugin/) | Frigate detector plugin (`type: gatecore`) | Apache-2.0 |
| [`host/examples/`](host/examples/), [`host/rig/`](host/rig/) | Benchmark, udev rule, Docker Compose and Frigate config examples | Apache-2.0 |
| [`firmware/device-daemon/`](firmware/device-daemon/) | The on-device service: USB protocol → preprocessing → KPU → decode/NMS | Apache-2.0 |
| [`firmware/drivers/gc_led/`](firmware/drivers/gc_led/) | Linux kernel module for the status LED | GPL-2.0 |
| [`firmware/config/`](firmware/config/), [`firmware/board/`](firmware/board/), [`firmware/scripts/`](firmware/scripts/) | Boot services, board device tree, SD image build | Apache-2.0 (device trees: see file headers) |

Firmware images, the model file and SDK releases are published under [Releases](../../releases).

## Status LED

| LED | Meaning |
|---|---|
| off | powering up (first boot of a fresh card: about 30 s) |
| dim blue | Linux up, detector starting |
| dim green | ready |
| green blink | running detections |
| red | error (held 5 s), or the detector service is restarting |

## Licence

Software in this repository is licensed under the [Apache License 2.0](LICENSE), except the `gc_led` kernel module, which is GPL-2.0 ([`firmware/drivers/gc_led/LICENSE`](firmware/drivers/gc_led/LICENSE)). See [`NOTICE`](NOTICE) for third-party components.

GateCore is made by **HardCore Electronics**, a product line of **SeeNano Technology B.V.** (the Netherlands).
