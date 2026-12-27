"""Mandom 影子重演、最小二乘系统辨识与 RK4 局部闭环平行宇宙推演引擎。"""

from __future__ import annotations

import math
from typing import Dict, Any, List, Tuple, Optional

from blackbox_codec import MandomCheckpoint, MandomFrame
from compiler_sandbox import (
    CompiledAlgo,
    MandomAlgoInput,
    MandomAlgoOutput,
    MandomAlgoState,
    make_param_struct,
)


def _solve_linear_3x3(A: List[List[float]], b: List[float]) -> List[float] | None:
    """纯 Python 高斯消元求解 3x3 线性方程组（无 numpy 依赖）。"""
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for col in range(3):
        pivot = max(range(col, 3), key=lambda r: abs(M[r][col]))
        if abs(M[pivot][col]) < 1e-12:
            return None
        M[col], M[pivot] = M[pivot], M[col]
        div = M[col][col]
        for j in range(col, 4):
            M[col][j] /= div
        for r in range(3):
            if r != col:
                factor = M[r][col]
                for j in range(col, 4):
                    M[r][j] -= factor * M[col][j]
    return [M[i][3] for i in range(3)]


def _actual_actuator_cmd(f: MandomFrame) -> float:
    """获取实际提交给执行器的指令：优先取分层记录槽 aux4，若旧日志未填写则兼容回退至 cmd_out。"""
    if f.aux4 != 0.0 or f.aux3 != 0.0 or f.aux1 != 0.0 or f.aux2 != 0.0:
        return f.aux4
    return f.cmd_out


def identify_plant(
    frames: List[MandomFrame],
    dt: float,
    robot_type: int,
    fork_index: int,
) -> Dict[str, Any]:
    """
    利用故障前的历史帧做最小二乘系统辨识：
      动力学形式: d(rate)/dt = a * cmd_out - b * rate - c
      随后在全程反解外部真实扰动序列 dist[k] = alpha_real[k] - (a*u - b*rate - c)
    """
    n = len(frames)
    if n < 20:
        return {"a": 0.04, "b": 4.0, "c": 0.0, "dist": [0.0] * n, "r2": 0.0, "label": "数据过短，使用默认先验"}

    # 优先选取分叉点之前的有效激励帧（排除 24V 断电帧）
    end_fit = max(30, min(fork_index + 1, n - 1))
    s_uu = s_uw = s_u1 = 0.0
    s_ww = s_w1 = s_11 = 0.0
    s_ua = s_wa = s_1a = 0.0
    samples: List[Tuple[float, float, float]] = []

    for i in range(1, end_fit):
        f_prev = frames[i - 1]
        f_cur = frames[i]
        if f_prev.power_24v_mask == 0 or f_cur.power_24v_mask == 0:
            continue
        if robot_type == 2:
            # 一阶速度模型：d(measure)/dt = a * cmd_out - b * measure - c
            alpha = (f_cur.measure - f_prev.measure) / dt
            state_x = f_prev.measure
            if abs(alpha) > 80.0:
                continue
        else:
            # 二阶旋转模型：d(rate)/dt = a * cmd_out - b * rate - c
            alpha = (f_cur.rate - f_prev.rate) / dt
            state_x = f_prev.rate
            if abs(alpha) > 25000.0:
                continue
        u = _actual_actuator_cmd(f_prev)
        w = -state_x
        s_uu += u * u
        s_uw += u * w
        s_u1 += u * (-1.0)
        s_ww += w * w
        s_w1 += w * (-1.0)
        s_11 += 1.0
        s_ua += u * alpha
        s_wa += w * alpha
        s_1a += (-1.0) * alpha
        samples.append((u, state_x, alpha))

    # 加微量岭正则保证病态数据也能稳定求解
    reg = 1e-3
    A = [
        [s_uu + reg, s_uw, s_u1],
        [s_uw, s_ww + reg, s_w1],
        [s_u1, s_w1, s_11 + reg],
    ]
    sol = _solve_linear_3x3(A, [s_ua, s_wa, s_1a])

    if sol is None or sol[0] <= 1e-6:
        # 不同车型兜底先验
        defaults = {
            1: (0.085, 5.2, 0.0),   # 云台单轴 deg/s^2 per current
            2: (0.00072, 1.35, 0.0),  # 底盘 m/s^2 per current
            3: (11.5, 2.2, 0.0),    # 关节 MIT rad/s^2 per N·m
        }
        a, b, c = defaults.get(robot_type, (0.08, 4.0, 0.0))
        label = "激励不足，启用 RM 标准先验模型"
        r2 = 0.0
    else:
        a = max(1e-5, sol[0])
        b = max(0.05, min(60.0, sol[1]))
        c = max(-500.0, min(500.0, sol[2]))
        # 计算拟合优度 R^2
        if samples:
            mean_a = sum(x[2] for x in samples) / len(samples)
            ss_tot = sum((x[2] - mean_a) ** 2 for x in samples) + 1e-9
            ss_res = sum((x[2] - (a * x[0] - b * x[1] - c)) ** 2 for x in samples)
            r2 = max(0.0, min(1.0, 1.0 - ss_res / ss_tot))
        else:
            r2 = 0.0
        label = "最小二乘在线辨识成功"

    # 反解全程真实外部扰动加速度序列（保留真实的碰撞/颠簸/摩擦突变，使用实际执行器指令 actuator_cmd）
    dist = [0.0] * n
    for i in range(n - 1):
        u_act = _actual_actuator_cmd(frames[i])
        if robot_type == 2:
            alpha_real = (frames[i + 1].measure - frames[i].measure) / dt
            alpha_pred = a * u_act - b * frames[i].measure - c
            max_dist = 80.0
        else:
            alpha_real = (frames[i + 1].rate - frames[i].rate) / dt
            alpha_pred = a * u_act - b * frames[i].rate - c
            max_dist = 25000.0 if robot_type == 1 else 600.0
        d_val = alpha_real - alpha_pred
        dist[i] = max(-max_dist, min(max_dist, d_val))

    # 功率模型参数辨识（针对全向底盘 60J 缓冲能量工况）
    power_model = {"k_mech": 0.00032, "k_loss": 0.00000095, "p_idle": 10.0}
    if robot_type == 2:
        # 使用真实历史功率反标定等效功率系数（使用实际执行器指令）
        est_pairs = []
        for i in range(1, end_fit):
            f = frames[i]
            u_act = _actual_actuator_cmd(f)
            if (f.power_24v_mask & 0x02) == 0 or abs(u_act) < 400:
                continue
            w_rad = abs(f.measure * 10.0)
            p_base = 0.00032 * abs(u_act * w_rad) + 0.00000095 * (u_act ** 2) + 10.0
            if p_base > 15.0:
                est_pairs.append((p_base, f.ref_power_actual))
        if est_pairs:
            ratio = sum(act for _, act in est_pairs) / max(1.0, sum(est for est, _ in est_pairs))
            ratio = max(0.5, min(2.0, ratio))
            power_model["k_mech"] *= ratio
            power_model["k_loss"] *= ratio

    return {
        "a": a,
        "b": b,
        "c": c,
        "r2": round(r2, 4),
        "dist": dist,
        "power_model": power_model,
        "label": label,
        "equiv_inertia": round(1.0 / a, 4),
        "equiv_damping": round(b / a, 4),
    }


