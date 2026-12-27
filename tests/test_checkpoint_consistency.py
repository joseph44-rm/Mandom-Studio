"""复现并验证 Checkpoint 控制器状态快照与回放一致性自检（覆盖用户实测的 5 种截取场景）。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "studio"))

from blackbox_codec import load_mandom_file
from compiler_sandbox import compile_c_algo
from demo_generator import SAMPLE_METADATA, SAMPLES_DIR, ensure_all_samples, get_sample_code
from sim_engine import check_replay_consistency


def main() -> None:
    ensure_all_samples()
    meta = SAMPLE_METADATA["gimbal_crash"]
    hdr, frms = load_mandom_file(SAMPLES_DIR / meta["filename"])
    algo = compile_c_algo(get_sample_code("gimbal_crash"))
    params = meta["buggy_params"]
    ckpts = hdr.checkpoints or []

    assert len(ckpts) >= 50, f"预期内置样本包含周期性 Checkpoint 快照，实际={len(ckpts)}"
    print(f"[INFO] 载入云台故障样本: {len(frms)} 帧, 内嵌 MCKP 状态快照 {len(ckpts)} 条")

    # 1. 从第 0 秒开始回放（冷启动，完整历史）
    r0 = check_replay_consistency(frms, hdr.sample_rate_hz, hdr.robot_type, algo, params,
                                  start_index=0, end_index=3500, checkpoints=ckpts, use_checkpoint=False)
    print(f"  [0.0s 冷启动]     level={r0['level']} rmse={r0['cmd_rmse']:.4f} max={r0['cmd_max_err']:.4f}")
    assert r0["level"] == "pass" and r0["cmd_rmse"] < 0.05

    # 2. 从第 1.5 秒截取（关闭 Checkpoint -> 复现积分/历史丢失导致的误差）
    r15_no_ck = check_replay_consistency(frms, hdr.sample_rate_hz, hdr.robot_type, algo, params,
                                         start_index=1500, end_index=3500, checkpoints=ckpts, use_checkpoint=False)
    print(f"  [1.5s 无快照]     level={r15_no_ck['level']} rmse={r15_no_ck['cmd_rmse']:.4f} max={r15_no_ck['cmd_max_err']:.4f} I_rmse={r15_no_ck['i_rmse']:.2f}")
    assert r15_no_ck["level"] == "warn" and r15_no_ck["cmd_rmse"] > 10.0

    # 3. 从第 2.0 秒截取（关闭 Checkpoint -> 复现巨大输出失真）
    r20_no_ck = check_replay_consistency(frms, hdr.sample_rate_hz, hdr.robot_type, algo, params,
                                         start_index=2000, end_index=3500, checkpoints=ckpts, use_checkpoint=False)
    print(f"  [2.0s 无快照]     level={r20_no_ck['level']} rmse={r20_no_ck['cmd_rmse']:.4f} max={r20_no_ck['cmd_max_err']:.4f} I_rmse={r20_no_ck['i_rmse']:.2f}")
    assert r20_no_ck["level"] == "fail" and r20_no_ck["cmd_rmse"] > 300.0

    # 4. 从第 2.0 秒截取（开启 Checkpoint -> 精确恢复，RMSE 回到 ~0.002 级别！）
    r20_with_ck = check_replay_consistency(frms, hdr.sample_rate_hz, hdr.robot_type, algo, params,
                                           start_index=2000, end_index=3500, checkpoints=ckpts, use_checkpoint=True)
    print(f"  [2.0s 恢复快照]   level={r20_with_ck['level']} rmse={r20_with_ck['cmd_rmse']:.4f} max={r20_with_ck['cmd_max_err']:.4f} src={r20_with_ck['state_info']['source']}")
    assert r20_with_ck["level"] == "pass" and r20_with_ck["cmd_rmse"] < 0.05
    assert r20_with_ck["state_info"]["source"] == "checkpoint"

    # 5. 从第 1.5 秒截取（开启 Checkpoint -> 同样精确恢复！）
    r15_with_ck = check_replay_consistency(frms, hdr.sample_rate_hz, hdr.robot_type, algo, params,
                                           start_index=1500, end_index=3500, checkpoints=ckpts, use_checkpoint=True)
    print(f"  [1.5s 恢复快照]   level={r15_with_ck['level']} rmse={r15_with_ck['cmd_rmse']:.4f} max={r15_with_ck['cmd_max_err']:.4f}")
    assert r15_with_ck["level"] == "pass" and r15_with_ck["cmd_rmse"] < 0.05

    # 6. 从第 0 秒降采样至 250Hz（真实时间戳间隔 4ms vs 标称 1ms）-> 正确检测 dt 不匹配并告警！
    down_frms = frms[::4]
    r_250 = check_replay_consistency(down_frms, hdr.sample_rate_hz, hdr.robot_type, algo, params,
                                     start_index=0, end_index=len(down_frms), checkpoints=None, use_checkpoint=False)
    print(f"  [0.0s 降采样250Hz] level={r_250['level']} dt_mismatch={r_250['dt_mismatch']} rmse={r_250['cmd_rmse']:.4f} diag={r_250['diagnosis']}")
    assert r_250["dt_mismatch"] is True
    assert r_250["level"] in ("warn", "fail")

    print("=== Checkpoint 状态快照与回放一致性自检全部通过 ===")


if __name__ == "__main__":
    main()
