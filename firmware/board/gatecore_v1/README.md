# GateCore V1.0: device trees

| File | What |
|---|---|
| `k230d-gatecore-v1.dts` | Linux device tree, derived from the K230 Linux SDK devkit tree `bananapi-canmv-k230d-zero.dts` |
| `uboot/k230d_gatecore_v1.dts` | U-Boot/SPL device tree, derived from the SDK's `k230d_canmv_bpi.dts`. It sets the pin mux and IO-bank voltages |

Every GateCore change is marked with a `GATECORE:` comment. SDK reference: [kendryte/k230_linux_sdk](https://github.com/kendryte/k230_linux_sdk) commit ea816b2, `BPI-CanMV-K230D-Zero_defconfig`, U-Boot 2022.10.

`../../scripts/build_board_image.sh` compiles both trees, rebuilds SPL/U-Boot in a copy of the SDK's U-Boot tree, and turns a base SD image into a GateCore image (boot partition DTB + `force_dtb`, SPL/U-Boot in the raw area, the GateCore services and model in the rootfs).

**GateCore images set IO banks 4/5 to 1.8 V. Never boot a GateCore image on the CanMV K230D Zero devkit** (its banks 4/5 run at 3.3 V).