def _estimate_power(cmd: float, speed_meas: float, pm: Dict[str, float]) -> float:
    w_rad = speed_meas * 10.0
    return pm["k_mech"] * abs(cmd * w_rad) + pm["k_loss"] * (cmd * cmd) + pm["p_idle"]


def _compute_metrics(
    frames: List[MandomFrame],
    sim_measure: List[float],
    sim_cmd: List[float],
    sim_buf_j: List[float],
    sim_p24v: List[int],
    fork_index: int,
    dt: float,
    robot_type: int,
    mode: str,
) -> Dict[str, Any]:
    sl = slice(fork_index, len(frames))
    real_targets = [f.target for f in frames[sl]]
    real_meas = [f.measure for f in frames[sl]]
    real_cmds = [f.cmd_out for f in frames[sl]]
    real_bufs = [f.ref_buffer_energy for f in frames[sl]]
    real_cutoffs = sum(1 for f in frames[sl] if (f.power_24v_mask & 0x02) == 0)

    sim_m = sim_measure[sl]
    sim_c = sim_cmd[sl]
    sim_b = sim_buf_j[sl]
    sim_cutoffs = sum(1 for p in sim_p24v[sl] if (p & 0x02) == 0)

    peak_real_cmd = max((abs(x) for x in real_cmds), default=0.0)
    peak_sim_cmd = max((abs(x) for x in sim_c), default=0.0)

    def calc_overshoot_and_settle(targets: List[float], meas: List[float]) -> Tuple[float, float]:
        if len(targets) < 5:
            return 0.0, 0.0
        final_t = targets[-1]
        init_m = meas[0]
        span = abs(final_t - init_m)
        if span < 1e-3:
            err_peak = max(abs(m - final_t) for m in meas)
            return round(err_peak, 2), 0.0
        direction = 1.0 if final_t >= init_m else -1.0
        max_overshoot = max(0.0, max((m - final_t) * direction for m in meas))
        overshoot_pct = (max_overshoot / span) * 100.0
        band = max(0.03 * span, 0.05 if robot_type == 3 else (0.15 if robot_type == 2 else 0.8))
        settle_s = len(meas) * dt
        for i in range(len(meas) - 1, -1, -1):
            if abs(meas[i] - targets[i]) > band:
                settle_s = min(len(meas) * dt, (i + 1) * dt)
                break
        else:
            settle_s = 0.0
        return round(overshoot_pct, 1), round(settle_s * 1000.0, 0)

    real_os, real_settle_ms = calc_overshoot_and_settle(real_targets, real_meas)
    sim_os, sim_settle_ms = calc_overshoot_and_settle(real_targets, sim_m)

    real_rmse = math.sqrt(sum((a - b) ** 2 for a, b in zip(real_targets, real_meas)) / max(1, len(real_meas)))
    sim_rmse = math.sqrt(sum((a - b) ** 2 for a, b in zip(real_targets, sim_m)) / max(1, len(sim_m)))

    min_real_buf = min(real_bufs) if real_bufs else 60.0
    min_sim_buf = min(sim_b) if sim_b else 60.0

    verdict = "已生成推演对比"
    improved = False
    if mode == "shadow":
        diff_pct = ((peak_real_cmd - peak_sim_cmd) / max(1e-6, peak_real_cmd)) * 100.0
        if diff_pct > 8:
            verdict = f"开环影子输出峰值下降 {diff_pct:.1f}%，指令更平滑"
            improved = True
        else:
            verdict = "开环影子输出已叠加对比，请检查 P/I/D 与尖峰变化"
    elif robot_type == 2:
        if sim_cutoffs == 0 and real_cutoffs > 0:
            verdict = f"平行宇宙成功守住 60J 缓冲能量（最低 {min_sim_buf:.1f}J），避免了裁判系统断电！"
            improved = True
        elif min_sim_buf > min_real_buf + 5.0:
            verdict = f"缓冲能量最低点从 {min_real_buf:.1f}J 提升至 {min_sim_buf:.1f}J"
            improved = True
        else:
            verdict = f"缓冲能量仍偏低（最低 {min_sim_buf:.1f}J），建议启用闭环缩放或调高警戒线"
    else:
        if sim_os < real_os - 5.0 and sim_rmse < real_rmse:
            verdict = f"平行宇宙稳态显著改善！超调从 {real_os:.1f}% 降至 {sim_os:.1f}%，误差下降 {(1 - sim_rmse / max(1e-6, real_rmse)) * 100:.0f}%"
            improved = True
        elif sim_rmse < real_rmse * 0.85:
            verdict = f"跟踪误差 RMSE 从 {real_rmse:.2f} 降至 {sim_rmse:.2f}，响应更稳"
            improved = True
        elif sim_rmse > real_rmse * 1.15:
            verdict = f"警告：当前修改导致发散/误差放大（RMSE {real_rmse:.2f} → {sim_rmse:.2f}）"
        else:
            verdict = "与真实历史表现接近，可进一步微调参数或控制逻辑"

    return {
        "mode": mode,
        "improved": improved,
        "verdict": verdict,
        "peak_real_cmd": round(peak_real_cmd, 2),
        "peak_sim_cmd": round(peak_sim_cmd, 2),
        "real_overshoot_pct": real_os,
        "sim_overshoot_pct": sim_os,
        "real_settle_ms": int(real_settle_ms),
        "sim_settle_ms": int(sim_settle_ms),
        "real_rmse": round(real_rmse, 3),
        "sim_rmse": round(sim_rmse, 3),
        "min_real_buf_j": round(min_real_buf, 2),
        "min_sim_buf_j": round(min_sim_buf, 2),
        "real_cutoffs": real_cutoffs,
        "sim_cutoffs": sim_cutoffs,
    }


