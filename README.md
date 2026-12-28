<div align="center">

<img src="studio/web/icon.svg" alt="Mandom-Studio Logo" width="76" height="76" />

# Mandom-Studio（曼达姆）

**面向 RoboMaster / Robocon 的嵌入式黑匣子与离线调参工作台**

[![Protocol](https://img.shields.io/badge/Protocol-MNDM%20V1%2FV2%20%7C%20MXPT%20v1.2-52b086.svg)](#路径-c比赛进阶版完整-c99-接入包--可靠收包)
[![SDK](https://img.shields.io/badge/SDK-C99%20Lite%20单头文件%20%7C%20Zero--Malloc-629ed4.svg)](#路径-b5-分钟上车极简-3-行接入)
[![Python](https://img.shields.io/badge/Studio-Python%203.10%2B%20Stdlib-c9a24b.svg)](#1-启动工作台30-秒)
[![License](https://img.shields.io/badge/License-MIT-71717a.svg)](#开源协议)

[快速启动](#1-启动工作台30-秒) · [三条上手路径](#2-三条上手路径按需要选) · [界面操作速查](#3-调试台常用操作速查) · [注意事项与边界](#4-使用前必看的-4-条边界) · [验证状态](#5-当前验证状态与测试命令) · [文档导航](#文档导航)

</div>

> 车跑起来炸车没留底？改个参数要“编译-烧录-搬车-再试”？  
> **Mandom-Studio** 帮你把 **VOFA+ / CSV 日志** 或 **车端 5 秒黑匣子** 拉进电脑，在独立工作台里**看清多通道波形、做免编译 PID 输出对比、或在绑定源码后改 C 代码重演**。  
> *(当前为全中文开发阶段；灵感来自《JOJO》替身 Mandom——倒流 6 秒，留住现场，改写结果。)*

---

## 1. 启动工作台（30 秒）

**只需要 Python 3.10+**（核心看波与「快速 PID」零第三方依赖，**不需要安装 GCC**）。

* **Windows**：双击根目录 [`启动工作台.bat`](启动工作台.bat)（自动打开独立窗口，默认端口 `19660`）。
* **命令行**：
  ```bash
  git clone https://github.com/joseph44-rm/Mandom-Studio.git
  cd Mandom-Studio
  python studio/server.py
  ```
* **可选依赖**：
  * `gcc` / `clang`（如 CLion 自带 MinGW）：仅在需要**改自定义 C 代码热编译推演**时用到；
  * `pip install pyserial`：仅在需要工作台左侧 **【收黑匣子】** 直连 COM 口收包时用到。

> 没接车也能玩：打开后直接点【启动台】里的 **4 个内置案例**（云台甩头 / 底盘超功率断电 / 达妙 MIT 关节 / Robocon 抛射机构）。  
> 更新代码后若端口上挂着旧后端，顶栏会直接提示 **“后端版本较旧，请重启工作台”**，关掉黑框重开即可。

---

## 2. 三条上手路径（按需要选）

### 路径 A：零改车端 — 拖入 VOFA+ / CSV 看波 & 快速调 PID（最快）

适合**手头已经有日志**、不想改 STM32 代码、也不想装编译器的场景。

1. 在 VOFA+ 或串口助手中把数据存成 `.csv` / `.tsv`（**避坑**：VOFA+ 右上角相机是截图，不是 CSV；`FireWater` 若带 `pid:` 前缀请先删掉前缀，保留纯数字列）。
2. 直接把文件**拖进工作台窗口**（或点顶栏「打开日志 / 工程」）。
3. 在导入弹窗里确认：
   * **首行为通道名称**：VOFA+ 纯数字表**不勾选**；自己写了表头就勾选；
   * **时间列与单位**：有时间列选单位（`s / ms / us`）；没有时间列就填**真实发送频率 Hz**（无时间列无法识别漏拍）。
4. 点 **「查看波形」** 进入【调试台】。如果各通道量级相差很大（比如计数 `80万` vs 角度 `6.28`），点工具条的 **`归一化`** 或 **`分轨`** 即可看清全部曲线。
5. 想试调 PID 参数：切右侧 **`快速 PID`** Tab → 下拉选目标 / 反馈 / 速率 / 输出 → 点 **「估算初值」**（从历史输出自动拟合起点）→ 改 `Kp / Ki / Kd` → 点 **「计算输出对比」**，新输出曲线会直接叠画在示波器上。

---

### 路径 B：5 分钟上车 — 极简 3 行接入（日常调车推荐）

适合**第一次接入 STM32**、只想要“出事冻结 + 导出波形”的电控同学。  
工作台点左侧 **【接真车】 → 默认「极简 3 行」 → 下载 [`mandom_lite.h`](sdk/c/mandom_lite.h)**，**只需放 1 个头文件进工程**（零额外 `.c`、无需 DMA 完成回调或 ACK 状态机）：

```c
#include "mandom_lite.h"

/* 1) 声明静态环形黑匣子：实例名, 通道数, 总帧数(如 5s), 采样频率(Hz) */
MANDOM_LITE_DEF(g_bb, 4, 5000, 1000);

/* 2) 控制环末尾塞一行：trig_fault 非 0 时自动冻结（保留前 80% + 后 20%） */
void Control_Step(uint32_t now_us, float target, float measure, float gyro, float out, uint16_t trig_fault)
{
    const float v[4] = { target, measure, gyro, out };
    g_bb_Push(now_us, v, trig_fault);
}

/* 3) 停稳后单向导出（严禁在 1kHz 中断中调用！） */
static int uart_write(const uint8_t *buf, size_t len, void *ctx)
{
    (void)ctx;
    return (HAL_UART_Transmit(&huart1, (uint8_t *)buf, (uint16_t)len, 100) == HAL_OK) ? 0 : -1;
}

void Dump_When_Stopped(void)
{
    if (!g_bb_IsFrozen()) return;
    static const char *const names[4] = { "target", "measure", "gyro", "out" };
    if (g_bb_DumpCSV(uart_write, NULL, names) == 0) g_bb_Reset();
    /* 也可改用 g_bb_DumpV2(...) 直接导出带单位与 CRC16 的 .mandom 文件 */
}
```

* 正式比赛不想录波，编译宏加 **`-DMANDOM_ENABLE=0`**，静态缓冲区直接归零（**0 字节 RAM**）。
* 导出后把 CSV 或 `.mandom` 直接拖进工作台即可回看。

---

### 路径 C：比赛进阶版 — 完整 C99 接入包 + 可靠收包 + 改代码推演

适合需要**异步 DMA 导出、防丢防误删保护、Checkpoint 状态快照、或改自定义 C 代码重演**的进阶调试。

1. **下载接入包**：左侧 **【接真车】 → 选 `V1.0 标准`（96 B/帧，含完整 RM 电机/IMU/视觉/裁判字段）或 `V2.0 自定义`（1~32 通道，5 通道仅 26 B/帧）→ 下载 C99 接入包 ZIP**，按包内 `README.txt` 接入 `Mandom_Begin / Mandom_Record / Mandom_Service`（需完整记录本拍执行前状态后才置 `has_state=1`）。
2. **可靠收包**：插上 USB / 串口 → 打开左侧 **【收黑匣子】**（或运行 `python studio/serial_receiver.py --port COM5 --baud 921600`）。协议采用 **`MXPT v1.2` 四阶段提交**：`收齐 → CRC16 校验 → 原子落盘（fsync + os.replace）→ 发送 18B ACK(0xFFFF)`，未落盘确认前**绝不清零车端数据**；断线/重传/磁盘满均保留车端原件。
3. **绑定工程并自检**：点顶栏 **「绑定工程」** → 映射通道并填入含 `Mandom_AlgoStep` 的 C 源码与记录时参数 → 点 **「自检」**（至少 5 帧吻合且无分歧，才会解锁推演与扫参）。
4. **三种推演模式（证据严格分开）**：
   * **开环影子回放**：固定历史输入重跑新代码，零模型误差，最适合核对控制输出变化；
   * **条件闭环推演**：仅用分叉前数据辨识低阶线性模型，分叉后**沿用历史反算残差**（可能包含未建模非线性或接触力）；
   * **独立闭环预测**：分叉后**零实测反馈、零残差注入**，只推进分叉前拟合的线性模型。
5. **保存复用**：点 **「保存工程」** 下载 `.mandomproj`，下次双击/拖入即可还原日志、源码、参数、分叉点和游标（**注意**：仅打开来源可信的工程文件，里面含本地 C 代码）。

---

## 3. 【调试台】常用操作速查

| 操作 | 作用 |
| :--- | :--- |
| **滚轮 / 拖拽 / 「全览」** | 在鼠标位置缩放时间轴、左右平移、一键恢复全程视图 |
| **「设 A」「设 B」或 `Shift/Alt + 单击`** | 双游标测量两点时间差 `Δt`、`1/Δt` 和通道幅值差 `Δ(B−A)` |
| **「归一化」 / 「分轨」** | 解决量级悬殊曲线被压扁：各通道独立缩放到 0~100%，或上下分栏绘制（悬停仍显示真实物理值） |
| **点击通道标签 / 双击 / 「全显」** | 单击开关某条曲线，**双击单独聚焦（Solo）**，点「全显」全部恢复 |
| **「3D 模型」按钮** | 导入零依赖 `.stl` / `.obj`（底座 + 运动件），直观叠影“红（历史）vs 绿（推演）”（仅外观回放） |
| **「设为分叉点」** | 将当前播放头设为平行宇宙起点（蓝短线标示 `MCKP` 快照位置） |

---

## 4. 使用前必看的 4 条边界

1. **黑匣子记的是“运行数据”，不是源代码**：STM32 里只有机器码，没有 `.c` 源码；导出的 `.mandom` / CSV 只含数值快照，改代码重演需要在电脑端【绑定工程】放进你自己的 `.c` 文件。
2. **当前车端用易失 SRAM，掉电会丢**：支持异常触发冻结（前 80% + 后 20%），暂不支持主控突然断电后从 Flash/SD 卡恢复。
3. **严禁在 1kHz 控制中断里做导出或整包 CRC**：`DumpCSV` / `DumpV2` / `Mandom_Service` 都必须在停稳后的低优先级后台任务里调用；环形缓冲必须用 `static` 全局数组，别放栈上。
4. **离线推演不是真车保证**：快速 PID 是固定历史输入开环对比；闭环推演基于低阶线性辨识，对强打滑、碰撞、间隙等非线性因素不准确。**任何改完的参数，上车前务必先限幅、在台架/低速下复测。**

---

## 5. 当前验证状态与测试命令

* **已在本机软件 + GCC 15.2 实编译验证**：`mandom_lite.h`（`MANDOM_ENABLE=1/0`、回绕精确触发、CSV 与 V2 互通）、完整 V1/V2 SDK 与 `MXPT v1.2` 原子落盘/重传/篡改拦截、免编译 `quick_pid.py`、CSV/VOFA+ 导入与 `.mandomproj` 自检门禁、真实时间轴双游标、独立进程热编译隔离与证据分离。
* **尚未完成（欢迎实板反馈）**：**真实 STM32 台架 A/B 实测**（已备好 [单轴台架双组验证实验方案](docs/单轴台架双组验证实验方案.md)，状态：**未执行**）、目标板交叉编译 CI（`arm-none-eabi-gcc` / Keil AC6）、车端掉电持久化、免 Python 单文件 `.exe` 打包。

```bash
# 全新检出可直接一键跑完所有 C99 与 11 组 Python 回归测试（使用临时目录，不污染工作区）
python tests/run_all_tests.py
```

---

## 同类开源工具简表

完整依据基于公开文档整理，未找到公开证据的项目标为 **`未核实`**（完整细节见仓库文档）：

| 项目 | 触发记录 | 掉电恢复 | 历史重跑算法 | 快照恢复状态 | 模型推演 | 实车复测 | 3D 显示 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| [AdvantageKit](https://docs.advantagekit.org/workflows/traditional-replay/) + [AdvantageScope](https://docs.advantagescope.org/tab-reference/3d-field/) | 全量周期记录；MCU 环形触发 **未核实** | **未核实** | 支持 | **未核实** | 接入 WPILib 仿真；日志自动辨识 **未核实** | 支持（FRC） | 支持（3D Ghost） |
| [HIL Flight-Control Testbed](https://github.com/tunishi/hil-flight-testbed) | PC 端注入记录；板载环形 **未核实** | **未核实** | 支持 | **未核实** | 支持（FlightGear/JSBSim） | 板载 HIL 已公开；实飞 **未核实** | 支持 |
| [CAT_BSP (`H7_BSP`)](https://github.com/MermaidFAR/H7_BSP) | 支持（FlashDB + 冻结） | 支持复位保留 | **未核实** | 离线重跑快照 **未核实** | 在线 RLS 辨识；PC 推演 **未核实** | 支持（DM-MC02） | **未核实** |
| [Scrutiny Debugger](https://scrutinydebugger.com/guide-introduction.html) | 支持（MCU 环形前后窗） | **未核实** | **未核实** | **未核实** | **未核实** | 支持 | **未核实** |
| [FPVPIDlab](https://github.com/eddycek/fpvpidlab) | 依赖 Betaflight Blackbox | 依赖飞控介质 | 重跑飞控源码 **未核实** | 仅参数快照 | 支持（反卷积/what-if） | 支持（双架次） | **未核实** |
| [Robot Black Box](https://github.com/Anushkas-333/robot-blackbox) | 支持（ESP32-S3） | 支持受控复位恢复 | 支持输入回放基准 | **未核实** | 仅碰撞评分模型 | 实板测试日志已公开 | **未核实** |
| **Mandom-Studio** | 支持（GCC 验证） | **不支持车端掉电恢复**（仅 PC 原子落盘后确认） | 支持（含免编译 PID） | 支持（仅显式 `MCKP` 字段） | 支持（低阶线性，证据分离） | **尚未执行**（待台架实测） | 支持（零依赖叠影） |

---

## 目录结构速览

```text
Mandom-Studio/
├── 启动工作台.bat                     # Windows 一键启动
├── sdk/c/
│   ├── mandom_lite.h                  # 极简单头文件版（日常 3 行接入，推荐先试）
│   ├── mandom_blackbox.h / .c         # V1.0 96B 定长黑匣子 + MCKP 快照
│   ├── mandom_schema.h / .c           # V2.0 自描述自定义通道 SDK
│   ├── mandom_export.h / .c           # MXPT v1.2 异步可靠分包导出状态机
│   ├── mandom_algo_api.h              # 车端与 PC 同源控制算法接口
│   └── examples/                      # 4 个参考控制算法与隐藏 static 失效反例
├── studio/                            # Python 后端（server / quick_pid / csv_log / projects / sdk_bundle / reliable_rx / serial_receiver / sim_engine / analysis_worker）+ web/ 前端
├── samples/                           # 4 份内置 .mandom 样本
├── docs/                              # 中文协议规范、接入指南与台架方案
└── tests/                             # 一键跨平台 C99 + JS + Python 回归套件（run_all_tests.py）
```

## 文档导航

* [车端接入指南](docs/车端接入指南.md) —— STM32 / FreeRTOS 接入、DMA 可靠导出与避免隐藏 `static` 状态
* [黑匣子二进制协议规范](docs/黑匣子二进制协议规范.md) —— V1.0 / V2.0 / `MCKP` / `MXPT v1.2` 字节布局与兼容说明
* [架构设计与 RM 工程对齐](docs/架构设计与RM工程对齐.md) —— 结合 RoboMaster 规则与电控痛点的设计思路
* [单轴台架双组验证实验方案](docs/单轴台架双组验证实验方案.md) —— 实板 A/B 组盲测规程与记录表（**状态：未执行**）

## 开源协议

基于 **MIT License** 开源，全中文开发，欢迎提交 Issue、脱敏故障样本与 PR！
