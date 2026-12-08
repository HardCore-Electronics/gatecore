# Known limits

GateCore is a prototype. These are the limits we know about; tell us about others in [Issues](https://github.com/HardCore-Electronics/gatecore/issues).

| Limit | Details | Workaround |
|---|---|---|
| **Tested Frigate version: 0.18.0** | Pipelining patches how Frigate 0.18 picks its detector runner. A different Frigate version may need a plugin update | Pin the image (`frigate:0.18.0` in the compose example). After an upgrade, check the log for the `pipelined` line |
| **Tested hosts** | x86 Linux with Docker. Raspberry Pi 5, Home Assistant OS and VM passthrough are next | Reports from other hosts are very welcome |
| **One model** | YOLOv9-T at 320 × 320, COCO 80 classes | Other models are on the roadmap |
| **Pipelined results** | About 1 frame in 400 gets a result slightly different from the same frame sent alone (scores or boxes off by a few percent, occasionally a box near the threshold). Frigate's tracking absorbs it | `inflight: 1` is exact, at about 21 det/s instead of 25 |
| **Throughput ceiling ≈ 25 det/s** | Set by the USB serial link. Enough for 3 cameras at 5 FPS with headroom | Fewer FPS per camera for more cameras |
| **Hubs and adapters** | An adapter in the GateCore path caused link stalls in testing | Use a direct USB port on the host |
| **Replug on a new port number** | If GateCore comes back as a different `ttyACM` device, Frigate keeps the old one | Use the udev rule (`/dev/gatecore`) and restart the Frigate container |
| **No radio** | The selling version has no WiFi | — |