def _apply_checkpoint(state: MandomAlgoState, ckpt: MandomCheckpoint | Dict[str, Any]) -> None:
    """将 Checkpoint 快照恢复到 MandomAlgoState 结构体（精确复原积分/微分/斜坡/扩展槽）。"""
    if isinstance(ckpt, dict):
        state.integral = float(ckpt.get("integral", 0.0))
        state.prev_err = float(ckpt.get("prev_err", 0.0))
        state.prev_target = float(ckpt.get("prev_target", 0.0))
        state.filtered_target = float(ckpt.get("filtered_target", 0.0))
        state.prev_d = float(ckpt.get("prev_d", 0.0))
        state.last_out = float(ckpt.get("last_out", 0.0))
        state.tick = int(ckpt.get("tick", 0))
        um = ckpt.get("user_mem") or []
    else:
        state.integral = float(ckpt.integral)
        state.prev_err = float(ckpt.prev_err)
        state.prev_target = float(ckpt.prev_target)
        state.filtered_target = float(ckpt.filtered_target)
        state.prev_d = float(ckpt.prev_d)
        state.last_out = float(ckpt.last_out)
        state.tick = int(ckpt.tick)
        um = ckpt.user_mem or []
    for i in range(8):
        state.user_mem[i] = float(um[i]) if i < len(um) else 0.0


CHECKPOINT_SEMANTICS = "pre_step"
CHECKPOINT_SEMANTICS_LABEL = "控制算法执行前状态 (pre_step)"


def _find_nearest_checkpoint(
    frames: List[MandomFrame],
    target_idx: int,
    checkpoints: Optional[List[MandomCheckpoint]],
) -> Tuple[Optional[int], Optional[MandomCheckpoint]]:
    """
    查找时间戳 <= frames[target_idx].timestamp_us 的最近有效 Checkpoint 及其对应帧索引。
    （快照语义固定为 pre_step：保存调用 algo.step(frame[ck_idx]) 之前的控制器状态。）
    """
    if not checkpoints or not frames:
        return None, None
    target_ts = frames[target_idx].timestamp_us
    best_ck: Optional[MandomCheckpoint] = None
    for ck in checkpoints:
        if ck.timestamp_us <= target_ts:
            if best_ck is None or ck.timestamp_us >= best_ck.timestamp_us:
                best_ck = ck
    if best_ck is None:
        return None, None

    # 找到与 best_ck.timestamp_us 最匹配的帧下标（且不超过 target_idx）
    best_idx = 0
    best_diff = abs(frames[0].timestamp_us - best_ck.timestamp_us)
    for idx in range(target_idx + 1):
        d = abs(frames[idx].timestamp_us - best_ck.timestamp_us)
        if d < best_diff:
            best_diff = d
            best_idx = idx
    # 若快照时间戳距离最近帧超过 2 个采样周期，则视作无法精确对齐
    if len(frames) >= 2:
        step_us = max(1, frames[1].timestamp_us - frames[0].timestamp_us)
        if best_diff > step_us * 2:
            return None, None
    return best_idx, best_ck


def _frame_dt(frames: List[MandomFrame], k: int, nominal_dt: float) -> float:
    """使用相邻帧真实微秒时间戳间隔作为控制器 dt（兼容降采样/异步帧日志）。"""
    if k <= 0 or k >= len(frames):
        return nominal_dt
    delta_us = frames[k].timestamp_us - frames[k - 1].timestamp_us
    if delta_us <= 0:
        return nominal_dt
    dt_k = delta_us / 1_000_000.0
    if dt_k > 0.2:
        return nominal_dt
    return dt_k


