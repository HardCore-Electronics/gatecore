# FAQ

**Is GateCore a Coral replacement?**
For Frigate, yes: it plugs in over USB and Frigate uses it as its detector. It runs a different model (YOLOv9-T at 320 × 320 instead of Coral's SSD MobileNet), so results are not identical. We have not yet run a side-by-side benchmark against a Coral on the same clips; that is planned, with the method published.

**How many cameras?**
About 25 detections per second in total. Frigate only runs detection when something moves, at the `detect: fps` you set (5 is typical). 3 cameras at 5 FPS use 15 det/s.

**Does it work on a Raspberry Pi?**
It should: it needs only a USB port and Linux. Pi 5 testing is next; reports are welcome.

**Proxmox, Unraid, Home Assistant OS, a VM?**
GateCore is a plain USB device, so USB passthrough to the VM or container is all it needs. HAOS has not been tested yet.

**Why a serial port and not a "real" driver?**
USB CDC-ACM is supported by every OS out of the box, works inside Docker with one `devices:` line, and survives kernel updates. The protocol on top adds sequence numbers and CRCs, so the link is checked end to end.

**Is it open source?**
The software is: SDK, Frigate plugin, on-device service, image build (Apache-2.0) and the LED driver (GPL-2.0). The model is MIT-licensed, and the compiler that turns it into a KPU model (nncase) is open. The circuit board design is not published.

**Can I run my own model?**
Not yet in a supported way. The on-device service loads one model file; custom models are on the roadmap.

**When can I buy one?**
Rev B, the version to be sold, is in progress. [Get notified](index.md#get-notified) and we'll email you.

**Who makes it?**
HardCore Electronics, a product line of SeeNano Technology B.V. in the Netherlands. See [About](about.md).
