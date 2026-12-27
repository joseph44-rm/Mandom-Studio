"""第二轮 P0/P1/P2 深度审计专项回归测试套件。"""

from __future__ import annotations

import base64
import copy
import io
import json
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "studio"))

from blackbox_codec import MandomCheckpoint, decode_mandom, load_mandom_file
from compiler_sandbox import compile_c_algo, find_c_compiler
from demo_generator import SAMPLE_METADATA, SAMPLES_DIR, ensure_all_samples, get_sample_code
from server import MandomHandler, generate_stm32_snippet, generate_v2_snippet
from sim_engine import check_replay_consistency, identify_plant


def _dispatch_post(path: str, payload: dict) -> tuple[int, dict]:
    body = json.dumps(payload).encode("utf-8")
    req = (
        f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1:19660\r\n"
        f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("utf-8") + body

    class _Sock:
        def __init__(self, b: bytes) -> None:
            self._r = io.BytesIO(b)
            self._w = io.BytesIO()
        def makefile(self, mode: str, *a, **k):
            return self._r if "r" in mode else self._w
        def sendall(self, d: bytes) -> None:
            self._w.write(d)

    sock = _Sock(req)
    MandomHandler(sock, ("127.0.0.1", 50000), object())
    head, out = sock._w.getvalue().split(b"\r\n\r\n", 1)
    code = int(head.split(b"\r\n", 1)[0].decode().split()[1])
    return code, json.loads(out.decode("utf-8"))


def test_p0_2_real_generated_c_ring_wrap_and_ckpt_sync() -> None:
    """真正编译并运行 generate_stm32_snippet() 生成的 C 代码，验证回绕后过期快照被过滤且 user_mem[8] 完整保留。"""
    cc = find_c_compiler()
    assert cc is not None
    tmp = ROOT_DIR / "tests" / ".r2_wrap"
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        # 使用 1000Hz * 1s（实际最小 200 帧），在测试 harness 里模拟 450 帧回绕触发导出
        gen_code = generate_stm32_snippet(1, 200, 1, "回绕同步实测")
        harness = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <stdint.h>
#include <stddef.h>
#include "mandom_blackbox.h"
#include "mandom_export.h"

static uint32_t g_now_us = 0u;
static uint32_t g_now_ms = 0u;
uint32_t MandomPort_GetMicros(void) { return g_now_us; }
uint32_t MandomPort_GetMillis(void) { return g_now_ms; }
MandomTxStatus_t MandomPort_AsyncSend(const uint8_t *buf, size_t len, void *ctx) {
    (void)buf; (void)len; (void)ctx; return MANDOM_TX_OK;
}
""" + gen_code + r"""
int main(void) {
    Mandom_UserInit();
    /* 推进 340 帧（超出 200 帧环形容量，发生回绕！），第 270 帧触发，补录 50 帧后于 320 冻结 */
    for (uint32_t i = 0; i < 340u; ++i) {
        g_now_us = i * 5000u;
        g_now_ms = i * 5u;
        MandomUserSignals_t sig;
        memset(&sig, 0, sizeof(sig));
        sig.algo_tick = i;
        sig.state_mode = 2u;
        sig.integral = (double)i * 0.5;
        for (int u = 0; u < 8; ++u) sig.user_mem[u] = (double)(i * 10u + (uint32_t)u);
        if (i == 270u) sig.motor_current = 16200; /* 触发过流 */
        Mandom_UserTick(&sig);
    }
    assert(Mandom_IsFrozen(&g_blackbox) == 1);
    uint32_t valid_ck = collect_valid_ckpts_v1();
    uint32_t oldest_idx = (g_blackbox.count < g_blackbox.capacity) ? 0u : g_blackbox.write_idx;
    uint32_t ts_min = g_blackbox.buffer[oldest_idx].timestamp_us;
    uint32_t newest_idx = (oldest_idx + g_blackbox.count - 1u) % g_blackbox.capacity;
    uint32_t ts_max = g_blackbox.buffer[newest_idx].timestamp_us;
    assert(valid_ck > 0u);
    /* 验证所有导出的快照严格落在保留帧窗口 [ts_min, ts_max] 内且按时间递增，user_mem[8] 完整保留 */
    for (uint32_t k = 0; k < valid_ck; ++k) {
        assert(g_ckpts_export[k].timestamp_us >= ts_min);
        assert(g_ckpts_export[k].timestamp_us <= ts_max);
        if (k > 0u) assert(g_ckpts_export[k].timestamp_us >= g_ckpts_export[k - 1u].timestamp_us);
        uint32_t orig_i = g_ckpts_export[k].timestamp_us / 5000u;
        assert(g_ckpts_export[k].user_mem[7] == (double)(orig_i * 10u + 7u));
    }
    /* 确保窗口外的早期快照（i=0..110）全部被过滤掉 */
    assert(g_ckpts_export[0].timestamp_us >= ts_min);
    printf("[PASS] P0-2 生成C代码回绕验证通过: valid_ck=%u ts_min=%u ts_max=%u first_ck=%u\n",
           (unsigned)valid_ck, (unsigned)ts_min, (unsigned)ts_max, (unsigned)g_ckpts_export[0].timestamp_us);
    return 0;
}
"""
        src = tmp / "wrap_harness.c"
        exe = tmp / "wrap_harness.exe"
        src.write_text(harness, encoding="utf-8")
        r = subprocess.run([
            cc, "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror",
            f"-I{ROOT_DIR / 'sdk' / 'c'}",
            str(ROOT_DIR / "sdk" / "c" / "mandom_blackbox.c"),
            str(ROOT_DIR / "sdk" / "c" / "mandom_schema.c"),
            str(ROOT_DIR / "sdk" / "c" / "mandom_export.c"),
            str(src), "-o", str(exe), "-lm",
        ], capture_output=True, text=True)
        assert r.returncode == 0, f"harness 编译失败:\n{r.stderr}"
        run_r = subprocess.run([str(exe)], capture_output=True, text=True)
        assert run_r.returncode == 0, f"harness 运行失败:\n{run_r.stderr}"
        print(run_r.stdout.strip())
    finally:
        for f in tmp.glob("*"):
            f.unlink(missing_ok=True)
        tmp.rmdir()


def test_p0_3_and_p2_9_chinese_codegen_and_fault_map() -> None:
    cc = find_c_compiler()
    assert cc is not None
    tmp = ROOT_DIR / "tests" / ".r2_utf8"
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        cases = [
            ("v1_zh", generate_stm32_snippet(1, 500, 3, "步兵云台自瞄超长中文场景名测试溢出保护")),
            ("v2_1ch", generate_v2_snippet([{"name": "左前轮目标转速", "unit": "转/分", "role": 1}], 500, 3, "单通道中文")),
            ("v2_5ch", generate_v2_snippet([
                {"name": "左前轮目标转速", "unit": "rad/s", "role": 1},
                {"name": "左前轮目标转速", "unit": "rad/s", "role": 2},
                {"name": '右前"转义\\测试\n', "unit": "N·m", "role": 4},
                {"name": "气压", "unit": "MPa", "role": 6},
                {"name": "超长超长超长通道名", "unit": "毫伏单位", "role": 0},
            ], 500, 3, "五通道中文极限测试")),
            ("v2_32ch", generate_v2_snippet([{"name": f"电机{i}电流反馈", "unit": "mA", "role": 0} for i in range(32)], 500, 2, "32通道极限")),
        ]
        for name, code in cases:
            if name == "v2_5ch":
                # 确认 P0-3 完整故障映射而非全映射到过流
                assert "MANDOM_TRIG_POWER_CUTOFF" in code
                assert "MANDOM_TRIG_POWER_BUFFER" in code
                assert "MANDOM_TRIG_VISION_JUMP" in code
                assert "MANDOM_TRIG_GYRO_SPIKE" in code
                assert "MANDOM_TRIG_MANUAL" in code
            cpath = tmp / f"{name}.c"
            obj = tmp / f"{name}.o"
            cpath.write_text(code, encoding="utf-8")
            r = subprocess.run([
                cc, "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror",
                f"-I{ROOT_DIR / 'sdk' / 'c'}", "-c", str(cpath), "-o", str(obj),
            ], capture_output=True, text=True)
            assert r.returncode == 0, f"{name} 编译失败:\n{r.stderr}"
        print("[PASS] P0-3/P2-9 V2 完整故障映射与中文 UTF-8（1/5/32通道/重复名/转义）实编译全部通过")
    finally:
        for f in tmp.glob("*"):
            f.unlink(missing_ok=True)
        tmp.rmdir()


def test_p1_4_rename_invariant_sha256_binding() -> None:
    raw = (SAMPLES_DIR / "robocon_catapult_v2.mandom").read_bytes()
    code, resp = _dispatch_post("/api/upload", {
        "filename": "completely_renamed_abc.mandom",
        "content_b64": base64.b64encode(raw).decode("ascii"),
    })
    assert code == 200 and resp["ok"]
    assert resp["meta"]["binding_verified"] is True
    assert resp["meta"]["binding_mode"] == "content_sha256"

    # 验证未改动的原参数自检 RMSE 极低
    c2, vresp = _dispatch_post("/api/verify_replay", {
        "sample_id": resp["sample_id"],
        "start_index": 0,
        "params": resp["meta"]["buggy_params"],
        "code": resp["code"],
    })
    assert c2 == 200 and vresp["report"]["level"] == "pass" and vresp["report"]["cmd_rmse"] < 0.05
    # P1-5: V2 未记录的 P/I/D 分量不得当作 0 参与误差计算！
    assert vresp["report"]["has_pid_terms"] is False
    assert vresp["report"]["p_rmse"] is None and vresp["report"]["i_rmse"] is None and vresp["report"]["d_rmse"] is None
    print("[PASS] P1-4/P1-5 改名不改变 SHA256 基线且 V2 未记录 P/I/D 显示为 None 不误报")


def test_p1_6_and_p1_7_time_scope_and_no_future_leak() -> None:
    meta = SAMPLE_METADATA["gimbal_crash"]
    hdr, frms = load_mandom_file(SAMPLES_DIR / meta["filename"])
    algo = compile_c_algo(get_sample_code("gimbal_crash"))

    # P1-6: 区间外 (frame 100) 注入 300ms 断层，检查 [1000, 2000) 不受影响！
    gapped = copy.deepcopy(frms)
    for i in range(100, len(gapped)):
        gapped[i].timestamp_us += 300_000
    rep = check_replay_consistency(
        gapped, hdr.sample_rate_hz, hdr.robot_type, algo, meta["buggy_params"],
        start_index=1000, end_index=2000, checkpoints=None, use_checkpoint=True, scope="select_in_log",
    )
    assert rep["time_health"]["gap_count"] == 0, f"区间外断层不应污染当前区间: {rep}"

    # P1-7: 修改分叉点 >= fork_idx 的全部数据为极端脏值，分叉点前的辨识参数必须完全不变！
    fork = 1200
    p_orig = identify_plant(frms, 0.001, hdr.robot_type, fork)
    corrupted = copy.deepcopy(frms)
    for i in range(fork, len(corrupted)):
        corrupted[i].cmd_out = 999999.0
        corrupted[i].rate = -88888.0
        corrupted[i].measure = 77777.0
    p_mod = identify_plant(corrupted, 0.001, hdr.robot_type, fork)
    assert p_orig["a"] == p_mod["a"] and p_orig["b"] == p_mod["b"] and p_orig["c"] == p_mod["c"]
    assert p_orig["r2"] == p_mod["r2"]

    # fork_index=0 时禁止使用未来数据辨识
    p_zero = identify_plant(frms, 0.001, hdr.robot_type, 0)
    assert p_zero["identifiable"] is False

    # P0-2 Python 侧：过期窗口外快照不得被当作精确快照
    stale_ck = [MandomCheckpoint(timestamp_us=0, integral=99.0)]
    sub = frms[1000:2000]
    rs = check_replay_consistency(
        sub, hdr.sample_rate_hz, hdr.robot_type, algo, meta["buggy_params"],
        start_index=0, end_index=len(sub), checkpoints=stale_ck, use_checkpoint=True, scope="select_in_log",
    )
    assert rs["state_info"]["source"] == "cold_warmup_full"
    print("[PASS] P1-6/P1-7/P0-2 区间时间隔离、无未来数据泄漏与过期快照拒绝全部通过")


if __name__ == "__main__":
    ensure_all_samples()
    test_p0_2_real_generated_c_ring_wrap_and_ckpt_sync()
    test_p0_3_and_p2_9_chinese_codegen_and_fault_map()
    test_p1_4_rename_invariant_sha256_binding()
    test_p1_6_and_p1_7_time_scope_and_no_future_leak()
    print("=== 全部第二轮深度审计测试通过 ===")