def _prepare_controller_state(
    frames: List[MandomFrame],
    nominal_dt: float,
    algo: CompiledAlgo,
    p_struct: Any,
    target_index: int,
    checkpoints: Optional[List[MandomCheckpoint]] = None,
    initial_checkpoint: Optional[Dict[str, Any]] = None,
    use_checkpoint: bool = True,
    scope: str = "select_in_log",
) -> Tuple[MandomAlgoState, Dict[str, Any]]:
    """
    统一的状态初始化核心（供一致性自检、影子回放、闭环推演、参数扫描共用同一套逻辑）。

    快照语义：
      每条 Checkpoint 保存的是调用 algo.step(frame[ck_idx]) 之前的控制器状态（pre_step）。
      因此从 ck_idx 预热执行 range(ck_idx, target_index) 后，刚好到达 target_index 执行前的精确状态。

    场景区分（scope）：
      - "select_in_log"（默认）：用户在完整日志中选择回放起点 target_index，自动在完整日志与快照表
        中寻找 <= target_index 最近的 Checkpoint 并向后预热至 target_index；无快照时从第 0 帧冷启动。
      - "truncated_log"：模拟/处理已经被物理截断的文件（target_index 之前的帧不可用）。
        若恰好存在对齐 target_index 的快照则精确恢复；若仅存在更早快照但缺少中间过渡帧，明确标注
        missing_bridge_frames；若完全无快照则标注 cold_warmup_truncated。
    """
    if scope not in ("select_in_log", "truncated_log"):
        scope = "select_in_log"
    scope_label = "完整日志内选定起点" if scope == "select_in_log" else "已截断日志起点"

    state = MandomAlgoState()
    algo_in = MandomAlgoInput()
    algo_out = MandomAlgoOutput()
    target_ts = frames[target_index].timestamp_us

    def make_info(
        source: str,
        source_label: str,
        ck_idx: Optional[int],
        ck_t_ms: Optional[float],
        warmup_steps: int,
        missing_bridge: int,
        confidence: str,
        confidence_label: str,
        note: str,
    ) -> Dict[str, Any]:
        return {
            "source": source,
            "source_label": source_label,
            "scope": scope,
            "scope_label": scope_label,
            "checkpoint_semantics": CHECKPOINT_SEMANTICS,
            "checkpoint_semantics_label": CHECKPOINT_SEMANTICS_LABEL,
            "checkpoint_index": ck_idx,
            "checkpoint_t_ms": ck_t_ms,
            "warmup_steps": warmup_steps,
            "missing_bridge_frames": missing_bridge,
            "recovery_confidence": confidence,
            "recovery_confidence_label": confidence_label,
            "note": note,
        }

    # 1. 显式传入的 initial_checkpoint 优先级最高
    if use_checkpoint and initial_checkpoint is not None:
        _apply_checkpoint(state, initial_checkpoint)
        t_ms = round(target_ts / 1000.0, 2)
        return state, make_info(
            source="explicit_checkpoint",
            source_label="显式注入 pre_step 状态快照",
            ck_idx=target_index,
            ck_t_ms=t_ms,
            warmup_steps=0,
            missing_bridge=0,
            confidence="high",
            confidence_label="高（精确恢复）",
            note=f"已直接恢复起点 {t_ms:.3f}ms 处的显式 pre_step 状态快照（无需预热）。",
        )

    # 2. 处理“已截断日志”场景（禁止使用 target_index 之前的过渡帧）
    if scope == "truncated_log":
        step_us = int(round(nominal_dt * 1_000_000))
        if len(frames) >= 2:
            d0 = frames[1].timestamp_us - frames[0].timestamp_us
            if d0 > 0:
                step_us = d0

        exact_ck: Optional[MandomCheckpoint] = None
        earlier_ck: Optional[MandomCheckpoint] = None
        if use_checkpoint and checkpoints:
            for ck in checkpoints:
                if ck.timestamp_us <= target_ts:
                    if abs(target_ts - ck.timestamp_us) <= step_us // 2 + 1:
                        exact_ck = ck
                    elif earlier_ck is None or ck.timestamp_us > earlier_ck.timestamp_us:
                        earlier_ck = ck

        if exact_ck is not None:
            _apply_checkpoint(state, exact_ck)
            ck_ms = round(exact_ck.timestamp_us / 1000.0, 2)
            return state, make_info(
                source="checkpoint_exact",
                source_label=f"截断起点精确快照 (@{ck_ms / 1000.0:.3f}s)",
                ck_idx=target_index,
                ck_t_ms=ck_ms,
                warmup_steps=0,
                missing_bridge=0,
                confidence="high",
                confidence_label="高（精确恢复）",
                note=f"截断起点恰有对应的 pre_step 快照（{ck_ms:.2f}ms），已精确恢复。",
            )

        if earlier_ck is not None:
            missing_frames = max(1, int(round((target_ts - earlier_ck.timestamp_us) / max(1, step_us))))
            ck_ms = round(earlier_ck.timestamp_us / 1000.0, 2)
            return state, make_info(
                source="missing_bridge_frames",
                source_label=f"缺少过渡帧（最近快照 @{ck_ms / 1000.0:.3f}s）",
                ck_idx=None,
                ck_t_ms=ck_ms,
                warmup_steps=0,
                missing_bridge=missing_frames,
                confidence="low",
                confidence_label="低（缺少过渡帧）",
                note=f"检测到更早快照 @{ck_ms / 1000.0:.3f}s，但日志已截断，缺少 {missing_frames} 个过渡帧，无法无损预热至起点，已退回零状态。",
            )

        return state, make_info(
            source="cold_warmup_truncated",
            source_label="截断日志无快照（冷启动零状态）",
            ck_idx=None,
            ck_t_ms=None,
            warmup_steps=0,
            missing_bridge=0,
            confidence="low",
            confidence_label="低（起点无快照）",
            note="日志已截断且起点缺少 pre_step Checkpoint 快照，只能从零状态冷启动，回放可能明显失真。",
        )

    # 3. 完整日志内选定起点（默认）：寻找 <= target_index 的最近有效快照并预热过渡帧
    ck_idx, ck = (None, None)
    if use_checkpoint:
        ck_idx, ck = _find_nearest_checkpoint(frames, target_index, checkpoints)

    if ck_idx is not None and ck is not None:
        _apply_checkpoint(state, ck)
        start_k = ck_idx
        ck_t_ms = round(ck.timestamp_us / 1000.0, 2)
        warmup_steps = max(0, target_index - start_k)
        if warmup_steps == 0:
            source = "checkpoint_exact"
            label = f"MCKP 精确快照 (@{ck.timestamp_us / 1000.0:.3f}s)"
            note = f"起点恰与 pre_step 快照重合（{ck.timestamp_us / 1000.0:.3f}s），直接恢复零预热。"
        else:
            source = "checkpoint_warmup"
            label = f"MCKP 快照预热 (@{ck.timestamp_us / 1000.0:.3f}s + {warmup_steps}帧)"
            note = f"已从最近 pre_step 快照 @{ck.timestamp_us / 1000.0:.3f}s 预热 {warmup_steps} 帧过渡至 {target_ts / 1000.0:.3f}s。"
        confidence = "high"
        confidence_label = "高（精确恢复）"
    else:
        start_k = 0
        ck_t_ms = None
        warmup_steps = target_index
        source = "cold_warmup_full"
        label = f"冷启动从第0帧预热（{warmup_steps}帧）"
        if target_index == 0:
            confidence = "high"
            confidence_label = "高（完整日志起点）"
            note = "从完整日志第 0 帧冷启动，与初始状态一致。"
        else:
            confidence = "medium"
            confidence_label = "中（无快照，全历史预热）"
            note = f"未启用/未找到快照，已从完整日志第 0 帧预热 {warmup_steps} 帧；若日志录制前车已运行，仍可能缺失初始历史。"

    for k in range(start_k, target_index):
        f = frames[k]
        prev_f = frames[k - 1] if k > 0 else f
        algo_in.dt = _frame_dt(frames, k, nominal_dt)
        algo_in.target = f.target
        algo_in.measure = f.measure
        algo_in.rate = f.rate
        algo_in.prev_measure = prev_f.measure
        algo_in.power_limit = f.ref_power_limit
        algo_in.power_actual = f.ref_power_actual
        algo_in.buffer_energy = f.ref_buffer_energy
        algo_in.motor_rpm = float(f.motor_rpm)
        algo_in.vision_valid = float(f.vision_valid)
        algo_in.vision_age_ms = float(f.vision_age_ms)
        algo_in.ctrl_mode = float(f.ctrl_mode)
        algo.step(algo_in, state, p_struct, algo_out)

    return state, make_info(
        source=source,
        source_label=label,
        ck_idx=ck_idx,
        ck_t_ms=ck_t_ms,
        warmup_steps=warmup_steps,
        missing_bridge=0,
        confidence=confidence,
        confidence_label=confidence_label,
        note=note,
    )


