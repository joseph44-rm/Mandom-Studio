"""使用网页生成器的同一份 C99 模板打包，保留原始 SDK 调用方式。"""
import io
from pathlib import Path
import zipfile

SDK = Path(__file__).resolve().parents[1] / "sdk/c"

PUBLIC = """
#ifdef __cplusplus
extern "C" {
#endif
int Mandom_Begin(uint32_t (*us)(void), uint32_t (*ms)(void), MandomAsyncSendFn_t send, void *ctx);
void Mandom_Record(const MandomSample *sample);
void Mandom_Service(int stopped);
void Mandom_Retry(int stopped);
void Mandom_TxDone(void);
void Mandom_TxFailed(void);
void Mandom_Ack(const uint8_t *data, size_t len);
#ifdef __cplusplus
}
#endif
#endif
"""

PORT = """
#if MANDOM_ENABLE
static uint32_t (*clock_us)(void), (*clock_ms)(void);
static MandomAsyncSendFn_t transmit;
static void *context;
static int ready;
uint32_t MandomPort_GetMicros(void) { return clock_us(); }
uint32_t MandomPort_GetMillis(void) { return clock_ms(); }
MandomTxStatus_t MandomPort_AsyncSend(const uint8_t *data, size_t size, void *unused)
{
    (void)unused;
    return transmit(data, size, context);
}
#else
#define ready 0
#endif

int Mandom_Begin(uint32_t (*us)(void), uint32_t (*ms)(void), MandomAsyncSendFn_t send, void *ctx)
{
#if MANDOM_ENABLE
    if (ready || !us || !ms || !send) return -1;
    clock_us = us;
    clock_ms = ms;
    transmit = send;
    context = ctx;
    INIT();
    ready = 1;
    return 0;
#else
    (void)us; (void)ms; (void)send; (void)ctx;
    return -1;
#endif
}

void Mandom_Record(const MandomSample *sample) { if (ready) TICK(sample); }
void Mandom_Service(int stopped) { if (ready && stopped) PREFIXBackgroundPoll(); }
void Mandom_Retry(int stopped) { if (ready && stopped) PREFIXRetryExport(); }
void Mandom_TxDone(void) { if (ready) PREFIXOnTxComplete(); }
void Mandom_TxFailed(void) { if (ready) PREFIXOnTxError(); }
void Mandom_Ack(const uint8_t *data, size_t len) { if (ready) PREFIXOnRxCtrl(data, len); }
"""


def build(code, v2, budget, names):
    prefix = "Mandom_V2_" if v2 else "Mandom_User"
    init = "Mandom_V2_UserInit" if v2 else "Mandom_UserInit"
    sample = "MandomV2Signals_t" if v2 else "MandomUserSignals_t"
    # 头文件中的采样结构与模板共享同一份声明。
    before, marker, body = code.partition("#if !MANDOM_ENABLE")
    if not marker:
        raise ValueError("模板缺少禁用分支")
    header = ('#ifndef MANDOM_APP_H\n#define MANDOM_APP_H\n#include "mandom_config.h"\n'
              + before + f"typedef {sample} MandomSample;\n" + PUBLIC)
    impl = '#include "mandom.h"\n' + marker + body
    impl += PORT.replace("PREFIX", prefix).replace("INIT", init).replace("TICK", init.replace("Init", "Tick"))
    fields = ("\n".join(f"    s.values[{i}] = 0.0f; /* 通道 {i} */" for i in range(len(names)))
              if v2 else "    s.target = 0; s.measure = 0; s.rate = 0; s.cmd_out = 0;")
    example = """#include "mandom.h"

/* 在系统初始化时调用一次 Mandom_Begin(us, ms, send, context)，返回零才表示启用成功。 */
void example_record(int mark)
{
    MandomSample s = {0};
""" + fields + """
    /* 替换上面的占位值。填写完整的执行前状态后才设置 s.has_state = 1。 */
    s.manual_trig = mark != 0;
    Mandom_Record(&s);
}

void example_background(int stopped) { Mandom_Service(stopped); }
"""
    readme = f"""Mandom Studio · C99 接入

{budget['ram_hint']}

1. 将 Mandom 和 Mandom/core 加到头文件搜索路径，编译 mandom.c 和 core 中的三个 .c 文件。example.c 只作参考，不要再重复添加旧 SDK 或网页单文件模板。
2. 在 mandom_config.h 配置适合本工程的临界区，或保证采集与后台串行执行。将中断通知转交同一任务处理，避免与采集并发修改状态。所有源文件统一使用 MANDOM_ENABLE=0 可关闭功能。
3. 包含 mandom.h，初始化时调用一次 Mandom_Begin(us, ms, send, context)。us 与 ms 返回 uint32_t 的微秒和毫秒计数。send 的签名见 core/mandom_export.h 中的 MandomAsyncSendFn_t。无端口、重复初始化或禁用返回 -1。
4. 参照 example.c，控制步后填写 MandomSample，调用 Mandom_Record(&s)。使用同一控制拍的输入和输出。需要快照时另存本拍执行前的积分、历史量、tick、模式及 user_mem，再设置 has_state=1。只采波形时保留 0。人工触发把本拍 manual_trig 置 1。V1 底盘 referee_status 用 0 未收到、1 有效、2 过期。
5. 停稳后在后台周期调用 Mandom_Service(stopped)。stopped 由业务层判定，运动时传 0。发送返回 MANDOM_TX_OK 后端口只回调一次 Mandom_TxDone 或 Mandom_TxFailed。BUSY 和 ERROR 不回调。每收到完整的 18 字节控制帧调用 Mandom_Ack(data, len)。导出失败保留冻结记录，停稳后手动调用 Mandom_Retry(1)。
6. 配合支持 MXPT 1.2 确认的 Studio。检查链接内存、DMA 可达性、时钟和控制周期后再接入设备。

通道顺序
""" + ("\n".join(f"values[{i}]  {name}" for i, name in enumerate(names)) if v2 else "V1 固定字段，见 mandom.h")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(SDK.iterdir()):
            if path.suffix not in (".h", ".c"):
                continue
            content = path.read_bytes()
            if path.name == "mandom_blackbox.h":
                content = b'#include "../mandom_config.h"\n' + content
            z.writestr("Mandom/core/" + path.name, content)
        for name, text in {"mandom.h":header, "mandom.c":impl, "example.c":example,
                           "mandom_config.h":CONFIG, "README.txt":readme}.items():
            z.writestr("Mandom/" + name, text)
    return output.getvalue()


CONFIG = """#ifndef MANDOM_CONFIG_H
#define MANDOM_CONFIG_H
#ifndef MANDOM_ENABLE
#define MANDOM_ENABLE 1
#endif
/* 并发接入时在此定义 MANDOM_ENTER_CRITICAL() 和 MANDOM_EXIT_CRITICAL()。
 * 默认不加锁，只适用于串行调用。 */
#endif
"""
