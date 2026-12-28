"""回放、历史残差条件推演与独立闭环预测证据分离 + 未记录 C static 状态复现失败回归测试。

覆盖要求（对应第四部分）：
1. 现有闭环推演模式明确标注为“沿用本次历史扰动的条件推演”（conditional_residual_rollout），
   同时保留分叉前数据拟合模型的不变性；
2. 新增“独立闭环预测”模式（independent_rollout）：
   - 固定分叉前片段、初始状态和目标指令，将分叉后实测反馈全部替换为极端扰动值 -> 独立模式输出与指标 100% 不变；
   - 使用属性访问陷阱代理（Trap Proxy）包裹分叉后数据帧，一旦读取任何分叉后实测反馈即抛异常 -> 零违规读取通过；
3. 自检与推演报告完整展示：基线代码指纹、参数指纹与变更键、日志身份、快照是否有效、是否从零状态预热、输出误差及第一处分歧（first_divergence）；
4. 编译真实 C 示例 sdk/c/examples/unrecorded_static_bug_algo.c：
   - 含未记录 static 滤波器变量版本：即使有精确 pre_step MCKP 快照，从中段恢复也在首帧立即分歧（level="fail"）；
   - 改存 state->user_mem[0] 的对照版本：从中段快照恢复零分歧通过（level="pass", first_divergence=None）。
"""

from __future__ import annotations

import copy
import io
import json
import math
import sys
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "studio"))

from blackbox_codec import MandomCheckpoint, MandomFrame, load_mandom_file
from compiler_sandbox import (
    MandomAlgoInput,
    MandomAlgoOutput,
    MandomAlgoState,
    compile_c_algo,
    make_param_struct,
)
from demo_generator import SAMPLE_METADATA, SAMPLES_DIR, ensure_all_samples, get_sample_code
from server import MandomHandler
from sim_engine import check_replay_consistency, simulate_counterfactual


class _PostForkFeedbackTrap:
    """属性访问陷阱：仅允许读取独立闭环预测声明的外部输入字段，读取任何实测反馈立即抛 AssertionError！"""

    _ALLOWED = {
        "timestamp_us",
        "target",
        "ref_power_limit",
        "vision_valid",
        "vision_age_ms",
        "ctrl_mode",
    }

    def __init__(self, inner: MandomFrame, index: int) -> None:
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_index", index)

    def __getattr__(self, name: str) -> Any:
        if name in self._ALLOWED:
            return getattr(object.__getattribute__(self, "_inner"), name)
        idx = object.__getattribute__(self, "_index")
        raise AssertionError(f"独立预测模式违规读取了分叉后第 #{idx} 帧的实测字段: {name}")


class _FakeSocket:
    def __init__(self, raw_req: bytes) -> None:
        self._rfile = io.BytesIO(raw_req)
        self._wfile = io.BytesIO()

    def makefile(self, mode: str, *args: Any, **kwargs: Any) -> Any:
        return self._rfile if "r" in mode else self._wfile

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    def raw_response(self) -> bytes:
        return self._wfile.getvalue()