def check_replay_consistency(
    frames: List[MandomFrame],
    sample_rate_hz: int,
    robot_type: int,
    algo: CompiledAlgo,
    params: Dict[str, Any],
    start_index: int = 0,
    end_index: Optional[int] = None,
    checkpoints: Optional[List[MandomCheckpoint]] = None,
    initial_checkpoint: Optional[Dict[str, Any]] = None,
    use_checkpoint: bool = True,
    scope: str = "select_in_log",
) -> Dict[str, Any]:
    """
    回放一致性自检：与正式影子回放/闭环推演完全共用 _prepare_controller_state()。

    - scope="select_in_log"（默认）：在完整日志里选择起点 start_index，自动寻找 <= start_index
      最近的 pre_step Checkpoint 并预热过渡帧，确保任意正常起点结果一致且与影子回放完全对齐！
    - scope="truncated_log"：显式模拟日志已在 start_index 处被物理截断（不含更早过渡帧），
      用于检测缺少快照或缺少过渡帧的真实风险。
    """
    n = len(frames)
    nominal_dt = 1.0 / max(1, sample_rate_hz)
    start_index = max(0, min(n - 1, int(start_index)))
    end_index = n if end_index is None else max(start_index + 1, min(n, int(end_index)))

    p_struct = make_param_struct(params)
    # 关键修复：统一传入完整 frames 与 checkpoints，由 scope 明确控制是否允许回看过渡帧！
    state, state_info = _prepare_controller_state(
        frames=frames,
        nominal_dt=nominal_dt,
        algo=algo,
        p_struct=p_struct,
        target_index=start_index,
        checkpoints=checkpoints,
        initial_checkpoint=initial_checkpoint,
        use_checkpoint=use_checkpoint,
        scope=scope,
    )

    algo_in = MandomAlgoInput()
    algo_out = MandomAlgoOutput()

    cmd_sq = p_sq = i_sq = d_sq = 0.0
    cmd_max = 0.0
    peak_ref = 0.0
    dts: List[float] = []
    clamped_frames = 0
    power_limited_frames = 0
    safety_cutoff_frames = 0
    has_pipeline_fields = False

    for k in range(start_index, end_index):
        f = frames[k]
        if f.aux1 != 0.0 or f.aux2 != 0.0 or f.aux3 != 0.0 or f.aux4 != 0.0:
            has_pipeline_fields = True
            if abs(f.aux1 - f.aux2) > 1e-2:
                clamped_frames += 1
            if abs(f.aux2 - f.cmd_out) > 1e-2:
                power_limited_frames += 1
            if abs(f.cmd_out - f.aux3) > 1e-2:
                safety_cutoff_frames += 1
        prev_f = frames[k - 1] if (k > start_index or (scope == "select_in_log" and k > 0)) else f
        dt_k = _frame_dt(frames, k, nominal_dt)
        if k > start_index:
            dts.append(dt_k)
        algo_in.dt = dt_k
        algo_in.target = f.target
        algo_in.measure = f.measure
        algo_in.rate = f.rate
        algo_in.prev_measure = prev_f.measure
        algo_in.power_limit = f.ref_power_limit
        algo_in.power_actual = f.ref_power_actual
        algo_in.buffer_energy = f.ref_buffer_energy
        algo_in.motor_rpm = float(f.motor_rpm)
        algo_in.vision_valid = float(f.vision_valid)
        algo_in.vision_age_ms = float(f.vision_age_ms)
        algo_in.ctrl_mode = float(f.ctrl_mode)

        algo.step(algo_in, state, p_struct, algo_out)

        err_cmd = algo_out.cmd_out - f.cmd_out
        cmd_sq += err_cmd * err_cmd
        p_sq += (algo_out.p_term - f.p_term) ** 2
        i_sq += (algo_out.i_term - f.i_term) ** 2
        d_sq += (algo_out.d_term - f.d_term) ** 2
        if abs(err_cmd) > cmd_max:
            cmd_max = abs(err_cmd)
        if abs(f.cmd_out) > peak_ref:
            peak_ref = abs(f.cmd_out)

    cnt = max(1, end_index - start_index)
    cmd_rmse = math.sqrt(cmd_sq / cnt)
    p_rmse = math.sqrt(p_sq / cnt)
    i_rmse = math.sqrt(i_sq / cnt)
    d_rmse = math.sqrt(d_sq / cnt)
    rel_pct = (cmd_rmse / max(1.0, peak_ref)) * 100.0 if peak_ref > 1e-6 else 0.0

    # 检测采样间隔与名义控制周期是否一致（例如将 1kHz 日志降采样至 250Hz）
    mean_dt = (sum(dts) / len(dts)) if dts else nominal_dt
    max_dt = max(dts) if dts else nominal_dt
    dt_mismatch = (mean_dt > nominal_dt * 1.15) or (max_dt > nominal_dt * 1.5)

    # 根因诊断
    reasons: List[str] = []
    if state_info["source"] == "missing_bridge_frames":
        reasons.append(f"日志已截断，虽存在更早快照但缺少 {state_info['missing_bridge_frames']} 个过渡帧")
    elif state_info["source"] == "cold_warmup_truncated":
        reasons.append("日志已截断且起点缺少 pre_step Checkpoint 快照（只能冷启动）")
    if dt_mismatch:
        reasons.append(f"检测到帧间隔与标称周期不匹配（均值 {mean_dt * 1000:.2f}ms vs 标称 {nominal_dt * 1000:.2f}ms，可能发生降采样或丢帧）")
    if i_rmse > 1.0 and i_rmse >= max(p_rmse, d_rmse) * 0.5:
        reasons.append(f"PID 积分项存在显著初值偏差（I项 RMSE={i_rmse:.2f}）")
    if d_rmse > 1.0:
        reasons.append(f"微分滤波历史存在偏差（D项 RMSE={d_rmse:.2f}）")
    if p_rmse > 1.0:
        reasons.append(f"比例/斜坡规划状态存在偏差（P项 RMSE={p_rmse:.2f}）")

    if cmd_rmse <= 0.5 and cmd_max <= 2.0 and not dt_mismatch:
        level = "pass"
        verdict = f"回放一致性通过（输出 RMSE={cmd_rmse:.4f}，最大误差={cmd_max:.4f}），后续算法对比结果可信。"
    elif cmd_rmse <= 50.0 and rel_pct < 5.0:
        level = "warn"
        verdict = f"回放存在偏差（RMSE={cmd_rmse:.2f}，最大误差={cmd_max:.2f}），建议先恢复 Checkpoint 快照或核查采样率。"
    else:
        level = "fail"
        verdict = f"回放一致性未通过（RMSE={cmd_rmse:.2f}，最大误差={cmd_max:.2f}），当前推演对比不可信！"

    if not reasons:
        reasons.append(state_info["note"])

    return {
        "level": level,
        "verdict": verdict,
        "diagnosis": "；".join(reasons),
        "start_index": start_index,
        "end_index": end_index,
        "start_t_ms": round(frames[start_index].timestamp_us / 1000.0, 2),
        "end_t_ms": round(frames[end_index - 1].timestamp_us / 1000.0, 2),
        "cmd_rmse": round(cmd_rmse, 4),
        "cmd_max_err": round(cmd_max, 4),
        "p_rmse": round(p_rmse, 4),
        "i_rmse": round(i_rmse, 4),
        "d_rmse": round(d_rmse, 4),
        "rel_pct": round(rel_pct, 3),
        "dt_mean_ms": round(mean_dt * 1000.0, 3),
        "dt_nominal_ms": round(nominal_dt * 1000.0, 3),
        "dt_mismatch": dt_mismatch,
        "state_info": state_info,
        "pipeline_summary": {
            "has_pipeline_fields": has_pipeline_fields,
            "clamped_frames": clamped_frames,
            "power_limited_frames": power_limited_frames,
            "safety_cutoff_frames": safety_cutoff_frames,
        },
    }


