# gatecore (Python SDK, alpha)

Host SDK for the GateCore USB AI accelerator. It talks GC01 v0.3 (protocol docs: https://gatecore.seenano.nl) over the USB CDC-ACM port, so no driver is needed on Linux, Windows or macOS.

```
pip install -e host/gatecore-python            # numpy; pyserial on Windows/macOS
pip install -e "host/gatecore-python[serial]"  # also pyserial on Linux (optional)
```

```python
import numpy as np
from gatecore import GateCore

gc = GateCore.open()                  # first port with VID 0x29F1, or GateCore.open("/dev/ttyACM0")
print(gc.device_info())               # firmware, model, input shape, temperature, counters
dets = gc.detect_raw(img_u8)          # img: (320, 320, 3) uint8 RGB
# dets: (20, 6) float32 rows [class_id, score, ymin, xmin, ymax, xmax], coordinates 0..1; empty rows are zero
gc.close()
```

| Item | Behaviour |
|---|---|
| Discovery | pyserial port list, or `/sys/class/tty/ttyACM*` when pyserial is absent |
| Integrity | CRC32 on header and payload, sequence numbers, resync on magic |
| Timeouts | 400 ms per DETECT, one retry; `gc.stats` counts retries, timeouts and CRC errors |
| Errors | `GateCoreError(code)`: `NOT_FOUND`, device error codes, or a timeout after the retry |
| Threads | `detect_raw()`: one request in flight; share one `GateCore` object behind a lock |
| Pipelining | `detect_stream(frames, inflight=2)` in one thread; or `results = gc.start_async(inflight=2)`, then `gc.submit(t, tag)` from one thread and `tag, dets = results.get()` from another. Each submitted frame gives exactly one result, in order; `dets` is `None` if it failed after its retry. Test without hardware: `../tests/test_async_fake.py` |

Examples: `../examples/benchmark.py`. Tests: `../tests/`. Frigate plugin: `../frigate-plugin/`.
