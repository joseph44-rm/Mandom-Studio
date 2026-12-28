"""Mandom-Studio PC 端全链路自动化测试（C-Python 互通、热编译、辨识、闭环推演与 HTTP API）。"""

from __future__ import annotations

import base64
import io
import json
import os
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
TEST_OUT_DIR = Path(os.environ.get("MANDOM_TEST_OUT_DIR") or (ROOT_DIR / "tests"))
sys.path.insert(0, str(ROOT_DIR / "studio"))

from blackbox_codec import load_mandom_file
from compiler_sandbox import compile_c_algo, get_compiler_info
from demo_generator import SAMPLE_METADATA, SAMPLES_DIR, ensure_all_samples, get_sample_code
from sim_engine import simulate_counterfactual, sweep_parameters
from server import MandomHandler


class _FakeSocket:
    def __init__(self, raw_req: bytes) -> None:
        self._rfile = io.BytesIO(raw_req)
        self._wfile = io.BytesIO()

    def makefile(self, mode: str, *args, **kwargs):
        return self._rfile if "r" in mode else self._wfile

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    def raw_response(self) -> bytes:
        return self._wfile.getvalue()


def _dispatch_http(method: str, path: str, body_obj: dict | None = None) -> tuple[int, bytes]:
    body = json.dumps(body_obj).encode("utf-8") if body_obj is not None else b""
    req = (
        f"{method} {path} HTTP/1.1\r\n"
        f"Host: 127.0.0.1:8765\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("utf-8") + body
    sock = _FakeSocket(req)
    MandomHandler(sock, ("127.0.0.1", 50000), object())
    raw = sock.raw_response()
    head, payload = raw.split(b"\r\n\r\n", 1)
    status_line = head.split(b"\r\n", 1)[0].decode("ascii")
    status_code = int(status_line.split(" ")[1])
    return status_code, payload


def test_c_sdk_binary_interop() -> None:
    c_file = TEST_OUT_DIR / "c_sdk_smoke.mandom"
    assert c_file.exists(), f"缺少 C SDK 自检生成的 {c_file}（请先运行 python tests/run_all_tests.py）"
    hdr, frms = load_mandom_file(c_file)
    assert hdr.frame_count == 200
    assert hdr.trigger_index == 159
    assert frms[0].timestamp_us == 141000
    assert frms[159].fault_flags != 0
    print(f"[PASS] C SDK V1.0 <-> Python 二进制协议字节级互通校验通过: {hdr.scene_name}")

    v2_file = TEST_OUT_DIR / "robocon_schema_smoke.mandom"
    assert v2_file.exists(), "缺少 V2.0 自定义通道 C SDK 自检文件"
    vhdr, vfrms = load_mandom_file(v2_file)
    assert vhdr.version == 0x0200 and vhdr.frame_size == 26
    assert len(vhdr.channels) == 5
    assert vhdr.channels[0].name == "throw_tgt" and vhdr.channels[4].unit == "MPa"
    assert len(vfrms) == 250 and len(vfrms[0].custom_values) == 5
    print(f"[PASS] C SDK V2.0 自定义通道 <-> Python 互通校验通过: {vhdr.scene_name} ({[c.name for c in vhdr.channels]})")


def test_simulation_all_three_cases() -> None:
    cc = get_compiler_info()
    assert cc["available"], f"未检测到可用 GCC: {cc}"
    print(f"[PASS] 检测到可用 C 编译器: {cc['version']}")

    ensure_all_samples()
    for sid, meta in SAMPLE_METADATA.items():
        hdr, frms = load_mandom_file(SAMPLES_DIR / meta["filename"])
        algo = compile_c_algo(get_sample_code(sid))
        r_bug = simulate_counterfactual(
            frms, hdr.sample_rate_hz, hdr.robot_type, algo,
            meta["buggy_params"], meta["recommended_fork"], "closed_loop",
        )
        r_fix = simulate_counterfactual(
            frms, hdr.sample_rate_hz, hdr.robot_type, algo,
            meta["fixed_params"], meta["recommended_fork"], "closed_loop",
        )
        r_shadow = simulate_counterfactual(
            frms, hdr.sample_rate_hz, hdr.robot_type, algo,
            meta["fixed_params"], meta["recommended_fork"], "shadow",
        )
        print(f"  [{sid}] 辨识 R²={r_fix['plant']['r2']:.4f} | 原版RMSE={r_bug['metrics']['sim_rmse']} -> 修复RMSE={r_fix['metrics']['sim_rmse']}")
        print(f"    结论: {r_fix['metrics']['verdict']}")
        if sid == "chassis_power":
            assert r_bug["metrics"]["sim_cutoffs"] > 0, "原版底盘应触发断电"
            assert r_fix["metrics"]["sim_cutoffs"] == 0, "修复版底盘不应断电"
            assert r_fix["metrics"]["min_sim_buf_j"] > 10.0, "修复版应守住缓冲能量"
        else:
            assert r_fix["metrics"]["sim_rmse"] < r_bug["metrics"]["sim_rmse"], f"{sid} 修复后误差应明显低于原版"
        assert len(r_shadow["series"]["cmd_out"]) == len(frms)

        ranking = sweep_parameters(
            frms, hdr.sample_rate_hz, hdr.robot_type, algo,
            meta["fixed_params"], meta["recommended_fork"],
            meta["sweep_ranges"]["kp"], meta["sweep_ranges"]["kd"],
        )
        assert len(ranking) > 0 and ranking[0]["score"] <= ranking[-1]["score"]
    print("[PASS] 三大 RoboMaster 典型翻车案例（云台/底盘功率/达妙MIT）推演与自动调参全部通过")


def test_http_api() -> None:
    # 静态资源与独立应用清单检查
    for static_path in ("/", "/static/style.css", "/static/app.js", "/static/icon.svg", "/manifest.webmanifest"):
        st, body = _dispatch_http("GET", static_path)
        assert st == 200 and len(body) > 200, f"静态资源异常: {static_path} status={st}"

    st, raw = _dispatch_http("GET", "/api/info")
    info = json.loads(raw.decode("utf-8"))
    assert st == 200 and info["ok"] and info["sample_count"] == 4 and info["app"] == "Mandom-Studio"

    st, raw = _dispatch_http("GET", "/api/samples")
    samples = json.loads(raw.decode("utf-8"))
    assert st == 200 and len(samples["samples"]) == 4

    st, raw = _dispatch_http("GET", "/api/snippet?type=2&hz=500&sec=3&name=底盘测试")
    snip = json.loads(raw.decode("utf-8"))
    assert st == 200 and snip["ok"] and "MANDOM_ROBOT_CHASSIS_POWER" in snip["code"] and "1500" in snip["code"]

    st, raw = _dispatch_http("POST", "/api/snippet_v2", {
        "hz": 500, "sec": 4, "name": "Robocon抛射机构",
        "channels": [
            {"name": "throw_tgt", "unit": "deg", "role": 1},
            {"name": "throw_pos", "unit": "deg", "role": 2},
            {"name": "air_press", "unit": "MPa", "role": 6},
        ],
    })
    s2 = json.loads(raw.decode("utf-8"))
    assert st == 200 and s2["ok"] and s2["frame_bytes"] == 18 and "MandomSchema_Init" in s2["code"]

    st, raw = _dispatch_http("GET", "/api/sample?id=gimbal_crash")
    sample = json.loads(raw.decode("utf-8"))
    assert st == 200 and sample["ok"] and len(sample["frames"]) == 4500

    st, raw = _dispatch_http("POST", "/api/simulate", {
        "sample_id": "gimbal_crash",
        "mode": "closed_loop",
        "fork_index": sample["meta"]["recommended_fork"],
        "params": sample["meta"]["fixed_params"],
        "code": sample["code"],
    })
    sim_resp = json.loads(raw.decode("utf-8"))
    assert st == 200 and sim_resp["ok"] and sim_resp["result"]["metrics"]["improved"]

    st, raw = _dispatch_http("POST", "/api/sweep", {
        "sample_id": "chassis_power",
        "fork_index": 1700,
        "params": SAMPLE_METADATA["chassis_power"]["fixed_params"],
        "code": get_sample_code("chassis_power"),
    })
    sw_resp = json.loads(raw.decode("utf-8"))
    assert st == 200 and sw_resp["ok"] and len(sw_resp["ranking"]) > 0

    # 回放一致性自检接口验证（完整日志内任意非快照对齐起点通过 vs 模拟截断日志无快照告警）
    st, raw = _dispatch_http("POST", "/api/verify_replay", {
        "sample_id": "gimbal_crash",
        "start_index": 2025,
        "end_index": 3500,
        "params": SAMPLE_METADATA["gimbal_crash"]["buggy_params"],
        "code": get_sample_code("gimbal_crash"),
        "use_checkpoint": True,
        "scope": "select_in_log",
    })
    vr_ok = json.loads(raw.decode("utf-8"))
    assert st == 200 and vr_ok["ok"] and vr_ok["report"]["level"] == "pass"
    assert vr_ok["report"]["state_info"]["warmup_steps"] == 25

    st, raw = _dispatch_http("POST", "/api/verify_replay", {
        "sample_id": "gimbal_crash",
        "start_index": 2025,
        "end_index": 3500,
        "params": SAMPLE_METADATA["gimbal_crash"]["buggy_params"],
        "code": get_sample_code("gimbal_crash"),
        "use_checkpoint": True,
        "scope": "truncated_log",
    })
    vr_fail = json.loads(raw.decode("utf-8"))
    assert st == 200 and vr_fail["ok"] and vr_fail["report"]["level"] == "fail"
    assert vr_fail["report"]["state_info"]["source"] == "missing_bridge_frames"

    # 验证语法错误 C 代码返回清晰中文报错
    st, raw = _dispatch_http("POST", "/api/simulate", {
        "sample_id": "gimbal_crash",
        "mode": "shadow",
        "code": "void Mandom_AlgoStep(BROKEN SYNTAX",
    })
    err_resp = json.loads(raw.decode("utf-8"))
    assert st == 400 and not err_resp["ok"] and "编译失败" in err_resp["error"]

    # 上传自定义 C-SDK 导出的 .mandom 文件
    raw_b64 = base64.b64encode((TEST_OUT_DIR / "c_sdk_smoke.mandom").read_bytes()).decode("ascii")
    st, raw = _dispatch_http("POST", "/api/upload", {
        "filename": "c_sdk_smoke.mandom",
        "content_b64": raw_b64,
    })
    up_resp = json.loads(raw.decode("utf-8"))
    assert st == 200 and up_resp["ok"] and len(up_resp["frames"]) == 200
    print("[PASS] Mandom-Studio HTTP API 全接口（静态页/info/samples/sample/simulate/sweep/upload/编译报错）测试通过")


if __name__ == "__main__":
    test_c_sdk_binary_interop()
    test_simulation_all_three_cases()
    test_http_api()
    print("=== 全部测试通过 ===")
