<div align="center">

<img src="studio/web/icon.svg" alt="Mandom-Studio Logo" width="84" height="84" />

# Mandom-Studio（曼达姆）

**面向 RoboMaster / Robocon 的嵌入式 6 秒“时间倒流”黑匣子与 C 代码平行宇宙调试工作台**

[![Protocol](https://img.shields.io/badge/Protocol-MNDM%20V1.0%20%7C%20V2.0%20%7C%20MCKP-7c5cff.svg)](#核心特性)
[![C99 SDK](https://img.shields.io/badge/SDK-C99%20%7C%20Zero--Malloc-22d3a6.svg)](#2-车端极简接入示例)
[![Python](https://img.shields.io/badge/Studio-Python%203.10%2B%20Stdlib-38bdf8.svg)](#30-秒快速开始)
[![Target](https://img.shields.io/badge/Target-RoboMaster%20%2F%20Robocon%20%2F%20STM32-f5c451.svg)](#运行开销与-ram-预算)
[![License](https://img.shields.io/badge/License-MIT-blue.svg)](#开源协议)
[![GitHub Stars](https://img.shields.io/github/stars/joseph44-rm/Mandom-Studio?style=social)](https://github.com/joseph44-rm/Mandom-Studio)

[核心特性](#核心特性) · [工作原理](#工作原理) · [生态对比](#与同类开源工具对比) · [快速开始](#30-秒快速开始) · [内置案例](#内置实战翻车案例) · [开销与红线](#运行开销与-ram-预算) · [验证状态](#验证状态与演进路线) · [文档导航](#文档导航)

</div>

> **命名灵感**：来自《JOJO 的奇妙冒险：第七部 飙马野郎（Steel Ball Run）》中林可·罗德艾根的替身 **Mandom（男人的世界）**——让时间倒流 6 秒，在保留全部真实记忆（传感器与环境扰动）的前提下重新抉择，改写最终结果。

**Mandom-Studio** 解决嵌入式机器人竞赛中最耗时的“黑盒炸车”痛点：车端以微秒级开销在静态 SRAM 环形缓存中持续录制现场；一旦翻车触发冻结，可靠导出为 `.mandom` 文件，拖进独立桌面工作台即可**逐帧回看 → 校验原始算法一致性 → 直接修改 C 代码热编译 → 做开环影子重演与局部闭环平行宇宙推演**。

> **开发语言说明**：项目当前处于**全中文开发阶段**（文档、界面、协议说明与提交记录均为中文）。

---

## 为什么需要 Mandom？

在 RoboMaster / Robocon 实际备赛与赛场上，电控与算法工程师经常卡在 4 个高成本循环里：

1. **车跑起来不能拖线，炸车永远没留底**：拔掉串口线/J-Link 上场地测试后，一旦发生“云台甩头抽搐”、“底盘突然断电”或“轮腿过坎反弹”，现场根本无法复现。
2. **改一行代码要“编-烧-扛-测”20 分钟**：为了调稳一个切目标震荡或功率超限，往往只能靠猜改参数、反复烧录、反复摆车。
3. **裁判系统红线严苛（V1.7 ~ V1.9+）**：`0x0201 / 0x0202` 下的功率上限与 **60J 缓冲能量**一旦烧穿直接切断底盘 24V；视觉上位机（100~200Hz）与电控（1kHz）异步导致的丢帧、延迟与目标跳变，极易让电控与视觉互相甩锅。
4. **真机与纯仿真之间存在鸿沟（Sim-to-Real Gap）**：纯仿真里表现完美的参数，一上真车遇到真实摩擦、联轴器间隙、传感器噪点和外部冲击就会失稳。

---

## 核心特性

| 模块 | 能力亮点 |
| :--- | :--- |
| **极简 C99 车端 SDK** | 零 `malloc`、零 OS 依赖、零 HAL 耦合；提供 `-DMANDOM_ENABLE=0` 编译期总开关（经 GCC 验证生成代码静态 `.bss`/`.data` 为 **0 字节**）及临界区保护钩子。 |
| **V1.0 / V2.0 双格式协议** | V1.0 固定 **96 B/帧**（完整 RM 电机/IMU/视觉/裁判系统字段）；V2.0 自描述自定义通道（`1~32` 通道、UTF-8 名称与单位安全截断/去重），如 5 通道仅 **26 B/帧**，**省 73% RAM**。 |
| **原子触发与多故障保留** | 统一采用“先写带故障标志的当前帧，再触发冻结”规则；提供原子接口 `Mandom_PushAndTrigger()` / `MandomSchema_PushAndTrigger()`，杜绝触发下标偏移与零补录丢帧，保留全部并发故障位并锁定首次原因。 |
| **Checkpoint 与回放自检** | 定义 128B `MandomCheckpoint_t`（`pre_step` 控制步执行前语义）及可选 `MCKP` 扩展块；统一自检、回放、推演与扫参的状态恢复逻辑，报告完整展示日志/代码/参数指纹、快照有效性、零状态预热与**第一处分歧帧**；仅 `MandomAlgoState_t` 显式字段可恢复（提供隐藏 `static` 状态失效反例）。 |
| **分层流水线记录规范** | 规范区分：控制器实际输入 → 原始未限幅输出 (`aux[1]`) → 限幅输出 (`aux[2]`) → 功率限制输出 (`cmd_out`) → 安全保护输出 (`aux[3]`) → 执行器实际指令 (`aux[4]`) → 反馈与使能状态，确保算法复现与保护逻辑可独立验证。 |
| **MXPT 原子落盘后确认** | 严格按 `收齐 → 整包校验 → 同目录临时文件 fsync + os.replace 原子落盘 → 发送 ACK(0xFFFF)` 四阶段提交；支持 `NACK(missing_seq)` 缺包回退重传、有界会话表幂等重传确认及 MXPT v1.2 完成确认回显总包数和 21 位整包摘要，磁盘满/短写/取消自动保存均绝不误放行清空车端。 |
| **独立收黑匣子界面 & CLI** | 左侧栏独立 **【收黑匣子】** 入口（`pyserial` 可选依赖），支持枚举 COM 口、实时收包进度/重传日志、内存暂存手动补救落盘并跳转【调试台】；同步提供命令行模式 `serial_receiver.py`。 |
| **零依赖 3D 机械模型叠影** | 纯 JS 解析二进制/ASCII **`.stl`** 与 **`.obj`**（零外部库、`IndexedDB` 本地保存），支持**底座 + 运动件**双槽位绑定 V1/V2 通道，直观叠加“**红色真实历史 vs 绿色推演幽灵车**”（仅作可视化回放，不参与物理仿真）。 |
| **三类推演证据严格分离** | 明确区分 **开环影子回放**（固定历史输入）、**沿用本次历史扰动的条件推演**（分叉前辨识 + 注入分叉后反算残差）与 **独立闭环预测**（分叉后零实测反馈读取、零残差注入），防止将残差重演直接当作独立预测证据。 |

---

## 工作原理

```mermaid
flowchart LR
    A["真实机器人 (STM32 1kHz 控制环)"] --> B["C99 静态环形黑匣子 + MCKP 快照"]
    B --> C["异常原子触发冻结 (前 4s + 后 1s)"]
    C --> D["MXPT 非阻塞可靠分包导出 (USB CDC / UART DMA)"]
    D --> E["PC 接收重组 + CRC16 校验 + ACK(0xFFFF)"]
    E --> F["Mandom-Studio 独立工作台 (.mandom)"]
    F --> G["原始算法一致性自检 (SHA256 绑定)"]
    G --> H{"修改 C 控制代码或参数"}
    H --> I["开环影子回放 (固定历史输入)"]
    H --> J["条件闭环推演 (沿用历史反算残差)"]
    H --> M["独立闭环预测 (零分叉后实测反馈)"]
    I --> K["证据分离对比 / 批量自动调参"]
    J --> K
    M --> K
    K --> L["单轴台架 / 实车 A-B 组独立复测"]
```

> **证据边界说明**：开环回放受限于历史传感器输入固定不变；条件闭环推演注入了由实测数据反算的残差（可能混合建模误差、测量噪声与随控制改变的接触力）；独立闭环预测不读取分叉后实测反馈，仅反映分叉前拟合的低阶线性模型。三者用于离线缩小排障与调参范围，最终有效性必须以独立实车复测为准。

---

## 与同类开源工具对比

以下对照基于各项目公开文档与仓库说明整理（截至 2026 年 12 月）。凡在公开说明中未找到明确依据的项目均标为 **`未核实`**（不代表对方未在分支或未公开代码中实现）：

| 项目 | 车端触发记录 | 掉电恢复 | 用历史输入重跑算法 | 从快照恢复状态 | 模型推演 | 实车复测 | 三维显示 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **[AdvantageKit](https://docs.advantagekit.org/workflows/traditional-replay/) + [AdvantageScope](https://docs.advantagescope.org/tab-reference/3d-field/)** | 持续记录全量周期 I/O 至 `.wpilog`；MCU 环形触发前后窗 **未核实** | 流式写盘，突发掉电提交恢复机制 **未核实** | **支持**（`Traditional Replay` / `Replay Watch` 改代码自动重放并排对比 `RealOutputs` 与 `ReplayOutputs`，文档明确说明历史输入固定的限制） | 默认从日志起点重跑程序，中段控制器快照恢复 **未核实** | 支持接入 WPILib 仿真模型；从运行日志自动辨识并局部反事实推演 **未核实** | **支持**（广泛应用于 FRC 实车赛事闭环） | **支持**（3D Field 场地、自定义 CAD 模型、轨迹带与半透明 Ghost 幽灵车） |
| **[HIL Flight-Control Testbed](https://github.com/tunishi/hil-flight-testbed)** | PC `bridge` 在 100 Hz 场景中记录并注入传感器故障；板载独立环形触发黑匣子 **未核实** | 展示飞行中复位 STM32F411 后滤波器空中重对齐；存储介质掉电恢复 **未核实** | **支持**（STM32 与 PC `ctypes` 共用同一纯 C 控制核心，固定 YAML 故障场景逐拍 SIL/HIL 回归） | 提及无扰切入与空中重对齐；离线截取中段从快照恢复状态 **未核实** | **支持**（联机 FlightGear/JSBSim 物理模型与 6 类独立种子传感器误差/故障模型） | **已公开板载 HIL 实测**（STM32F411 26 次飞行定时与延迟报告）；真机实飞 **未核实** | **支持**（FlightGear 3D 视图及 PyQt6 双姿态仪真值/估计并排对比） |
| **[CAT_BSP (`H7_BSP`)](https://github.com/MermaidFAR/H7_BSP)** | **支持**（W25Q64JV + FlashDB TSDB 记录，崩溃归档后标记冻结，停机虚拟 FAT16 导出） | **支持系统复位保留**（4 KiB `.noinit_crash` 带 CRC32 归档至 Flash；文档注明归档前断电可能丢失 RAM 记录） | 未核实 | 支持 Seqlock 健康快照与 KVDB 参数保存；用于离线重跑算法的控制器状态快照 **未核实** | 板载功率控制内置方向遗忘 RLS 在线参数辨识与 SysID 激励说明；PC 离线改码闭环推演 **未核实** | **支持**（面向达妙 DM-MC02 / STM32H723 RoboMaster 主控板与多类电机驱动） | 未核实（公开文档使用 EricTool 曲线遥测与 SystemView） |
| **[SirinEmbedOS Blackbox](https://github.com/MiSAKASiRiN/SirinEmbedOS/blob/main/Source/Services/Blackbox/README.md)** | 提供 W25Q128 12 MiB 循环扇区异步队列 `Append` 与游标读回；文档明确未提供锁定事故快照触发冻结 | **支持已提交记录恢复**（先写记录体读回、再写 `commit` 标记读回，重启扫描 `generation` 跳过残片；明确未提交 RAM 队列掉电丢失） | 未核实 | 未核实 | 未核实 | 公开了 Cortex-M7 内存预算与扇区机制，并注明持续写入速率需实板验证；整车控制复测 **未核实** | 未核实 |
| **[Scrutiny Debugger](https://scrutinydebugger.com/guide-introduction.html)** | **支持**（`Embedded Graph` 在 MCU 环形缓冲中按触发条件、保持时间与 `0%~100%` 触发位置采集前后窗口） | 未核实（基于 RAM 缓冲与在线链路回传） | 未核实（侧重固件插桩在线变量观测与写内存调参） | 未核实 | GUI 支持 `Math` 派生表达式；动力学模型闭环推演 **未核实** | **支持**（无断点插桩，经串口/CAN/UDP/Wi-Fi 连接真实运行中的 MCU） | 未核实（公开文档以时域曲线与变量树为主） |
| **[FPVPIDlab](https://github.com/eddycek/fpvpidlab)** | 依赖 Betaflight 飞控自带板载 Flash/SD Blackbox 记录并经 MSP 下载 | 依赖 Betaflight 存储介质；调参前后自动保存飞控配置快照供一键回滚 | 侧重频谱、阶跃响应与 Wiener 反卷积分析；上位机重跑飞控 C 控制源码 **未核实** | 支持飞控参数配置快照备份与恢复；中段控制器内部积分/滤波器状态恢复 **未核实** | **支持**（由飞行日志做系统辨识、反卷积阶跃响应与 `what-if` 参数响应预估） | **支持**（两架次标准闭环：首飞分析下发参数，次飞采集新日志做收敛验证） | 未核实（公开架构文档以频谱与响应图表为主） |
| **[Robot Black Box](https://github.com/Anushkas-333/robot-blackbox)** | **支持**（ESP32-S3 自适应阈值检测力矩突变，保留前 256 + 后 768 点窗口并用板载 INT8 模型评分） | **支持受控复位恢复**（Flash 校验和 + 末尾写 `commit` 标记，PC 校验确认后才回收；实测复位恢复 11 窗口与半写跳过，明确不等同欠压掉电验证） | **支持输入回放基准**（将预录 1 kHz KUKA 力矩流经 USB 重放至板端核对丢样与评分一致性；文档声明该原型不控制机器人） | 未核实 | 板载运行五特征 / CNN INT8 碰撞评分模型；控制器动力学推演 **未核实** | **已公开 ESP32-S3 实板测试日志**（预录制力矩回放、复位恢复与优先级回传；实机在线传感器闭环标注暂缓） | 未核实 |
| **Mandom-Studio（本项目）** | **支持（本机 GCC 验证）**：C99 静态 SRAM 环形缓冲 + 原子 `PushAndTrigger` 前后窗冻结 | **不支持车端掉电恢复**（车端用易失 SRAM，断电即丢；仅在 PC 导出端实现临时文件 `fsync` + 原子改名落盘后才回 `ACK(0xFFFF)` 清空车端） | **支持**：车端与 PC 共用 `mandom_algo_api.h` 纯 C 逻辑，GCC 热编译执行一致性自检与开环影子回放 | **支持（仅限显式状态）**：128B `pre_step` `MCKP` 恢复 `MandomAlgoState_t` 与 `user_mem[8]`；C 隐藏 `static`/全局变量无法恢复 | **支持（低阶线性，证据分离）**：分叉前数据辨识，区分“历史残差条件推演”与“零未来反馈独立预测”；不覆盖强非线性接触物理 | **尚未执行**（已完成软件与 C/Python 模拟串口验证，交付[单轴台架双组方案](docs/单轴台架双组验证实验方案.md)，待真机实测） | **支持（仅外观回放）**：Canvas 简模及零依赖 `.stl`/`.obj` 底座+运动件红绿叠影，不参与物理仿真 |

---

## 独立桌面工作台：6 大视图

应用采用左侧导航栏的独立桌面壳架构（专属端口 `19660`），内置 6 个专注视图：

| 视图 | 用途说明 |
| :--- | :--- |
| **启动台** | 专属工程首页：浏览并一键打开内置 RM / Robocon 实战案例，或直接拖入任意 `.mandom` 文件 |
| **调试台** | 3D 车体简模（支持导入简化 `.stl`/`.obj` 机械模型红绿叠影）+ 多通道对比示波器 + 剪辑式时间轴 + C 代码热编译编辑器 + 一致性自检 / 影子重演 / 闭环推演 / 批量调参 |
| **收黑匣子** | 直连 USB CDC / 串口监听 `MXPT` 可靠分包流：实时进度、CRC 重传日志、自动落盘 `samples/captures/` 并一键/自动跳转【调试台】打开 |
| **接真车** | V1.0 与 V2.0 自定义通道 STM32 C99 接入代码生成器（按字节安全处理中文通道名、支持 `MANDOM_ENABLE=0` 零静态内存） |
| **协议表** | `.mandom` V1.0 / V2.0 / `MCKP` 扩展块二进制字段、故障位与控制流水线槽位速查 |
| **设置** | 本地 C 编译器检测、端口状态与应用运行说明 |

---

## 离线调试与升级

- **先更新 Studio，再更新 SDK 并重新编译。** 新版 SDK 要求 18 字节完成确认带回总包数和本次整包摘要。收到旧版完成确认时会保留冻结记录，升级接收端后重新导出。传输升级不改变 V1、V2 和 MCKP 文件布局。[协议与兼容方向](docs/黑匣子二进制协议规范.md)
- **导入日志后先核对通道。** 未绑定文件默认只显示原始数据。目标、反馈、速度和输出均唯一且有记录时，可核对编辑器中的代码和参数后选择“仅比对数值”。比对不能确认算法版本，也不会解锁自动推荐。V1 的自定义 aux 槽不自动解释为执行量。V2 的 MPa 压力保留为原始通道，能量通道须使用 J。
- **检查起点和时间轴。** 快照必须与控制步执行前的帧时间戳一致。蓝色短线标注窗口内的快照。波形从首帧起计时，缺帧处断开。预热断层、缺少必要状态或辨识激励不足都会限制结论。底盘起点已断电且没有剩余保护时间记录时，推演默认还需等待 0.5 秒。请求指令与实际施加指令分别见结果中的 `cmd_out` 和 `applied_cmd`。
- **按同一模式复核排名。** 扫描与单次推演共用分叉点、快照策略和初值。条件推演沿用历史残差，独立预测不使用分叉后的实测反馈，开环回放不提供推荐。改代码、参数或模式会清除已有结果。
- **只运行可信 C 代码。** 网页计算在独立子进程中运行，可取消，默认超时 90 秒。每个扫描候选重新加载独立库映像。进程隔离可以限制意外崩溃对收包服务的影响，代码仍有当前用户的文件访问权限。

## 内置实战翻车案例

下表使用仓库中的四个模拟样本、参考修复参数和默认快照策略。每个推演值均以相同参数做了单候选扫描复核。各行的跟踪 RMSE 使用该样本的反馈单位。

| 案例 | 分叉帧 | 辨识有效样本 | 历史 RMSE | 条件推演 RMSE | 独立预测 RMSE |
| --- | ---: | ---: | ---: | ---: | ---: |
| 云台 `gimbal_crash` | 2400 | 2399 | 11.372 | 10.712 | 10.950 |
| 底盘 `chassis_power` | 1700 | 1699 | 2.338 | 1.698 | 1.003 |
| 关节 `dm4310_mit` | 2200 | 2199 | 0.076 | 0.049 | 0.009 |
| 抛射 `robocon_catapult` | 1800 | 1799 | 21.260 | 21.220 | 22.121 |

抛射案例中，条件推演的误差略有下降，独立预测的误差高于历史值。使用排名时需同时查看模型来源、跟踪完成率和故障条件。

> 注：以上内置案例用于演示与回归验证软件链路；在真实机器上使用前，请务必先查看下方 [验证状态与演进路线](#验证状态与演进路线)。

---

## 30 秒快速开始

### 1. PC 端工作台启动

**环境要求**：
* **Python 3.10+**（核心功能仅依赖标准库，**无需 `pip install`**）
* **C 编译器（可选，强烈推荐）**：`gcc` 或 `clang`（如 CLion 自带 MinGW GCC、MSYS2、Linux GCC）；无编译器时仍可打开和查看 `.mandom` 波形。
* **Node.js** 仅用于自动化前端测试。运行 `python tests/run_all_tests.py` 时，本机缺少 Node.js 会明确显示跳过，GitHub CI 要求运行这两项。
* **`pyserial`（可选）**：仅在需要直连真实 USB CDC / 串口收包时安装（`pip install pyserial`）。

**启动方式**：
* **Windows 一键启动**：直接双击根目录的 [`启动工作台.bat`](启动工作台.bat)（自动以 Edge/Chrome 无地址栏独立应用窗口启动，端口 `19660`）。
* **命令行启动**：
  ```bash
  git clone https://github.com/joseph44-rm/Mandom-Studio.git
  cd Mandom-Studio
  python studio/server.py
  ```
  常用参数：`--browser-tab`（改用普通浏览器标签页打开）、`--no-browser`（仅启动本地服务）、或直接传入端口号（如 `python studio/server.py 19668`）。
* **命令行串口收包（可选）**：
  ```bash
  python studio/serial_receiver.py --list
  python studio/serial_receiver.py --port COM5 --baud 921600
  ```

### 2. 车端极简接入示例

将 `sdk/c/mandom_blackbox.h/.c` 加入 STM32 工程（如需 V2.0 自定义通道或可靠异步导出，再加入 `mandom_schema.h/.c` 与 `mandom_export.h/.c`）：

```c
#include "mandom_blackbox.h"
#include "mandom_export.h"

/* 务必使用 static 全局静态数组，切勿放在函数栈内 */
static MandomFrame_t    g_mandom_buf[1500];  /* 例如 500Hz × 3s ≈ 140.6 KB */
static MandomBlackbox_t g_blackbox;
static uint8_t          g_tx_buf[160];       /* DMA / USB 静态安全发送缓冲 */
static MandomExporter_t g_exporter;

void Robot_BlackboxInit(void)
{
    Mandom_Init(&g_blackbox, g_mandom_buf, 1500u, 500u, 500u,
                MANDOM_ROBOT_GIMBAL_1AXIS, "步兵云台Yaw-1号车");
}

/* 高频控制环末尾调用：原子完成【先写当前帧 -> 再触发冻结】，不丢失零补录故障帧 */
void Gimbal_ControlStep(const MandomFrame_t *frm, uint16_t extra_faults, MandomTriggerReason_t reason)
{
    (void)Mandom_PushAndTrigger(&g_blackbox, frm, extra_faults, reason);
}

/* 仅在低优先级后台任务 / 停稳导出时轮询，严禁在 1kHz 中断中调用！ */
void Blackbox_BackgroundTask(uint32_t now_ms)
{
    if (Mandom_IsFrozen(&g_blackbox)) {
        MandomExport_Poll(&g_exporter, now_ms);
        /* 只有 PC 完整接收并回复 ACK(0xFFFF) 校验通过后，才会真正清空黑匣子 */
        (void)MandomExport_ResetV1IfConfirmed(&g_exporter, &g_blackbox);
    }
}
```

正式比赛若 RAM 紧张，只需在编译宏中加入 `-DMANDOM_ENABLE=0`，无需删除业务调用代码即可关闭黑匣子并移除静态内存占用。完整 FreeRTOS / 裸机接线与 V2.0 代码示例请直接查阅 [车端接入指南](docs/车端接入指南.md) 或使用工作台的 **【接真车】** 代码生成器。

---

## 目录结构

```text
Mandom-Studio/
├── README.md                          # 中文总览与快速上手
├── 启动工作台.bat                      # Windows 一键启动独立桌面应用（端口 19660）
├── .github/workflows/ci.yml           # Ubuntu + Windows 跨平台全新检出 CI 流水线
├── docs/                              # 中文工程文档、协议规范与台架方案
│   ├── 架构设计与RM工程对齐.md
│   ├── 黑匣子二进制协议规范.md
│   ├── 车端接入指南.md
│   └── 单轴台架双组验证实验方案.md    # 单轴台架 A/B 双组盲测规程与空白记录表（状态：未执行）
├── sdk/c/                             # 车端嵌入式 C99 黑匣子 SDK（零 malloc）
│   ├── mandom_blackbox.h / .c         # V1.0 96B 定长环形缓冲、原子触发、MCKP 导出与 CRC16
│   ├── mandom_schema.h / .c           # V2.0 自描述自定义通道 SDK（1~32 通道）
│   ├── mandom_export.h / .c           # MXPT v1.1 非阻塞可靠分包导出状态机（含整包摘要与缺包退回）
│   ├── mandom_algo_api.h              # 车端与 PC 端同源纯逻辑控制接口规范
│   └── examples/                      # RoboMaster 可编译参考控制算法与反例
│       ├── gimbal_yaw_algo.c          # 云台 Yaw 自瞄切目标控制
│       ├── chassis_power_algo.c       # 全向底盘 60J 缓冲能量防超功率控制
│       ├── dm4310_mit_algo.c          # 达妙 DM4310 MIT 关节抗冲击控制
│       └── unrecorded_static_bug_algo.c # 隐藏 C static 滤波器状态导致快照恢复失败的反例与修复对照
├── studio/                            # PC 端 Mandom-Studio 核心引擎与离线界面
│   ├── server.py                      # 本地 HTTP API、溯源信息生成、代码生成器与独立窗口启动器
│   ├── analysis_worker.py             # 计算任务进程、超时和取消
│   ├── blackbox_codec.py              # .mandom V1/V2/MCKP 编解码器（与 C SDK 字节级一致）
│   ├── reliable_rx.py                 # PC 端 MXPT v1.2 接收重组器与 StreamDeframer 拆粘包解析
│   ├── serial_receiver.py             # 原子落盘后确认串口收包管理器、有界会话幂等与 CLI 工具
│   ├── compiler_sandbox.py            # GCC/Clang 自动热编译与加载执行器
│   ├── sim_engine.py                  # Checkpoint 恢复、一致性自检、影子回放、条件推演与独立预测引擎
│   ├── demo_generator.py              # 4 份闭环自洽典型案例样本生成器
│   └── web/                           # 原生离线中文 UI（index.html / style.css / app.js / model3d.js / icon.svg / manifest）
├── samples/                           # 4 份内置 .mandom 样本（收包文件默认存至 samples/captures/）
└── tests/                             # C99 实编译 + Python 全链路回归测试套件
    ├── run_all_tests.py               # 跨平台全新检出一键测试入口（自动使用临时目录，零工作区污染）
    ├── test_c_sdk.c                   # V1.0 SDK 边界、原子触发、回绕与 MANDOM_ENABLE=0 测试
    ├── test_schema_sdk.c              # V2.0 自定义通道 SDK 编译与导出测试
    ├── test_reliable_export.c         # MXPT 导出状态机 BUSY 超时、DMA 保护与重试测试
    ├── test_reliable_export_e2e.py    # PC 重启防丢、末包 ACK 隔离、拆粘包端到端测试
    ├── test_capture_ui.py             # 【收黑匣子】视图、串口管理器（807 包重传）与 API 安全测试
    ├── test_export_manager_interop.py # 落盘早于确认、磁盘满/短写/取消保存、真实 C 状态机互通与冲突保护测试
    ├── test_time_axis.js              # 回绕、断层、同像素正负尖峰和缺测点
    ├── test_offline_regression.py      # 数值比对、模式一致性、保护、模板预算与异常恢复
    ├── test_evidence_separation.py    # 条件推演 vs 独立预测零未来读取不变性、溯源分歧与隐藏 static 反例测试
    ├── test_checkpoint_consistency.py # 50 个连续起点自检、截断提示、250Hz 降采样与 4 案例一致性
    ├── test_audit_fixes.py            # 一轮审计回归（零静态内存、扫参一致、断层/回绕、防零增益误判）
    ├── test_round2_audit.py           # 二轮审计回归（中文 UTF-8 截断、生成 C 环绕、SHA256 绑定、防未来泄漏）
    └── test_studio_e2e.py             # C-Python 二进制互通、热编译、4 案例推演与 HTTP API 测试
```

---

## 运行开销与 RAM 预算

模板主要数组包括环形记录、采集和导出各一组快照、146 B 发送缓冲。快照容量取帧数除以快照间隔向上取整后加 2，最少 4 条。每条 128 B。请在工程链接结果中另计控制对象、栈、对齐和其他模块，并确认 DMA 可以访问发送缓冲。

| 记录频率与窗口 | 帧数 | V1 固定 96 B/帧 | V2 五通道 26 B/帧 |
| --- | ---: | ---: | ---: |
| 250 Hz × 2 s | 500 | 59,410 B | 24,410 B |
| 500 Hz × 2 s | 1000 | 106,898 B | 36,898 B |
| 1000 Hz × 3 s | 3000 | 304,018 B | 94,018 B |
| 500 Hz × 5 s | 2500 | 266,258 B | 91,258 B |

### 使用禁忌与工程红线（必读）

1. **严禁在 1kHz 实时控制任务 / 中断中执行导出或整包 CRC16 计算**：`Mandom_ExportStream()` 与 `MandomExport_Poll()` 仅允许在停稳后、低优先级后台任务或调试指令触发时调用。
2. **严禁将环形缓冲区放在函数栈内**：必须使用 `static` 全局静态存储，否则直接栈溢出 HardFault。
3. **未确认完整接收前严禁 Reset 黑匣子**：使用 `MandomExport_ResetV1IfConfirmed()` / `MandomExport_ResetV2IfConfirmed()` 守卫，确保 USB/DMA 失败、PC 重启或断线时现场数据完整保留。
4. **正确理解闭环推演边界**：系统辨识 + RK4 对低维干净动力学（云台单轴、底盘 60J 缓冲能量、达妙 MIT 关节）拟合度高；对于严重打滑、多车高速碰撞等强非线性工况，请以**开环影子重演**为主并结合真车验证。
5. **本地可信调试工具边界**：PC 端通过本地 GCC 编译并加载你编辑的 C 代码，请勿将 HTTP 服务直接暴露到公网。

---

## 验证状态与演进路线

为了避免把“软件仿真通过”误说成“真车验证通过”，以下严格区分当前边界：

### ✅ 已通过本机软件测试与 GCC 15.2 实编译验证
- [x] **V1.0 / V2.0 C99 SDK**：通过 `-std=c99 -O2 -Wall -Wextra -Werror` 严格编译；`MANDOM_ENABLE=0` 生成代码静态 `.bss` / `.data` 为 **0 字节**；
- [x] **原子触发与边界保护**：首帧触发、零补录精确下标（`4` 不偏移）、环形回绕、多故障并发位保留、首次原因锁定；
- [x] **原子落盘早于完成确认 & 真实 C 状态机互通**：严格按 `收齐 → 校验 → 临时文件 fsync + os.replace → 发送 ACK(0xFFFF)` 提交；807 包磁盘满/权限不足/改名失败/取消自动保存/串口短写、完成 ACK 丢失重复末包幂等、PC 中途重启 `NACK(0)` 退回重传、错误会话过滤及“相同末包但前文不同”摘要冲突拦截全部通过真实编译的 `mandom_export.c` 状态机与模拟串口互通测试；
- [x] **回放、条件推演与独立预测证据分离**：区分开环影子回放、沿用历史残差的条件推演与零分叉后实测反馈的独立闭环预测（通过属性访问陷阱代理与极端反馈替换不变性断言），并在报告中展示日志/代码/参数指纹、快照有效性、零状态预热、首次分歧帧与未记录 C `static` 变量失效反例；
- [x] **全新检出一键可复现测试与双平台 CI**：`python tests/run_all_tests.py` 自动检测编译器并在临时目录完成全部 C99 与 Python 测试，零工作区残留；
- [x] **零依赖 3D 机械模型叠影**：纯 JS 解析 `.stl`/`.obj`（底座 + 运动件双槽位、V1/V2 通道绑定、旋转缩放、高面数抽样与 `IndexedDB` 持久化），已在浏览器导入真实 `.obj` + `.stl` 完成红绿叠影验证（仅可视化回放，不做物理仿真）；
- [x] **Checkpoint 与一致性自检**：`2.000s~2.049s` 连续 50 个回放起点 **50/50** 全部通过；4 个内置案例均通过原始算法一致性验证；
- [x] **二轮审计防误导修复**：消除 `identify_plant()` 分叉点后未来数据泄漏、按分析区间隔离时间断层与 `uint32` 回绕检测、中文 UTF-8 1/5/32 通道代码生成实编译、SHA256 改名不变指纹绑定、V2 未记录 P/I/D 不误作 `0` 参与评价、DM4310 `Kp -10%` 越界拦截与全零增益防误判。

- [x] **网页计算可靠性**。C 热编译、自检、推演和扫描使用可取消的独立进程，具备超时及异常退出处理。

### 🚧 待实车/台架联调与后续演进（V1.2 ~ V2.0）
- [ ] **单轴台架 A/B 双组实测（未执行）**：按已交付的 [单轴台架双组验证实验方案](docs/单轴台架双组验证实验方案.md) 接入真实 STM32F407 / H723 + GM6020 台架，实测公布超调、稳定时间、峰值电流、控制周期抖动/WCET 与缺帧统计；
- [ ] **整车多工况验证**：在真实底盘/云台上验证强非线性摩擦、打滑与负载突变下的边界；
- [ ] **目标平台交叉编译 CI**：补齐 `arm-none-eabi-gcc` 与 Keil Arm Compiler 6 自动化编译检查；
- [ ] **实时在线调试**：USB CDC / UART 串口实时波形、在线改参下发确认与一键回滚；
- [ ] **专业示波器进阶**：鼠标滚轮缩放、非均匀真实时间轴、双游标差值、FFT 频谱与 min-max 包络降采样；
- [ ] **持久化**。支持 `.noinit` RAM、看门狗复位恢复、SD 卡与 FRAM 持久化；
- [ ] **复杂控制拓扑与回归集**：串级 PID / 多轴耦合可插拔动力学模型、多故障案例一键回归对比报告。

### 本地一键运行全量回归测试（支持全新 `git clone` 检出直接运行）

```bash
# 跨平台单条命令：自动检查依赖、在临时目录编译运行 3 个 C99 测试，检查禁用构建并运行前端检查和 9 个 Python 回归套件（失败返回非零退出码）
python tests/run_all_tests.py
```

---

## 文档导航

* [架构设计与 RM 工程对齐](docs/架构设计与RM工程对齐.md) —— 结合 RoboMaster 规则与电控痛点的系统设计
* [黑匣子二进制协议规范](docs/黑匣子二进制协议规范.md) —— V1.0 96B、V2.0 自描述、6 阶段流水线、`MCKP` 快照与 `MXPT` v1.2 分包与完成确认
* [车端接入指南](docs/车端接入指南.md) —— STM32 C 板 / H7 / FreeRTOS 接入、可靠导出与禁止隐藏 `static` 状态规范
* [单轴台架双组验证实验方案](docs/单轴台架双组验证实验方案.md) —— A/B 双组盲测规程与空白实测记录表（**状态：未执行**）

---

## 参与贡献

欢迎各高校 RoboMaster / Robocon 战队与嵌入式开发者参与共建：
* **提交 Issue**：反馈 bug、编译兼容问题或提出新功能需求；
* **分享真实故障样本**：欢迎脱敏提交典型的 `.mandom` 黑匣子案例，帮助完善回归测试集与故障识别模板；
* **提交 PR**：当前处于全中文开发阶段，请保持代码注释、文档与 Git 提交说明使用清晰中文，并附带相应回归测试验证。

---

## 开源协议

本项目基于 **MIT License** 开源。如果 **Mandom-Studio** 帮你少熬了一次通宵调车，欢迎点一个 **Star** ⭐ 支持！
