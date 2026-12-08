# gatecore-daemon

The service that runs on the GateCore device. It reads requests in the GC01 protocol from the USB serial gadget (`/dev/ttyGS0`), runs preprocessing (AI2D), the model on the KPU and YOLO decode/NMS, and returns Frigate's (20, 6) detection array.

| File | What |
|---|---|
| `src/gc01.*` | Framing and integrity: magic scan, header CRC, length bounds, payload deadline, payload CRC computed while the payload arrives, link counters |
| `src/infer.*` | nncase 2.11 runtime: model loaded once, AI2D RGB → NCHW, KPU, multi-scale head decode, class-aware NMS (IoU 0.45), top 20 |
| `src/main.cpp` | Threads, commands (DETECT, PING, DEVICE_INFO), watchdog, heartbeat, status LED |
| `build.sh` | Cross-compile with the K230 Linux SDK toolchain (static nncase runtime) → `build/gatecore-daemon` |
| `test/host_test.sh` | x86 regression test: the daemon with a stub engine (`test/stub_infer.cpp`) over a pty pair, driven by the host SDK |

**Threads:**

| Thread | Does |
|---|---|
| `gc-rx` | Reads the port, frames and CRC-checks each request and queues it. It keeps reading while the KPU runs, so a pipelining host's next request is already verified when the current one is answered |
| `gc-worker` | Serves the queue strictly in arrival order. The only writer to the port and the only nncase user |
| `gc-wdog` | Stall watchdog per stage, a heartbeat line on the console, and the status LED |

- Up to `--inflight` requests (default 2) wait between the threads; DEVICE_INFO reports `max_inflight`. A full queue back-pressures the host through USB flow control.
- Replies use a 1 s no-progress timeout: if the host stops reading, the reply is dropped and counted (`tx_drops`).
- An inference exception answers `INFERENCE_FAILED` instead of ending the process. The boot service restarts the daemon if it exits.

**Status LED** (needs the `gc_led` module, `../drivers/gc_led/`): dim green idle, green blink while detecting, red for 5 s after an error and while the worker is stalled. `--no-led` leaves the LED alone.

**Usage:**

```
gatecore-daemon --model <kmodel> [--dev /dev/ttyGS0] [--nms 0.45] [--stats 500] [--inflight 2]
                [--heartbeat 60] [--stall-ms 2000] [--no-kmsg] [--no-led] [--verbose]
```

Started at boot by `/etc/init.d/S95gatecore_daemon` (`../config/`).

**Build:** in a Linux shell with the [K230 Linux SDK](https://github.com/kendryte/k230_linux_sdk) built for `BPI-CanMV-K230D-Zero_defconfig` in `~/k230_linux_sdk` (nncase 2.11 runtime in its sysroot): `./build.sh`. The version string comes from `GATECORE_VERSION` (default in `build.sh`).
