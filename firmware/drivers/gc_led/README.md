# gc_led: status LED driver (GPL-2.0)

Linux kernel module for GateCore's status LED, a WS2812-protocol RGB pixel on GPIO35. The same GPIO drives the WS2812 LED on the CanMV K230D Zero devkit, so the module works there too.

GPIO35 has no SPI or PWM function, so the module bit-bangs the 24-bit frame (GRB, MSB first) with interrupts off for about 30 µs per colour change. Edges come from direct writes to the GPIO data register; timing comes from the RISC-V time CSR (27 MHz on K230).

**Use:**

```
insmod gc_led.ko            # creates /dev/gc-led and shows dim blue
echo 001000 > /dev/gc-led   # RRGGBB in hex
cat /dev/gc-led             # last colour, frame count, "slow" = frames that missed the timing
rmmod gc_led                # LED off
```

On GateCore images the module is installed under `/lib/modules/<kver>/extra/` and loaded at boot by `S39gatecore_led`; `gatecore-daemon` then sets the colours.

**Module parameters:**
- `gpio_base` (0x9140c000) and `gpio_bit` (3): the GPIO port and line.
- `t0h_ns` (300), `t1h_ns` (800), `bit_ns` (1250): bit timing. Spec: T0H < 470 ns, T1H 580–1000 ns, period ≥ 1200 ns.
- `boot_colour` (`000010`): colour at load; empty leaves the LED alone.

**Build:** `build.sh`, out of tree against the K230 Linux SDK kernel (6.6.36), with the Xuantie RISC-V toolchain. Built modules are published in Releases.

Licence: GPL-2.0 ([`LICENSE`](LICENSE)).
