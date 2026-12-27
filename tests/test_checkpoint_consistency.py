"""验证统一状态恢复逻辑：50 个连续起点全量通过、与影子回放完全对齐、区分完整日志与截断日志。"""

from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "studio"))

from blackbox_codec import load_mandom_file
from compiler_sandbox import compile_c_algo
from demo_generator import SAMPLE_METADATA, SAMPLES_DIR, ensure_all_samples, get_sample_code
from sim_engine import check_replay_consistency, simulate_counterfactual, sweep_parameters


def main() -> None:
    ensure_all_samples()
    meta = SAMPLE_METADATA["gimbal_crash"]
    hdr, frms = load_mandom_file(SAMPLES_DIR / meta["filename"])
    algo = compile_c_algo(get_sample_code("gimbal_crash"))
    params = meta["buggy_params"]
    ckpts = hdr.checkpoints or []

    assert len(ckpts) >= 50, f"预期内嵌周期性 Checkpoint 快照，实际={len(ckpts)}"
    print(f"[INFO] 载入云台故障样本: {len(frms)} 帧, 内嵌 MCKP pre_step 快照 {len(ckpts)} 条")

    # 1. 核心验收：2.000s ~ 2.049s 共 50 个连续起点，全部必须通过一致性自检且与影子回放一致！
    pass_count = 0
    max_rmse_seen = 0.0
    for start_idx in range(2000, 2050):
        r = check_replay_consistency(
            frms, hdr.sample_rate_hz, hdr.robot_type, algo, params,
            start_index=start_idx, end_index=3500,
            checkpoints=ckpts, use_checkpoint=True, scope="select_in_log",
        )
        sh = simulate_counterfactual(
            frms, hdr.sample_rate_hz, hdr.robot_type, algo, params,
            fork_index=start_idx, mode="shadow",
            checkpoints=ckpts, use_checkpoint=True, scope="select_in_log",
        )
        # 计算影子回放区间 RMSE 与自检 RMSE 对比，确保两套路径绝对一致
        sq = sum((sh["series"]["cmd_out"][k] - frms[k].cmd_out) ** 2 for k in range(start_idx, 3500))
        shadow_rmse = math.sqrt(sq / (3500 - start_idx))

        assert r["level"] == "pass", f"起点 {start_idx} 未通过: {r}"
        assert r["cmd_rmse"] < 0.01, f"起点 {start_idx} RMSE 过大: {r['cmd_rmse']}"
        assert abs(r["cmd_rmse"] - shadow_rmse) < 0.01, f"自检与影子回放不一致: {r['cmd_rmse']} vs {shadow_rmse}"
        assert r["state_info"]["checkpoint_semantics"] == "pre_step"
        assert r["state_info"]["recovery_confidence"] == "high"
        assert r["state_info"]["warmup_steps"] == (start_idx - 2000)
        assert r["state_info"]["checkpoint_t_ms"] == 2000.0
        pass_count += 1
        max_rmse_seen = max(max_rmse_seen, r["cmd_rmse"])

    print(f"[PASS] 连续 50 个起点 (2.000s~2.049s): {pass_count}/50 全部通过！最大 RMSE={max_rmse_seen:.4f}，且与影子回放严格一致")

    # 抽样打印用户列出的 5 个典型起点
    for idx in (2000, 2001, 2025, 2049, 2050):
        r = check_replay_consistency(
            frms, hdr.sample_rate_hz, hdr.robot_type, algo, params,
            start_index=idx, end_index=3500,
            checkpoints=ckpts, use_checkpoint=True, scope="select_in_log",
        )
        si = r["state_info"]
        print(f"  [{idx/1000:.3f}s] level={r['level']} rmse={r['cmd_rmse']:.4f} src={si['source']} ckpt={si['checkpoint_t_ms']/1000:.3f}s warmup={si['warmup_steps']}帧 conf={si['recovery_confidence']}")

    # 2. 截断日志场景区分（truncated_log）
    # 2a. 截断点恰有 pre_step 快照 (2.000s) -> 精确恢复通过
    rt_exact = check_replay_consistency(
        frms, hdr.sample_rate_hz, hdr.robot_type, algo, params,
        start_index=2000, end_index=3500,
        checkpoints=ckpts, use_checkpoint=True, scope="truncated_log",
    )
    assert rt_exact["level"] == "pass" and rt_exact["state_info"]["source"] == "checkpoint_exact"
    print(f"  [截断 2.000s 有快照]     level={rt_exact['level']} rmse={rt_exact['cmd_rmse']:.4f} src={rt_exact['state_info']['source']}")

    # 2b. 截断点在 2.025s，虽有 2.000s 快照但缺少 25 个过渡帧 -> 明确提示 missing_bridge_frames
    rt_bridge = check_replay_consistency(
        frms, hdr.sample_rate_hz, hdr.robot_type, algo, params,
        start_index=2025, end_index=3500,
        checkpoints=ckpts, use_checkpoint=True, scope="truncated_log",
    )
    assert rt_bridge["level"] == "fail"
    assert rt_bridge["state_info"]["source"] == "missing_bridge_frames"
    assert rt_bridge["state_info"]["missing_bridge_frames"] == 25
    assert rt_bridge["state_info"]["recovery_confidence"] == "low"
    print(f"  [截断 2.025s 缺过渡帧]   level={rt_bridge['level']} rmse={rt_bridge['cmd_rmse']:.2f} missing={rt_bridge['state_info']['missing_bridge_frames']}帧 diag={rt_bridge['diagnosis']}")

    # 2c. 截断点无任何可用快照 -> 明确提示 cold_warmup_truncated
    rt_none = check_replay_consistency(
        frms, hdr.sample_rate_hz, hdr.robot_type, algo, params,
        start_index=2025, end_index=3500,
        checkpoints=[], use_checkpoint=True, scope="truncated_log",
    )
    assert rt_none["level"] == "fail"
    assert rt_none["state_info"]["source"] == "cold_warmup_truncated"
    assert rt_none["state_info"]["recovery_confidence"] == "low"
    print(f"  [截断 2.025s 完全无快照] level={rt_none['level']} rmse={rt_none['cmd_rmse']:.2f} src={rt_none['state_info']['source']}")

    # 3. 降采样 250Hz 检测
    down_frms = frms[::4]
    r_250 = check_replay_consistency(
        down_frms, hdr.sample_rate_hz, hdr.robot_type, algo, params,
        start_index=0, end_index=len(down_frms),
        checkpoints=None, use_checkpoint=False, scope="select_in_log",
    )
    assert r_250["dt_mismatch"] is True and r_250["level"] == "fail"
    print(f"  [0.000s 降采样 250Hz]    level={r_250['level']} dt_mismatch={r_250['dt_mismatch']} rmse={r_250['cmd_rmse']:.2f}")

    # 4. 确认参数扫描接口支持并转发同一套 Checkpoint 参数
    ranking = sweep_parameters(
        frms, hdr.sample_rate_hz, hdr.robot_type, algo,
        meta["fixed_params"], 2025, [420.0, 520.0], [12.0, 20.0],
        checkpoints=ckpts, use_checkpoint=True, scope="select_in_log",
    )
    assert len(ranking) == 4
    print("[PASS] 参数扫描 sweep_parameters() 统一状态恢复接口校验通过")
    # 5. 强制验收：全部 4 个内置案例均必须通过原始算法一致性自检（含默认分叉点与非快照对齐起点）
    print("[INFO] 检验全部 4 个内置案例原始算法一致性：")
    for sid, m in SAMPLE_METADATA.items():
        shdr, sfrms = load_mandom_file(SAMPLES_DIR / m["filename"])
        salgo = compile_c_algo(get_sample_code(sid))
        sparams = m["buggy_params"]
        sckpts = shdr.checkpoints or []
        for sidx in (0, m["recommended_fork"], m["recommended_fork"] + 25):
            sr = check_replay_consistency(
                sfrms, shdr.sample_rate_hz, shdr.robot_type, salgo, sparams,
                start_index=sidx, end_index=len(sfrms),
                checkpoints=sckpts, use_checkpoint=True, scope="select_in_log",
            )
            assert sr["level"] == "pass", f"{sid}@{sidx} 未通过: {sr}"
            assert sr["cmd_rmse"] < 0.05, f"{sid}@{sidx} RMSE 过高: {sr['cmd_rmse']}"
        # 特别校验底盘功率案例在 24V 断电期间，控制器输出与安全保护/执行器指令已严格分离
        if sid == "chassis_power":
            cutoff_frms = [f for f in sfrms if (f.power_24v_mask & 0x02) == 0]
            assert len(cutoff_frms) > 100, "预期底盘案例包含 24V 断电窗口"
            assert any(abs(f.cmd_out) > 1000.0 for f in cutoff_frms), "断电期间 cmd_out 应保留控制器计算值"
            assert all(abs(f.aux3) == 0.0 and abs(f.aux4) == 0.0 and f.motor_current == 0 for f in cutoff_frms), \
                "断电期间 safe_cmd/actuator_cmd/motor_current 应为 0"
            ps = check_replay_consistency(
                sfrms, shdr.sample_rate_hz, shdr.robot_type, salgo, sparams,
                start_index=m["recommended_fork"], end_index=len(sfrms),
                checkpoints=sckpts, use_checkpoint=True, scope="select_in_log",
            )["pipeline_summary"]
            assert ps["has_pipeline_fields"] and ps["safety_cutoff_frames"] > 100
            print(f"  [PASS] {sid}: 全起点通过 + 断电分层校验通过 (safety_cutoff_frames={ps['safety_cutoff_frames']})")
        else:
            print(f"  [PASS] {sid}: 全起点（0 / {m['recommended_fork']} / {m['recommended_fork'] + 25}）一致性通过")

    print("=== 全部统一状态恢复与一致性自检测试通过 ===")


if __name__ == "__main__":
    main()
