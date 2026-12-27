# CS2 磁轴键盘真实急停参数测算工具 (`cs2-rt-tool`)

[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-0078D6)](https://github.com/wangziyeljc-ux/cs2-rt-tool/releases)
[![Keyboards](https://img.shields.io/badge/Magnetic%20Keyboards-860%2B%20Native%20HID-success)](https://github.com/wangziyeljc-ux/cs2-rt-tool#已适配的-860-款原生-hid-磁轴--模拟光轴键盘)
[![CS2](https://img.shields.io/badge/CS2-64--tick%20UDP%20Telemetry-orange)](https://github.com/wangziyeljc-ux/cs2-rt-tool#系统架构与物理寻优原理)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL%20v3-blue.svg)](./LICENSE)

一套运行在 **真实 CS2 本地创意工坊 (`-insecure`)** + **真实磁轴键盘 USB HID 毫米级行程直读** 上的急停参数反推与自动寻优工具。

拒绝“网页小游戏模拟器”、拒绝系统按键事件（`WM_KEYDOWN` / Raw Input）假模拟、拒绝盲猜参数——直接采集你在 CS2 练枪图中的真实手指按压毫米波形与人物每 Tick 真实水平速度，自动反推出最贴合你个人急停开枪节奏的 **5 项磁轴驱动参数**：

1. **触发行程 (`Actuation`)**
2. **RT 按下灵敏度 (`RT Press`)**
3. **RT 抬起/重置灵敏度 (`RT Release`)**
4. **顶部死区 (`Top Deadzone`)**
5. **底部死区 (`Bottom Deadzone`)**

> **普通玩家免装环境开箱即用**：直接前往 **[GitHub Releases](https://github.com/wangziyeljc-ux/cs2-rt-tool/releases/latest)** 下载 `CS2磁轴急停参数测算_全品牌便携版.zip`（已内置 Python 3.12 运行时与离线 CS2 测速插件包，无需安装 Python / `.NET`、无需翻墙，解压双击 `CS2磁轴急停测算.exe` 即可开测）。

---

## 核心特性

- **860+ 款磁轴键盘原生 HID 毫米级直读（只读不改固件）**：内置 10 大原生模拟轴 HID 协议族（提取自开源项目 [HallJoy](https://github.com/PashOK7/HallJoy)），插上谁的键盘就自动识别谁的底层协议，约 `500–1000 Hz/键` 实时直读 `0.00–4.00 mm` 物理行程，绝不向未知设备盲发探测包，也绝不改写键盘内部配置。
- **真实 CS2 本地创意工坊 64-Tick 速度与开枪事件流**：极简 C# `CounterStrikeSharp` 插件 `StrafeTelemetry` 在每 Tick 推送真实水平速度 `AbsVelocity.Length2D()`、`vx/vy`、`on_ground`、按键位掩码、服务器运动参数（`sv_accelerate` / `sv_friction` / `sv_stopspeed`）以及 `EventWeaponFire` 开枪瞬间速度。
- **同源微秒级单调时钟对齐 (`QueryPerformanceCounter`)**：Python HID 采集端与 C# CS2 插件端共享 Windows `QPC` 硬件时钟（端到端本地回环延迟 `< 0.2 ms`），原始双流完整落盘为 `.jsonl` 可复现审计。
- **满 150 次有效急停全自动停录并当场出参数**：集满 `150/150` 次有效反向急停点射后自动停止录制，在同一窗口直接完成网格物理仿真寻优并给出 5 项推荐参数与首弹精准度提升预测（满 30 次后按 `回车` 或 `Q` 也可随时提前结算）。
- **一键恢复 100% 纯净官匹 VAC 状态**：测完按菜单 **`6`**，自动关闭 `-insecure` 游戏进程、彻底清除 `game\csgo\addons` 插件目录与 `.vdf`、还原 `gameinfo.gi` 并直接对比校验 Valve 官方 `csgo.signatures` 的 `SHA1` 签名。

---

## 系统架构与物理寻优原理

```mermaid
flowchart LR
    KB["磁轴键盘 USB HID<br/>(0.00~4.00mm 只读直采)"] -->|"QPC 微秒级时间戳"| COL["双流对齐采集器<br/>(tool/collector.py)"]
    CS2["CS2 本地创意工坊 (-insecure)<br/>StrafeTelemetry C# 插件"] -->|"UDP 127.0.0.1:27999<br/>64-tick 速度 + 开枪事件"| COL
    COL -->|"满 150 次有效急停自动结算"| OPT["物理与固件状态机寻优<br/>(tool/strafe_core.py + analyze.py)"]
    OPT --> OUT["5 项专属推荐参数 + Markdown 报告<br/>(Actuation / RT Press / RT Release / 顶底死区)"]
```

1. **防误触与防断触基线约束**：根据手指自然搭键悬停微压深度（`Hover`）与按到底抖动幅度（`Bottom Jitter`），严格锁定顶部死区、底部死区及最小 RT 灵敏度下界，杜绝搭键误走与触底断触。
2. **链路延迟与当前触发点自校准**：利用实盘采集的 CS2 服务器按键边沿与 HID 毫米波形联合拟合本机 `HID → CS2 Server Tick` 真实链路延迟及当前键盘实际生效触发点。
3. **以“开枪瞬间水平速度趋近 0”为目标网格寻优**：在每一枪真实手指毫米波形上回放候选固件参数 `(Actuation, RT Press, RT Release, Top DZ, Bottom DZ)`，驱动与 CS2 服务器一致的地面摩擦与反向加速微分运动模型，寻找使开枪瞬间仿真水平残余速度 $|v(t_{\text{fire}})|$ 最小的最优参数组合。

---

## 玩家 4 步快速上手（便携版）

1. **解压并关闭键盘驱动**：从 [Releases](https://github.com/wangziyeljc-ux/cs2-rt-tool/releases/latest) 下载便携包并**完整解压**，有线 USB 连接磁轴键盘，**先关闭键盘网页驱动标签页或官方客户端**（避免抢占底层 HID 通道）。
2. **双击运行 `CS2磁轴急停测算.exe`**：
   - 输入 **`1`** 回车：自动定位 Steam 与 CS2，离线秒装测速插件并以 `-insecure` 启动游戏 → 进入任意创意工坊练枪图（如 `aim_botz`）。
   - 输入 **`3`** 回车（推荐，约 30 秒）：采集手指搭键轻重与触底抖动基线（若跳过，程序也会从实盘稳态窗口自动提取）。
   - 输入 **`4`** 回车：切回 CS2 正常左右急停点射（单发/点射），**打满 `150/150` 次有效急停后自动停录并直接输出 5 项推荐参数**。
3. **填入键盘驱动**：打开你自己的键盘网页驱动/客户端，将 `W / A / S / D` 设置为窗口输出的 5 项毫米数值并保存。
4. **打官匹 / 完美 / 5E 前必做**：在主菜单输入 **`6`** 回车，一键彻底清除 `addons` 并通过 Valve 官方 `SHA1` 签名校验（若此前弹过 VAC 提示，退出并重启一次 Steam 客户端即可正常匹配）。

---

## 已适配的 860+ 款原生 HID 磁轴 / 模拟光轴键盘

| 协议族 | 代表品牌与型号 |
|---|---|
| **JingTai / SparkLink V1 (`0xFFA0`)** | 艾石头 IROK MG75 PRO / NA87 PRO / ND63 / Mercury68、艾优星 IYX MU68 PRO、万灵 WLMOUSE 影75 等 30 款 |
| **SparkPlayJoy 6×21 (`0xFFA0`)** | 狼蛛 AULA WIN60/68 HE、HERO68 HE PRO、重力星球 GravaStar Mercury V75 全系 |
| **SparkLink V2 (`0xFFB0` 白名单)** | ATK RS7/RS6/68、IROK MG75 Max/MG68+/ND68/Mars75、迈从 MCHOSE、前行者 EWEADN、江湾 Everglide SU75、维咖 Weikav 等 555 款 |
| **RongYuan Feature (`0x8F/0xE5`)** | 魔极客 MonsGeek FUN60/68/87/M1V5/MG75S、Akko MOD007/MOD68/TAC75/Ray68、GamaKay、EPOMAKER、YUNZII、Keydous、Womier 等 276 款 |
| **Wooting Native V1 / V2 (`0xFF53/54`)** | Wooting 60HE / 60HE+ / 80HE / Two HE / UwU / One / Two 全系 |
| **Madlions / FGG (`0x373B`)** | MAD60HE / MAD68HE / MAD68R 全系 |
| **DrunkDeer (`0x352D` & `0x19F5`)** | 醉鹿 A75 / A75 Pro / A75 Ultra / A75 Master / G60 / G65 / G75 / X60 全系 |
| **Keychron & Lemokey HE (`0xA9`)** | Keychron Q1/Q2/Q3/Q4/Q5/K2/K4/K6 HE、Lemokey P1 HE 全系 |
| **NuPhy HE (`0x19F5`)** | NuPhy Air60 HE / Air75 HE / Halo65 HE / Field75 HE |
| **Razer Analog (`0x1532`)** | 雷蛇猎魂光蛛 Huntsman V2 Analog / Mini Analog / V3 Pro / TKL / Mini |

---

## 目录结构与从源码运行（开发者）

```text
cs2-rt-tool/
├── tool/
│   ├── launcher.py          # 交互式主菜单与 CLI 分发入口
│   ├── hid_universal.py     # 10 大磁轴协议族只读 Win32 ctypes HID 驱动引擎
│   ├── halljoy_catalog.py   # 860+ 款设备 VID/PID 白名单与键位槽位映射表
│   ├── mg75pro.py           # Win32 SetupAPI/HidD 底层枚举与 JingTai V1 帧编解码
│   ├── qpc.py               # Windows QueryPerformanceCounter 同源高精度时钟
│   ├── collector.py         # HID + CS2 UDP 双流实时对齐采集器（150 发自动结算）
│   ├── strafe_core.py       # 磁轴 RT 固件状态机与 CS2 地面运动物理仿真核心
│   ├── analyze.py           # 延迟反推、基线约束与二维网格参数寻优报告生成器
│   ├── cs2_deploy.py        # CS2 插件自动定位部署与官方 csgo.signatures SHA1 纯净还原
│   ├── hid_selftest.py      # 硬件毫米行程实时自检、HID 接口枚举与只读原始报文监听
│   ├── udp_check.py         # CS2 64-tick UDP 遥测连通性与时钟同源验货工具
│   ├── console_guard.py     # Windows 控制台防快速编辑假死与 UTF-8 初始化
│   └── test_offline.py      # 协议编解码、设备白名单与物理引擎离线单元测试
├── plugin/
│   ├── LauncherExe.cs       # 原生 Windows x64 启动器源码（消除 cmd 批处理 Y/N 弹窗）
│   ├── StrafeTelemetry/     # CounterStrikeSharp C# 64-tick 速度/开枪 UDP 遥测插件源码
│   ├── install_metamod_css.ps1
│   ├── build_and_deploy.ps1
│   └── cs2path.ps1
├── run.cmd                  # 命令行快速启动入口
└── 使用说明(发给朋友先看我).txt
```

### 开发者本地验证命令

环境要求：Windows 10/11 x64，`Python >= 3.10`（纯标准库，零 `pip` 第三方依赖），编译 C# 插件需 `.NET 10 SDK`（`build_and_deploy.ps1` 可自动拉取本地便携 SDK）。

```powershell
# 1. 运行协议与物理仿真离线自测
python tool\test_offline.py

# 2. 硬件 HID 实时毫米读数自检（15 秒）
python tool\hid_selftest.py --seconds 15

# 3. 自动下载 Metamod + CounterStrikeSharp 并编译部署 C# 插件到本机 CS2
powershell -ExecutionPolicy Bypass -File plugin\install_metamod_css.ps1 -AutoDownload
powershell -ExecutionPolicy Bypass -File plugin\build_and_deploy.ps1 -Launch

# 4. 启动交互式主菜单
python tool\launcher.py
```

---

## 致谢 (Acknowledgments)

- 多品牌模拟轴/磁轴键盘 VID/PID 准入表、键位布局与只读 HID 协议规范参考并提取自 **[PashOK7/HallJoy](https://github.com/PashOK7/HallJoy)**（GNU AGPL-3.0）。
- CS2 本地创意工坊服务器插件基于 **[CounterStrikeSharp](https://github.com/roflmuffin/CounterStrikeSharp)** 与 **[Metamod:Source](https://www.sourcemm.net/)**。

## 开源许可 (License)

本项目遵循 **[GNU Affero General Public License v3.0 (AGPL-3.0)](./LICENSE)** 开源发布。