def simulate_counterfactual(
    frames: List[MandomFrame],
    sample_rate_hz: int,
    robot_type: int,
    algo: CompiledAlgo,
    params: Dict[str, Any],
    fork_index: int,
    mode: str = "closed_loop",
    plant_cache: Dict[str, Any] | None = None,
    checkpoints: Optional[List[MandomCheckpoint]] = None,
    initial_checkpoint: Optional[Dict[str, Any]] = None,
    use_checkpoint: bool = True,
    scope: str = "select_in_log",
) -> Dict[str, Any]:
    """执行开环影子重演（shadow）或局部闭环平行宇宙推演（closed_loop），与自检共用同一套状态恢复逻辑。"""
    n = len(frames)
    dt = 1.0 / max(1, sample_rate_hz)
    fork_index = max(0, min(n - 2, int(fork_index)))

    plant = plant_cache or identify_plant(frames, dt, robot_type, fork_index)
    a, b, c = plant["a"], plant["b"], plant["c"]
    dist = plant["dist"]
    pm = plant["power_model"]

    p_struct = make_param_struct(params)
    algo_in = MandomAlgoInput()
    algo_out = MandomAlgoOutput()

    sim_measure: List[float] = [f.measure for f in frames]
    sim_rate: List[float] = [f.rate for f in frames]
    sim_cmd: List[float] = [f.cmd_out for f in frames]
    sim_p: List[float] = [f.p_term for f in frames]
    sim_i: List[float] = [f.i_term for f in frames]
    sim_d: List[float] = [f.d_term for f in frames]
    sim_power: List[float] = [f.ref_power_actual for f in frames]
    sim_buf_j: List[float] = [f.ref_buffer_energy for f in frames]
    sim_p24v: List[int] = [f.power_24v_mask for f in frames]

    # 与 check_replay_consistency() 完全统一的状态初始化调用
    state, state_info = _prepare_controller_state(
        frames=frames,
        nominal_dt=dt,
        algo=algo,
        p_struct=p_struct,
        target_index=fork_index,
        checkpoints=checkpoints,
        initial_checkpoint=initial_checkpoint,
        use_checkpoint=use_checkpoint,
        scope=scope,
    )

    # 分叉点初始物理状态
    cur_pos = frames[fork_index].measure
    cur_vel = frames[fork_index].rate
    cur_buf = frames[fork_index].ref_buffer_energy
    cur_power = frames[fork_index].ref_power_actual
    prev_pos = frames[fork_index - 1].measure if fork_index > 0 else cur_pos
    cutoff_timer = 0.0

    for k in range(fork_index, n):
        f = frames[k]
        dt_k = _frame_dt(frames, k, dt)
        algo_in.dt = dt_k
        algo_in.target = f.target
        if mode == "shadow":
            algo_in.measure = f.measure
            algo_in.rate = f.rate
            algo_in.prev_measure = frames[k - 1].measure if k > 0 else f.measure
            algo_in.power_actual = f.ref_power_actual
            algo_in.buffer_energy = f.ref_buffer_energy
        else:
            algo_in.measure = cur_pos
            algo_in.rate = cur_vel
            algo_in.prev_measure = prev_pos
            algo_in.power_actual = cur_power
            algo_in.buffer_energy = cur_buf

        algo_in.power_limit = f.ref_power_limit
        algo_in.motor_rpm = float(f.motor_rpm) if mode == "shadow" else cur_vel * 100.0
        algo_in.vision_valid = float(f.vision_valid)
        algo_in.vision_age_ms = float(f.vision_age_ms)
        algo_in.ctrl_mode = float(f.ctrl_mode)

        algo.step(algo_in, state, p_struct, algo_out)
        cmd_k = algo_out.cmd_out
        if not math.isfinite(cmd_k):
            cmd_k = 0.0
        sim_cmd[k] = round(cmd_k, 3)
        sim_p[k] = round(algo_out.p_term, 3)
        sim_i[k] = round(algo_out.i_term, 3)
        sim_d[k] = round(algo_out.d_term, 3)

        if mode == "shadow":
            continue

        # 闭环平行宇宙：推进动力学 + 功率/60J 缓冲能量
        sim_measure[k] = round(cur_pos, 4)
        sim_rate[k] = round(cur_vel, 4)
        sim_power[k] = round(cur_power, 2)
        sim_buf_j[k] = round(cur_buf, 3)

        p24 = f.power_24v_mask | 0x07
        if robot_type == 2:
            if cutoff_timer > 0.0:
                cmd_applied = 0.0
                p24 = f.power_24v_mask & ~0x02
                cutoff_timer -= dt_k
            else:
                cmd_applied = cmd_k
            cur_power = _estimate_power(cmd_applied, cur_pos, pm) if (p24 & 0x02) else 2.0
            cur_buf = max(0.0, min(60.0, cur_buf + (f.ref_power_limit - cur_power) * dt_k))
            if cur_buf <= 0.05 and cutoff_timer <= 0.0:
                # 模拟裁判系统缓冲能量归零引发底盘 24V 断电 0.5s
                cutoff_timer = 0.5
                p24 &= ~0x02
            sim_p24v[k] = p24
            # 底盘模型：measure 是速度 (m/s)，一阶惯性 + 真实阻力扰动
            d_k = dist[k]
            prev_pos = cur_pos
            accel = a * cmd_applied - b * cur_pos - c + d_k
            cur_pos = max(-6.0, min(6.0, cur_pos + accel * dt_k))
            cur_vel = accel
        else:
            # 旋转关节/云台二阶刚体模型，采用 RK4 四阶龙格库塔积分
            d_k = dist[k]
            prev_pos = cur_pos
            pos0, vel0 = cur_pos, cur_vel

            def deriv(v_s: float) -> float:
                return a * cmd_k - b * v_s - c + d_k

            k1_p, k1_v = vel0, deriv(vel0)
            k2_p, k2_v = vel0 + 0.5 * dt_k * k1_v, deriv(vel0 + 0.5 * dt_k * k1_v)
            k3_p, k3_v = vel0 + 0.5 * dt_k * k2_v, deriv(vel0 + 0.5 * dt_k * k2_v)
            k4_p, k4_v = vel0 + dt_k * k3_v, deriv(vel0 + dt_k * k3_v)

            cur_pos = pos0 + (dt_k / 6.0) * (k1_p + 2.0 * k2_p + 2.0 * k3_p + k4_p)
            cur_vel = vel0 + (dt_k / 6.0) * (k1_v + 2.0 * k2_v + 2.0 * k3_v + k4_v)

            # 物理保护限幅防止发散时 JSON 出现 NaN/Inf
            max_p = 180.0 if robot_type == 1 else 6.0
            max_v = 1200.0 if robot_type == 1 else 45.0
            cur_pos = max(-max_p, min(max_p, cur_pos))
            cur_vel = max(-max_v, min(max_v, cur_vel))

    metrics = _compute_metrics(
        frames=frames,
        sim_measure=sim_measure,
        sim_cmd=sim_cmd,
        sim_buf_j=sim_buf_j,
        sim_p24v=sim_p24v,
        fork_index=fork_index,
        dt=dt,
        robot_type=robot_type,
        mode=mode,
    )

    return {
        "compile_ms": algo.compile_ms,
        "cache_hit": algo.cache_hit,
        "fork_index": fork_index,
        "state_info": state_info,
        "plant": {
            "label": plant["label"],
            "r2": plant["r2"],
            "a": round(plant["a"], 5),
            "b": round(plant["b"], 4),
            "c": round(plant["c"], 4),
            "equiv_inertia": plant["equiv_inertia"],
            "equiv_damping": plant["equiv_damping"],
        },
        "metrics": metrics,
        "series": {
            "measure": sim_measure,
            "rate": sim_rate,
            "cmd_out": sim_cmd,
            "p": sim_p,
            "i": sim_i,
            "d": sim_d,
            "power": sim_power,
            "buf_j": sim_buf_j,
            "p24v": sim_p24v,
        },
    }


