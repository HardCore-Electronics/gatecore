# Specs & benchmarks

Measured on GateCore V1.0 rev A and on the CanMV K230D Zero devkit (same chip and software). Each number gives its setup. We quote detections per second, latency and watts, never TOPS.

## Hardware

| | |
|---|---|
| Chip | Kendryte K230D (Canaan): RISC-V C908 core at 1.6 GHz running Linux 6.6, KPU neural accelerator, 128 MB LPDDR4 in package |
| Host interface | USB 2.0 high speed, USB-C. Appears as a USB serial (CDC-ACM) port: no driver on Linux, Windows or macOS |
| Power | From USB (5 V). No radio |
| Storage | microSD card inside the case, holds the firmware and the model |
| Status | One RGB LED (see [Status LED](docs/led.md)) |
| Board | 65 × 30 mm |
| Enclosure | CNC-machined aluminium in progress (≈ 69.5 × 34 × 11.4 mm); the case is also the heatsink |

<div class="grid" markdown>

![Rev A board, top](assets/img/gatecore-revA-top.webp)

![Rev A board, bottom with the microSD slot](assets/img/gatecore-revA-bottom.webp)

</div>

*Rev A prototype, top and bottom (photos). The camera connector and the WiFi parts on rev A are not on the version to be sold.*

<figure markdown>
![Exploded view: lid, board, base](assets/img/gatecore-cnc-exploded.webp){ width="560" }
<figcaption>The case in progress (3D render): a pedestal under the lid presses a thermal pad onto the chip, so the aluminium case works as the heatsink.</figcaption>
</figure>

## Model

| | |
|---|---|
| Detector | YOLOv9-T, MIT licence (MultimediaTechLab/YOLO), compiled for the KPU with nncase 2.11 |
| Input | 320 × 320 RGB, COCO 80 classes |
| Accuracy | mAP50-95 0.365, mAP50 0.50 on coco128 (a 128-image COCO subset), after compiling for the KPU |
| KPU time | 26 ms per frame |

## Throughput and latency

| Test | Result | Setup |
|---|---|---|
| Frigate 0.18, one request at a time | 21.5 det/s, detector 46.5 ms | Linux laptop, devkit, replay clips |
| Frigate 0.18, pipelined (`inflight: 2`) | 25.4 det/s (+20 %), no errors | same, A/B 10 min each; the same ceiling on the rev A board |
| End to end, host to host | p50 47.5 ms, p95 48.7 ms | rev A board, 38 reference images, all results correct |
| Benchmark, flat out | ≈ 20.5 FPS one in flight, 0 errors | rev A board, Windows host, `host/examples/benchmark.py` |

3 cameras at 5 FPS need 15 det/s. GateCore's pipelined ceiling is about 25 det/s, so a busier scene or a fourth camera at lower FPS still fits. Above about 25 det/s, Frigate starts skipping frames.

## Power and thermal

| | Measured at the USB port (rev A) |
|---|---|
| Idle | 0.80 W |
| 15 FPS (3 cameras × 5 FPS) | 1.01 W |
| Flat out | 1.10 W |
| 1 h in a closed printed case, 15 FPS, 24.8 °C room | chip 59 °C, case top 45 °C |

## Endurance

| Test | Result |
|---|---|
| 24 h, rev A board, 3 real WiFi cameras in Frigate | 0 detector errors, link error counters 0, device memory flat, no reboot |
| 24 h, devkit, Frigate pipelined | 2.17 million inferences, 23–25.7 det/s, 0 failures |
| Replug | 10 of 10 recovered |

## Tested hosts

Frigate 0.18.0 in Docker on Ubuntu 24.04 (x86 laptop, Intel iGPU for video decode). Raspberry Pi 5 and Home Assistant OS are next; see [Known limits](docs/limits.md).
