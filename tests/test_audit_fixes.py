"""P0 / P1 / P2 工程审计修复专项回归测试套件。"""

from __future__ import annotations

import base64
import copy
import io
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "studio"))

from blackbox_codec import MandomCheckpoint, MandomFrame, load_mandom_file
from compiler_sandbox import compile_c_algo, find_c_compiler
from demo_generator import SAMPLE_METADATA, SAMPLES_DIR, ensure_all_samples, get_sample_code
from server import MandomHandler, generate_stm32_snippet, generate_v2_snippet
from sim_engine import (
    analyze_timestamps,
    check_replay_consistency,
    identify_plant,
    simulate_counterfactual,
    sweep_parameters,
)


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


def test_codegen_compiles_and_zero_ram() -> None:
    cc = find_c_compiler()
    assert cc is not None
    tmp = ROOT_DIR / "tests" / ".audit_codegen"
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        v1 = generate_stm32_snippet(1, 500, 3, "V1回归")
        v2 = generate_v2_snippet([
            {"name": "throw_tgt", "unit": "deg", "role": 1},
            {"name": "throw_pos", "unit": "deg", "role": 2},
            {"name": "air_press", "unit": "MPa", "role": 6},
        ], 500, 3, "V2回归")
        for tag, src in (("v1", v1), ("v2", v2)):
            cpath = tmp / f"{tag}.c"
            cpath.write_text(src, encoding="utf-8")
            for mode in (1, 0):
                obj = tmp / f"{tag}_{mode}.o"
                res = subprocess.run(
                    [cc, "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror",
                     f"-DMANDOM_ENABLE={mode}", f"-I{ROOT_DIR / 'sdk' / 'c'}",
                     "-c", str(cpath), "-o", str(obj)],
                    capture_output=True, text=True,
                )
                assert res.returncode == 0, f"{tag} ENABLE={mode} 编译失败:\n{res.stderr}"
        print("[PASS] #5/#15a V1 & V2 自动生成 C99 代码实编译通过（ENABLE=1 与 ENABLE=0 均零警告）")
    finally:
        for f in tmp.glob("*"):
            f.unlink(missing_ok=True)
        tmp.rmdir()


def test_sweep_single_parity_and_state_mode() -> None:
    meta = SAMPLE_METADATA["gimbal_crash"]
    hdr, frms = load_mandom_file(SAMPLES_DIR / meta["filename"])
    algo = compile_c_algo(get_sample_code("gimbal_crash"))
    ckpts = hdr.checkpoints or []
    fork = 2025

    single = simulate_counterfactual(
        frms, hdr.sample_rate_hz, hdr.robot_type, algo,
        meta["fixed_params"], fork, "closed_loop",
        checkpoints=ckpts, use_checkpoint=True, scope="select_in_log",
    )
    ranking = sweep_parameters(
        frms, hdr.sample_rate_hz, hdr.robot_type, algo,
        meta["fixed_params"], fork, [meta["fixed_params"]["kp"]], [meta["fixed_params"]["kd"]],
        checkpoints=ckpts, use_checkpoint=True, scope="select_in_log",
    )
    assert len(ranking) == 1
    assert abs(ranking[0]["rmse"] - single["metrics"]["sim_rmse"]) < 1e-6
    assert abs(ranking[0]["overshoot_pct"] - single["metrics"]["sim_overshoot_pct"]) < 1e-6
    assert single["state_info"]["restored_state_mode"] == 2
    print("[PASS] #6/#11b 批量扫参与单次推演数值完全一致，且 state_mode=2 精确恢复")


def test_dm4310_kp_tolerance_catches_10pct_drift() -> None:
    meta = SAMPLE_METADATA["dm4310_mit"]
    hdr, frms = load_mandom_file(SAMPLES_DIR / meta["filename"])
    algo = compile_c_algo(get_sample_code("dm4310_mit"))
    p_drift = copy.deepcopy(meta["buggy_params"])
    p_drift["kp"] *= 0.90  # Kp 降低 10%
    rep = check_replay_consistency(
        frms, hdr.sample_rate_hz, hdr.robot_type, algo, p_drift,
        start_index=0, end_index=len(frms), checkpoints=hdr.checkpoints, use_checkpoint=True,
    )
    assert rep["level"] != "pass", f"DM4310 Kp-10% 不应通过一致性自检: {rep}"
    print(f"[PASS] #8 DM4310 Kp 降低 10% 被正确拦截: level={rep['level']} max_err={rep['cmd_max_err']} N·m ({rep['full_scale_pct']}% FS)")


