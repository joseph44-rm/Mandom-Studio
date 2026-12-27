"""Mandom 影子重演、最小二乘系统辨识与 RK4 局部闭环平行宇宙推演引擎。"""

from __future__ import annotations

import math
from typing import Dict, Any, List, Tuple

from blackbox_codec import MandomFrame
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
        u = f_prev.cmd_out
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

    # 反解全程真实外部扰动加速度序列（保留真实的碰撞/颠簸/摩擦突变）
    dist = [0.0] * n
    for i in range(n - 1):
        if robot_type == 2:
            alpha_real = (frames[i + 1].measure - frames[i].measure) / dt
            alpha_pred = a * frames[i].cmd_out - b * frames[i].measure - c
            max_dist = 80.0
        else:
            alpha_real = (frames[i + 1].rate - frames[i].rate) / dt
            alpha_pred = a * frames[i].cmd_out - b * frames[i].rate - c
            max_dist = 25000.0 if robot_type == 1 else 600.0
        d_val = alpha_real - alpha_pred
        dist[i] = max(-max_dist, min(max_dist, d_val))

    # 功率模型参数辨识（针对全向底盘 60J 缓冲能量工况）
    power_model = {"k_mech": 0.00032, "k_loss": 0.00000095, "p_idle": 10.0}
    if robot_type == 2:
        # 使用真实历史功率反标定等效功率系数
        est_pairs = []
        for i in range(1, end_fit):
            f = frames[i]
            if (f.power_24v_mask & 0x02) == 0 or abs(f.cmd_out) < 400:
                continue
            w_rad = abs(f.measure * 10.0)
            p_base = 0.00032 * abs(f.cmd_out * w_rad) + 0.00000095 * (f.cmd_out ** 2) + 10.0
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


def simulate_counterfactual(
    frames: List[MandomFrame],
    sample_rate_hz: int,
    robot_type: int,
    algo: CompiledAlgo,
    params: Dict[str, Any],
    fork_index: int,
    mode: str = "closed_loop",
    plant_cache: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """执行开环影子重演（shadow）或局部闭环平行宇宙推演（closed_loop）。"""
    n = len(frames)
    dt = 1.0 / max(1, sample_rate_hz)
    fork_index = max(0, min(n - 2, int(fork_index)))

    plant = plant_cache or identify_plant(frames, dt, robot_type, fork_index)
    a, b, c = plant["a"], plant["b"], plant["c"]
    dist = plant["dist"]
    pm = plant["power_model"]

    p_struct = make_param_struct(params)
    state = MandomAlgoState()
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

    # 先用分叉点前的真实历史热身控制器状态（保持与真机相同的内部状态起点）
    for k in range(fork_index):
        f = frames[k]
        prev_f = frames[k - 1] if k > 0 else f
        algo_in.dt = dt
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
        if mode == "shadow":
            sim_cmd[k] = round(algo_out.cmd_out, 3)
            sim_p[k] = round(algo_out.p_term, 3)
            sim_i[k] = round(algo_out.i_term, 3)
            sim_d[k] = round(algo_out.d_term, 3)

    # 分叉点初始物理状态
    cur_pos = frames[fork_index].measure
    cur_vel = frames[fork_index].rate
    cur_buf = frames[fork_index].ref_buffer_energy
    cur_power = frames[fork_index].ref_power_actual
    prev_pos = frames[fork_index - 1].measure if fork_index > 0 else cur_pos
    cutoff_timer = 0.0

    for k in range(fork_index, n):
        f = frames[k]
        algo_in.dt = dt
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
                cutoff_timer -= dt
            else:
                cmd_applied = cmd_k
            cur_power = _estimate_power(cmd_applied, cur_pos, pm) if (p24 & 0x02) else 2.0
            cur_buf = max(0.0, min(60.0, cur_buf + (f.ref_power_limit - cur_power) * dt))
            if cur_buf <= 0.05 and cutoff_timer <= 0.0:
                # 模拟裁判系统缓冲能量归零引发底盘 24V 断电 0.5s
                cutoff_timer = 0.5
                p24 &= ~0x02
            sim_p24v[k] = p24
            # 底盘模型：measure 是速度 (m/s)，一阶惯性 + 真实阻力扰动
            d_k = dist[k]
            prev_pos = cur_pos
            accel = a * cmd_applied - b * cur_pos - c + d_k
            cur_pos = max(-6.0, min(6.0, cur_pos + accel * dt))
            cur_vel = accel
        else:
            # 旋转关节/云台二阶刚体模型，采用 RK4 四阶龙格库塔积分
            d_k = dist[k]
            prev_pos = cur_pos
            pos0, vel0 = cur_pos, cur_vel

            def deriv(v_s: float) -> float:
                return a * cmd_k - b * v_s - c + d_k

            k1_p, k1_v = vel0, deriv(vel0)
            k2_p, k2_v = vel0 + 0.5 * dt * k1_v, deriv(vel0 + 0.5 * dt * k1_v)
            k3_p, k3_v = vel0 + 0.5 * dt * k2_v, deriv(vel0 + 0.5 * dt * k2_v)
            k4_p, k4_v = vel0 + dt * k3_v, deriv(vel0 + dt * k3_v)

            cur_pos = pos0 + (dt / 6.0) * (k1_p + 2.0 * k2_p + 2.0 * k3_p + k4_p)
            cur_vel = vel0 + (dt / 6.0) * (k1_v + 2.0 * k2_v + 2.0 * k3_v + k4_v)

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
) -> List[Dict[str, Any]]:
    """批量参数网格扫描：离线快速评估多组 PID/MIT 参数在真实翻车切片中的表现。"""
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
