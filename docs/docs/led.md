# Status LED

| LED | Meaning | What to do |
|---|---|---|
| off | powering up: about 8 s, about 30 s on the first boot of a fresh card | wait |
| dim blue | Linux is up, the detector is starting | wait a few seconds; if it stays blue, the detector didn't start (see below) |
| dim green | ready, no requests | — |
| green blink | running detections | — |
| red | an error happened in the last 5 s, or the detector service is restarting | if it stays red or keeps coming back, open an issue with the log |

**Stays blue or red:** connect to the host, then run

```bash
python -c "from gatecore import GateCore; print(GateCore.open().device_info())"
```

and include the output in an [issue](https://github.com/HardCore-Electronics/gatecore/issues/new/choose).

The LED is set by `gatecore-daemon` through the `gc_led` kernel module (`/dev/gc-led`).
