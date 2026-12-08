# GateCore：为 Frigate 打造的开源 USB AI 检测器

插上 USB 即可为 Frigate 提供目标检测。GateCore 基于嘉楠 Kendryte K230D 芯片，用片上 KPU 运行 YOLOv9-T 模型，从 USB 取电约 1 W，主机无需安装驱动。

![GateCore CNC 铝合金外壳（3D 渲染，开发中）](../assets/img/gatecore-cnc-hero.webp){ width="680" }

!!! note "状态：原型"
    GateCore V1.0 rev A 原型板已在真实的 Frigate 中运行；正式销售版本（rev B）正在开发中。本页所有数据均为实测。

## 适合谁

- 在树莓派 4/5、没有 Intel 核显的 AMD 迷你主机上运行 Frigate 的用户
- 在 NAS 或虚拟机（群晖、Unraid、TrueNAS、Proxmox、Home Assistant OS）中运行 Frigate 的用户：USB 直通很简单
- 手中 Coral 老化或难以购买的用户
- 想要一个可运行 Linux、带开源 SDK 的 RISC-V AI 加速器的开发者

## 实测数据

| 项目 | 结果 |
|---|---|
| Frigate 0.18 吞吐量 | 单请求约 21 次检测/秒，流水线模式约 25 次/秒（3 路摄像头 × 5 FPS 绰绰有余） |
| 延迟 | 主机到主机约 48 ms |
| 功耗（USB 端测量） | 空闲 0.80 W，15 FPS 时 1.01 W，满载 1.10 W |
| 稳定性 | 3 路真实摄像头连续 24 小时：0 检测错误，无重启 |
| 模型 | YOLOv9-T（MIT 许可），320×320，COCO 80 类 |
| 接口 | USB 2.0 高速，USB-C；系统识别为 USB 串口，无需驱动 |

## 快速上手

1. 在 Linux 主机上获取代码：`git clone https://github.com/HardCore-Electronics/gatecore ~/gatecore`
   （GitHub 访问不畅时，可使用 Gitee 镜像，链接将在此公布）
2. 安装 udev 规则，使设备固定为 `/dev/gatecore`
3. 在 Frigate 的 docker-compose 中加入设备和插件挂载，在 `config.yml` 中加入 `gatecore` 检测器

详细步骤（英文）：[快速上手](../quickstart.md)。

## 指示灯

| 指示灯 | 含义 |
|---|---|
| 熄灭 | 正在上电（新卡首次启动约 30 秒） |
| 暗蓝 | Linux 已启动，检测服务启动中 |
| 暗绿 | 就绪 |
| 绿色闪烁 | 正在检测 |
| 红色 | 出现错误（保持 5 秒），或检测服务正在重启 |

## 开源

SDK、Frigate 插件、设备端服务和镜像构建脚本以 Apache-2.0 开源，指示灯内核模块为 GPL-2.0。电路板设计不公开。

## 购买与联系

正式版本开发中。淘宝店铺开通后将在此公布链接。问题与反馈欢迎在 [GitHub Discussions](https://github.com/HardCore-Electronics/gatecore/discussions) 留言。

GateCore 由 HardCore Electronics 出品（荷兰 SeeNano Technology B.V. 旗下）。