def sweep_parameters(
    frames: List[MandomFrame],
    sample_rate_hz: int,
    robot_type: int,
    algo: CompiledAlgo,
    base_params: Dict[str, Any],
    fork_index: int,
    kp_values: List[float],
    kd_values: List[float],
    checkpoints: Optional[List[MandomCheckpoint]] = None,
    initial_checkpoint: Optional[Dict[str, Any]] = None,
    use_checkpoint: bool = True,
    scope: str = "select_in_log",
) -> List[Dict[str, Any]]:
    """批量参数网格扫描：与自检、影子回放、闭环推演统一使用相同的 Checkpoint 状态恢复逻辑。"""
    dt = 1.0 / max(1, sample_rate_hz)
    plant = identify_plant(frames, dt, robot_type, fork_index)
    results: List[Dict[str, Any]] = []

    for kp in kp_values:
        for kd in kd_values:
            p = dict(base_params)
            p["kp"] = kp
            p["kd"] = kd
            res = simulate_counterfactual(
                frames=frames,
                sample_rate_hz=sample_rate_hz,
                robot_type=robot_type,
                algo=algo,
                params=p,
                fork_index=fork_index,
                mode="closed_loop",
                plant_cache=plant,
                checkpoints=checkpoints,
                initial_checkpoint=initial_checkpoint,
                use_checkpoint=use_checkpoint,
                scope=scope,
            )
            m = res["metrics"]
            # 综合代价分（越低越好）
            if robot_type == 2:
                score = m["sim_cutoffs"] * 100.0 + max(0.0, 25.0 - m["min_sim_buf_j"]) * 3.0 + m["sim_rmse"] * 20.0
            else:
                score = m["sim_rmse"] * 2.0 + m["sim_overshoot_pct"] * 0.25 + m["sim_settle_ms"] * 0.01
            results.append({
                "kp": round(kp, 2),
                "kd": round(kd, 2),
                "score": round(score, 2),
                "overshoot_pct": m["sim_overshoot_pct"],
                "settle_ms": m["sim_settle_ms"],
                "rmse": m["sim_rmse"],
                "min_buf_j": m["min_sim_buf_j"],
                "cutoffs": m["sim_cutoffs"],
                "peak_cmd": m["peak_sim_cmd"],
            })

    results.sort(key=lambda r: r["score"])
    return results[:12]