def _post_json(path: str, payload: dict) -> tuple[int, dict]:
    raw_body = json.dumps(payload).encode("utf-8")
    req = (
        f"POST {path} HTTP/1.1\r\n"
        f"Host: 127.0.0.1:19660\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(raw_body)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("utf-8") + raw_body
    sock = _FakeSocket(req)
    MandomHandler(sock, ("127.0.0.1", 51000), object())
    _, body = sock.raw_response().split(b"\r\n\r\n", 1)
    head = sock.raw_response().split(b"\r\n", 1)[0].decode("ascii")
    return int(head.split(" ")[1]), json.loads(body.decode("utf-8"))


def test_independent_rollout_invariance_and_evidence_labels() -> None:
    ensure_all_samples()
    for sid in ("gimbal_crash", "chassis_power", "dm4310_mit"):
        meta = SAMPLE_METADATA[sid]
        hdr, frms = load_mandom_file(SAMPLES_DIR / meta["filename"])
        algo = compile_c_algo(get_sample_code(sid))
        fork = meta["recommended_fork"]

        # 1. 条件推演模式标签核验
        r_cond = simulate_counterfactual(
            frms, hdr.sample_rate_hz, hdr.robot_type, algo,
            meta["fixed_params"], fork, mode="closed_loop",
            checkpoints=hdr.checkpoints,
        )
        assert r_cond["evidence"]["evidence_kind"] == "conditional_residual_rollout"
        assert "沿用本次历史扰动的条件推演" in r_cond["evidence"]["mode_label"]
        assert r_cond["evidence"]["uses_post_fork_residual"] is True
        assert r_cond["plant"]["residual_source"] == "post_fork_measured_residual"

        # 2. 独立预测模式：基准运行
        init_state = {
            "measure": frms[fork].measure,
            "rate": frms[fork].rate,
            "prev_measure": frms[fork - 1].measure,
            "buffer_energy": frms[fork].ref_buffer_energy,
            "power_actual": frms[fork].ref_power_actual,
            "power_24v_mask": frms[fork].power_24v_mask,
        }
        r_indep_a = simulate_counterfactual(
            frms, hdr.sample_rate_hz, hdr.robot_type, algo,
            meta["fixed_params"], fork, mode="independent_rollout",
            checkpoints=hdr.checkpoints,
            initial_plant_state=init_state,
        )
        assert r_indep_a["evidence"]["evidence_kind"] == "independent_model_rollout"
        assert r_indep_a["evidence"]["uses_post_fork_feedback"] is False
        assert r_indep_a["evidence"]["uses_post_fork_residual"] is False
        assert r_indep_a["plant"]["residual_source"] == "zero_post_fork_feedback"
        assert r_indep_a["plant"]["a"] == r_cond["plant"]["a"]
        assert r_indep_a["plant"]["b"] == r_cond["plant"]["b"]

        # 3. 篡改分叉后（k >= fork）全部实测反馈与输出字段为极端值 -> 独立预测输出必须 100% 不变！
        mutated = [copy.deepcopy(f) for f in frms]
        for k in range(fork, len(mutated)):
            mf = mutated[k]
            mf.measure = 99999.0 - k * 3.0
            mf.rate = -88888.0 + k * 2.0
            mf.cmd_out = 77777.0
            mf.p_term = mf.i_term = mf.d_term = -55555.0
            mf.aux0 = mf.aux1 = mf.aux2 = mf.aux3 = mf.aux4 = 66666.0
            mf.motor_rpm = 32000
            mf.motor_current = -16384
            mf.motor_raw_angle = 8191
            mf.ref_power_actual = 999.0
            mf.ref_buffer_energy = 0.0
            mf.power_24v_mask = 0x00

        r_indep_b = simulate_counterfactual(
            mutated, hdr.sample_rate_hz, hdr.robot_type, algo,
            meta["fixed_params"], fork, mode="independent_rollout",
            checkpoints=hdr.checkpoints,
            initial_plant_state=init_state,
        )
        assert r_indep_a["series"] == r_indep_b["series"], f"{sid} 替换分叉后实测反馈后独立预测波形发生了变化！"
        assert r_indep_a["metrics"] == r_indep_b["metrics"], f"{sid} 替换分叉后实测反馈后独立预测指标发生了变化！"
        assert r_indep_a["plant"] == r_indep_b["plant"]

        # 4. 使用属性访问陷阱包裹分叉后全部帧（k >= fork） -> 任何实测反馈读取直接抛 AssertionError
        trapped = list(frms[:fork]) + [_PostForkFeedbackTrap(frms[k], k) for k in range(fork, len(frms))]  # type: ignore[list-item]
        r_indep_trap = simulate_counterfactual(
            trapped, hdr.sample_rate_hz, hdr.robot_type, algo,  # type: ignore[arg-type]
            meta["fixed_params"], fork, mode="independent_rollout",
            checkpoints=hdr.checkpoints,
            initial_plant_state=init_state,
        )
        assert r_indep_trap["series"] == r_indep_a["series"]

    print("[PASS] 条件残差推演标注与独立闭环预测零未来实测反馈不变性（含 Trap Proxy 零读取证明）全部通过")


def test_provenance_report_and_unrecorded_static_state_example() -> None:
    # 1. 验证 HTTP /api/verify_replay 与 /api/simulate 溯源报告字段及首次分歧定位
    st, vr_ok = _post_json("/api/verify_replay", {
        "sample_id": "gimbal_crash",
        "start_index": 2000,
        "use_checkpoint": True,
    })
    assert st == 200 and vr_ok["ok"] is True
    rep_ok = vr_ok["report"]
    assert rep_ok["level"] == "pass"
    assert rep_ok["checkpoint_valid"] is True
    assert rep_ok["zero_state_warmup"] is False
    assert rep_ok["first_divergence"] is None
    prov = rep_ok["provenance"]
    assert prov["log_identity"]["binding_verified"] is True
    assert prov["baseline_code"]["matches_baseline"] is True
    assert prov["params_identity"]["matches_baseline"] is True

    # 修改 Kp 制造偏差 -> 报告应标记 params 已改并定位第一处分歧帧
    drifted_params = copy.deepcopy(SAMPLE_METADATA["gimbal_crash"]["buggy_params"])
    drifted_params["kp"] = drifted_params["kp"] * 1.25
    st, vr_bad = _post_json("/api/verify_replay", {
        "sample_id": "gimbal_crash",
        "start_index": 2000,
        "params": drifted_params,
        "use_checkpoint": True,
    })
    assert st == 200 and vr_bad["ok"] is True
    rep_bad = vr_bad["report"]
    assert rep_bad["level"] in ("warn", "fail")
    assert rep_bad["provenance"]["params_identity"]["matches_baseline"] is False
    assert "kp" in rep_bad["provenance"]["params_identity"]["changed_keys"]
    assert rep_bad["first_divergence"] is not None
    assert rep_bad["first_divergence"]["index"] >= 2000

    # 2. 编译真实 C 反面示例 unrecorded_static_bug_algo.c vs 修复版 (MANDOM_FIX_STATIC_BUG=1)
    example_src = (ROOT_DIR / "sdk" / "c" / "examples" / "unrecorded_static_bug_algo.c").read_text(encoding="utf-8")
    fixed_src = "#define MANDOM_FIX_STATIC_BUG 1\n" + example_src

    params = {"kp": 120.0, "ki": 30.0, "kd": 18.0, "kf": 0.0, "max_out": 10000.0, "max_i": 4000.0, "aux": [0.0] * 8}
    p_struct = make_param_struct(params)

    def _generate_log_with_algo(code_text: str) -> tuple[list[MandomFrame], list[MandomCheckpoint]]:
        gen_algo = compile_c_algo(code_text, force_fresh_instance=True)
        st_c = MandomAlgoState()
        a_in = MandomAlgoInput()
        a_out = MandomAlgoOutput()
        frames: list[MandomFrame] = []
        ckpts: list[MandomCheckpoint] = []
        pos = 0.0
        vel = 0.0
        dt = 0.001
        for k in range(2500):
            ts_us = k * 1000
            tgt = 30.0 * math.sin(2.0 * math.pi * 1.2 * (k * dt))
            rate = 180.0 * math.cos(2.0 * math.pi * 1.8 * (k * dt)) + 45.0
            if k % 100 == 0:
                # 严格按 pre_step 语义保存 MandomAlgoState_t 快照
                ckpts.append(MandomCheckpoint(
                    timestamp_us=ts_us,
                    tick=int(st_c.tick),
                    state_mode=1,
                    integral=float(st_c.integral),
                    prev_err=float(st_c.prev_err),
                    prev_target=float(st_c.prev_target),
                    filtered_target=float(st_c.filtered_target),
                    prev_d=float(st_c.prev_d),
                    last_out=float(st_c.last_out),
                    user_mem=[float(st_c.user_mem[i]) for i in range(8)],
                ))
            a_in.dt = dt
            a_in.target = tgt
            a_in.measure = pos
            a_in.rate = rate
            a_in.prev_measure = pos
            a_in.power_limit = 80.0
            a_in.buffer_energy = 60.0
            a_in.vision_valid = 1.0
            a_in.ctrl_mode = 1.0
            gen_algo.step(a_in, st_c, p_struct, a_out)
            frames.append(MandomFrame(
                timestamp_us=ts_us,
                target=tgt,
                measure=pos,
                rate=rate,
                cmd_out=float(a_out.cmd_out),
                p_term=float(a_out.p_term),
                i_term=float(a_out.i_term),
                d_term=float(a_out.d_term),
            ))
            vel = 0.98 * vel + 0.002 * float(a_out.cmd_out)
            pos += vel * dt
        return frames, ckpts

    # A. 含未记录 C static 局部变量版本：新进程/新实例加载后从 k=2000 的精确快照回放 -> 首帧即分歧失败！
    bug_frames, bug_ckpts = _generate_log_with_algo(example_src)
    fresh_bug_algo = compile_c_algo(example_src, force_fresh_instance=True)
    rep_static_bug = check_replay_consistency(
        frames=bug_frames,
        sample_rate_hz=1000,
        robot_type=1,
        algo=fresh_bug_algo,
        params=params,
        start_index=2000,
        checkpoints=bug_ckpts,
        use_checkpoint=True,
    )
    assert rep_static_bug["checkpoint_valid"] is True
    assert rep_static_bug["level"] == "fail", f"未记录的 static 滤波器状态应导致回放失败，实际: {rep_static_bug}"
    assert rep_static_bug["first_divergence"] is not None
    assert rep_static_bug["first_divergence"]["index"] == 2000, (
        f"应在恢复首帧 #2000 立即产生分歧，实际: {rep_static_bug['first_divergence']}"
    )

    # B. 显式写入 state->user_mem[0] 的修复版本：全新实例从 k=2000 快照恢复 -> 零分歧精确通过！
    fix_frames, fix_ckpts = _generate_log_with_algo(fixed_src)
    fresh_fix_algo = compile_c_algo(fixed_src, force_fresh_instance=True)
    rep_static_fixed = check_replay_consistency(
        frames=fix_frames,
        sample_rate_hz=1000,
        robot_type=1,
        algo=fresh_fix_algo,
        params=params,
        start_index=2000,
        checkpoints=fix_ckpts,
        use_checkpoint=True,
    )
    assert rep_static_fixed["checkpoint_valid"] is True
    assert rep_static_fixed["level"] == "pass", f"显式保存至 user_mem[0] 后应精确通过自检: {rep_static_fixed}"
    assert rep_static_fixed["first_divergence"] is None
    assert rep_static_fixed["cmd_rmse"] < 1e-3

    print(
        f"[PASS] 溯源报告与未记录 C static 变量反例验证通过："
        f"隐藏 static 版在 #2000 首帧分歧 RMSE={rep_static_bug['cmd_rmse']} -> "
        f"user_mem[0] 显式版 RMSE={rep_static_fixed['cmd_rmse']}"
    )


if __name__ == "__main__":
    test_independent_rollout_invariance_and_evidence_labels()
    test_provenance_report_and_unrecorded_static_state_example()
    print("=== 回放与预测证据分离专项测试全部通过 ===")