def test_timestamp_gap_and_wraparound() -> None:
    meta = SAMPLE_METADATA["gimbal_crash"]
    hdr, frms = load_mandom_file(SAMPLES_DIR / meta["filename"])
    algo = compile_c_algo(get_sample_code("gimbal_crash"))

    # 1. 注入 300ms 断层 -> 一致性自检必须 fail
    gapped = copy.deepcopy(frms[:2500])
    for i in range(1200, len(gapped)):
        gapped[i].timestamp_us += 300_000
    rep = check_replay_consistency(
        gapped, hdr.sample_rate_hz, hdr.robot_type, algo, meta["buggy_params"],
        start_index=0, end_index=len(gapped), checkpoints=None, use_checkpoint=False,
    )
    assert rep["time_health"]["gap_count"] == 1
    assert rep["level"] == "fail", f"300ms 断层不应通过一致性自检: {rep}"

    # 2. uint32 微秒计数器自然回绕
    wrap_frms = [
        MandomFrame(timestamp_us=0xFFFFF800),
        MandomFrame(timestamp_us=0xFFFFFBE8),  # +1000us
        MandomFrame(timestamp_us=0x00000000),  # +1048us (回绕!)
        MandomFrame(timestamp_us=0x000003E8),  # +1000us
    ]
    ti = analyze_timestamps(wrap_frms, 0.001)
    assert ti["wrap_count"] == 1 and ti["backward_count"] == 0
    print("[PASS] #10 300ms 断层拦截与 uint32 时间戳回绕展开测试通过")


def test_short_logs_and_zero_gain_guard() -> None:
    meta = SAMPLE_METADATA["gimbal_crash"]
    hdr, frms = load_mandom_file(SAMPLES_DIR / meta["filename"])
    algo = compile_c_algo(get_sample_code("gimbal_crash"))

    # 10 帧 / 25 帧短日志：identify_plant 含 power_model、shadow 正常运行、closed_loop 显式拒判
    for length in (10, 25):
        sub = frms[:length]
        pl = identify_plant(sub, 0.001, hdr.robot_type, length // 2)
        assert "power_model" in pl and not pl["identifiable"]
        sh = simulate_counterfactual(sub, 1000, hdr.robot_type, algo, meta["buggy_params"], 0, "shadow")
        assert len(sh["series"]["cmd_out"]) == length
        assert sh["metrics"]["improved"] is False and sh["metrics"]["verdict_kind"] == "shadow_only"
        try:
            simulate_counterfactual(sub, 1000, hdr.robot_type, algo, meta["buggy_params"], 0, "closed_loop")
            raise AssertionError("短日志 closed_loop 应抛异常")
        except ValueError:
            pass

    # 全零增益防骗分校验
    p_zero = copy.deepcopy(meta["buggy_params"])
    p_zero.update({"kp": 0.0, "ki": 0.0, "kd": 0.0, "kf": 0.0})
    r_zero = simulate_counterfactual(
        frms, hdr.sample_rate_hz, hdr.robot_type, algo, p_zero,
        meta["recommended_fork"], "closed_loop", checkpoints=hdr.checkpoints,
    )
    assert r_zero["metrics"]["improved"] is False
    assert r_zero["metrics"]["verdict_kind"] == "fail"
    print("[PASS] #12/#13 短日志(10/25帧)无崩溃且全零增益被正确判定为退化")


def test_upload_binding_guard() -> None:
    raw = (SAMPLES_DIR / "robocon_catapult_v2.mandom").read_bytes()
    code, resp = _dispatch_post("/api/upload", {
        "filename": "robocon_catapult_v2.mandom",
        "content_b64": base64.b64encode(raw).decode("ascii"),
    })
    assert code == 200 and resp["ok"] and resp["meta"]["binding_verified"] is True

    test_out_dir = Path(os.environ.get("MANDOM_TEST_OUT_DIR") or (ROOT_DIR / "tests"))
    unk = (test_out_dir / "c_sdk_smoke.mandom").read_bytes()
    code2, resp2 = _dispatch_post("/api/upload", {
        "filename": "unknown_robot.mandom",
        "content_b64": base64.b64encode(unk).decode("ascii"),
    })
    assert code2 == 200 and resp2["ok"] and resp2["meta"]["binding_verified"] is False
    assert "未绑定" in resp2["meta"]["binding_warning"]
    print("[PASS] #7 上传日志基线匹配与未绑定告警测试通过")


if __name__ == "__main__":
    ensure_all_samples()
    test_codegen_compiles_and_zero_ram()
    test_sweep_single_parity_and_state_mode()
    test_dm4310_kp_tolerance_catches_10pct_drift()
    test_timestamp_gap_and_wraparound()
    test_short_logs_and_zero_gain_guard()
    test_upload_binding_guard()
    print("=== 全部 P0/P1/P2 审计修复回归测试通过 ===")
