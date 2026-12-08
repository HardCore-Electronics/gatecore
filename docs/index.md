---
hide:
  - navigation
  - toc
---

<div class="gc-hero" markdown>

# GateCore

<p class="gc-lead">The open USB AI detector for Frigate.</p>

No Intel iGPU? No M.2 slot? Frigate in a VM? Coral dying? **Plug it in.** GateCore runs object detection for your cameras on its own neural accelerator, draws about 1 W from USB and needs no driver.

[Quick start](quickstart.md){ .md-button .md-button--primary } [Specs & benchmarks](specs.md){ .md-button } [Discussions](https://github.com/HardCore-Electronics/gatecore/discussions){ .md-button }

</div>

<figure markdown>
![GateCore in its CNC-machined aluminium case](assets/img/gatecore-cnc-hero.webp){ width="760" }
<figcaption>The CNC aluminium case in progress (3D render). The case is also the heatsink.</figcaption>
</figure>

<div class="gc-numbers" markdown>
<div><b>≈ 25 det/s</b>3 cameras at 5 FPS with headroom, in Frigate 0.18</div>
<div><b>≈ 1 W</b>1.01 W at 15 FPS, measured at the USB port</div>
<div><b>24 h</b>on 3 real cameras: 0 detector errors, no reboot</div>
<div><b>0 drivers</b>a USB serial port: works in Docker and VMs</div>
</div>

<p class="gc-status"><b>Status: prototype.</b> GateCore V1.0 rev A boards run real Frigate today. Rev B, the version to be sold, is in progress. Every number on this site is measured, on rev A or on the devkit with the same chip, and the specs page says how. Tell us what you'd need: <a href="https://github.com/HardCore-Electronics/gatecore/discussions">Discussions</a>.</p>

## Who it's for

- **Frigate on a Raspberry Pi 4/5** without an M.2 slot, or on an AMD/Ryzen mini PC without an Intel iGPU.
- **Frigate on a NAS or in a VM** (Synology, Unraid, TrueNAS, Proxmox, Home Assistant OS): USB passthrough is easy, GPU passthrough is not.
- **Owners of a Coral** that is dying or hard to replace.
- **Makers** who want a RISC-V neural accelerator that runs Linux, with an open SDK: `GateCore.open().detect_raw(image)`.

## How it works

Frigate hands GateCore each 320×320 frame over USB. GateCore runs YOLOv9-T on its Kendryte K230D chip (preprocessing, the neural network on the KPU, decoding and non-maximum suppression) and sends back finished detections. The host does no inference work.

![How GateCore works with Frigate](assets/gatecore-flow.svg)

## The prototype today

<figure markdown>
![GateCore V1.0 rev A board](assets/img/gatecore-revA-top.webp){ width="720" }
<figcaption>GateCore V1.0 rev A, the prototype behind every number on this site (65 × 30 mm, photo).</figcaption>
</figure>

## Open

The SDK, the Frigate plugin, the on-device service and the image build are open source under Apache-2.0, and the model compiler (nncase) is open too. The status-LED kernel module is GPL-2.0. [Source on GitHub](https://github.com/HardCore-Electronics/gatecore).

## Get notified

We'll email when rev B units are available, and with the occasional build log. No spam, unsubscribe any time.

<!-- MAILERLITE_FORM: paste the MailerLite embedded form (HTML) here, replacing this comment and the button below. -->
[Get notified (form coming soon)](https://github.com/HardCore-Electronics/gatecore/discussions){ .md-button .md-button--primary }
