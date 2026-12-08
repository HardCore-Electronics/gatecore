# How it works

![How GateCore works with Frigate](../assets/gatecore-flow.svg)

## On the host

- **Frigate** calls the GateCore detector plugin (`type: gatecore`) with each 320 × 320 frame.
- The **plugin** passes the frame unchanged to the **Python SDK**, which sends it to the device and returns Frigate's (20, 6) detection array: class, score and box for up to 20 objects.
- The device is a **USB serial port** (`/dev/ttyACM0`, or `/dev/gatecore` with the udev rule). No kernel driver, so it works inside Docker and in VMs with USB passthrough.

## Over USB: the GC01 protocol

Each request and reply is a frame with a 24-byte header: magic, version, command, sequence number, payload length and type, and a CRC32 over the header. The payload has its own CRC32. Commands: `DETECT` (a raw 320 × 320 × 3 frame, 307 KB), `PING`, `DEVICE_INFO`.

Why the checks: a USB serial link can, rarely, drop a whole 512-byte packet (we measured about 1 in 100,000 packets). With sequence numbers, CRCs and a magic-word resync, a damaged request is detected and retried once instead of producing a wrong result. The SDK counts retries, timeouts and CRC errors (`gc.stats`).

Pipelining: the host may send the next frame while the device is still working on the current one (`inflight: 2`). The device verifies the next request during inference, which raises throughput by about 20 %.

## On the device

GateCore runs Linux on the K230D's RISC-V core. One service, `gatecore-daemon`, does all the work:

| Thread | Does |
|---|---|
| receive | reads and checks requests, keeps reading while the KPU runs |
| worker | preprocessing (AI2D hardware), the network on the KPU, YOLO decode and NMS, the reply |
| watchdog | stall detection, a heartbeat on the console, the [status LED](led.md) |

![Software overview, host and device](../assets/how-it-works.svg)

The model is loaded once at boot. A frame takes about 26 ms on the KPU; with the USB transfer and the host side, about 48 ms host to host.

## Boot

The microSD card holds the boot loader, Linux and the model. GateCore is ready about 10 s after power-on (the first boot of a fresh card takes about 30 s while it expands the file system). The LED shows dim blue when Linux is up and dim green when the detector is ready.
