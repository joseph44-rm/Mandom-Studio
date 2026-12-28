"""Mandom 影子重演、最小二乘系统辨识与 RK4 局部闭环平行宇宙推演引擎。"""

from __future__ import annotations

import hashlib
import json
import math
import struct
from typing import Dict, Any, List, Tuple, Optional

from blackbox_codec import MandomCheckpoint, MandomFrame
from compiler_sandbox import (
    CompiledAlgo,
    MandomAlgoInput,
    MandomAlgoOutput,
    MandomAlgoState,
    make_param_struct,
)


class InvalidValue(ValueError):
    """记录首个非有限量，扫描时只剔除该候选。"""


def _check_values(k, fields, values):
    if not all(map(math.isfinite, values)):
        key = next(name for name, x in zip(fields, values) if not math.isfinite(x))
        raise InvalidValue(f"第 {k} 帧 {key} 出现 NaN 或 Inf")


# SDK 的输入与输出全部由 double 构成，状态中的 tick 是无符号整数。
_INPUT_NAMES = [name for name, _ in MandomAlgoInput._fields_]
_OUTPUT_NAMES = ["cmd_out", "p_term", "i_term", "d_term"] + [f"aux_out[{i}]" for i in range(4)]
_STATE_NAMES = [name for name, _ in MandomAlgoState._fields_[:6]] + [f"user_mem[{i}]" for i in range(8)]
_PARAM_NAMES = ["kp", "ki", "kd", "kf", "max_out", "max_i"] + [f"aux[{i}]" for i in range(8)]


def _check_state(k, state):
    _check_values(k, _STATE_NAMES, struct.unpack_from("6d", state) + tuple(state.user_mem))


def _checked_step(k, algo, inp, state, params, out):
    _check_values(k, _INPUT_NAMES, struct.unpack("12d", inp))
    _check_state(k, state)
    algo.step(inp, state, params, out)
    _check_values(k, _OUTPUT_NAMES, struct.unpack("8d", out))
    _check_state(k, state)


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
    if f.has_pipeline:
        return f.aux4
    return f.cmd_out


UINT32_MOD = 1 << 32

# 按车型/执行器量纲定义默认回放一致性容差（杜绝用 DJI 16384 电流阈值误判 DM4310 力矩！）
CONSISTENCY_PROFILES: Dict[int, Dict[str, float]] = {
    0: {"full_scale": 100.0,   "abs_rmse": 0.2,  "abs_max": 0.8,  "rel_pct": 0.5, "sustained_err": 0.3,  "sustained_frames": 10},
    1: {"full_scale": 16384.0, "abs_rmse": 0.5,  "abs_max": 2.0,  "rel_pct": 0.5, "sustained_err": 10.0, "sustained_frames": 10},
    2: {"full_scale": 15000.0, "abs_rmse": 0.5,  "abs_max": 2.0,  "rel_pct": 0.5, "sustained_err": 10.0, "sustained_frames": 10},
    3: {"full_scale": 24.0,    "abs_rmse": 0.05, "abs_max": 0.15, "rel_pct": 0.5, "sustained_err": 0.1,  "sustained_frames": 10},
}


def analyze_timestamps(
    frames: List[MandomFrame],
    nominal_dt: float,
    start_index: int = 0,
    end_index: Optional[int] = None,
) -> Dict[str, Any]:
    """
    展开 uint32 微秒时间戳回绕并全面检测周期异常：
    - 重复时间戳 (delta == 0)
    - 倒退时间戳 (非回绕的负跳变)
    - >200ms 大断层 (gap_count，严禁静默替换为正常 dt)
    - 降采样 / 周期抖动 / 丢帧估算
    """
    n = len(frames)
    if n == 0:
        return {
            "unwrapped_us": [],
            "dts": [],
            "mean_dt_ms": nominal_dt * 1000.0,
            "max_dt_ms": nominal_dt * 1000.0,
            "jitter_ms": 0.0,
            "gap_count": 0,
            "duplicate_count": 0,
            "backward_count": 0,
            "wrap_count": 0,
            "est_dropped_frames": 0,
            "dt_mismatch": False,
            "issues": ["空日志（0 帧）"],
        }

    end_index = n if end_index is None else max(start_index + 1, min(n, end_index))
    unwrapped: List[int] = [int(frames[0].timestamp_us)]
    wrap_count = 0
    backward_count = 0
    duplicate_count = 0
    gap_count = 0
    est_dropped = 0
    wrap_offset = 0
    dts_all: List[float] = [nominal_dt]

    for i in range(1, n):
        raw_prev = int(frames[i - 1].timestamp_us)
        raw_cur = int(frames[i].timestamp_us)
        diff = raw_cur - raw_prev
        in_slice = (start_index < i < end_index)
        if diff < -(UINT32_MOD // 2):
            # 识别为 uint32 微秒计数器自然溢出回绕（约 71.5 分钟一次）
            wrap_offset += UINT32_MOD
            if in_slice:
                wrap_count += 1
            diff += UINT32_MOD
        elif diff < 0:
            if in_slice:
                backward_count += 1
        elif diff == 0:
            if in_slice:
                duplicate_count += 1

        unwrapped.append(raw_cur + wrap_offset)
        if diff > 0:
            dt_s = diff / 1_000_000.0
            if in_slice:
                if dt_s > 0.2:
                    gap_count += 1
                if dt_s > nominal_dt * 1.5:
                    est_dropped += max(0, int(round(dt_s / max(1e-6, nominal_dt))) - 1)
            dts_all.append(dt_s)
        else:
            dts_all.append(0.0)

    slice_dts = [d for d in dts_all[start_index + 1:end_index] if d > 0.0]
    mean_dt = (sum(slice_dts) / len(slice_dts)) if slice_dts else nominal_dt
    max_dt = max(slice_dts) if slice_dts else nominal_dt
    var = (sum((d - mean_dt) ** 2 for d in slice_dts) / len(slice_dts)) if slice_dts else 0.0
    jitter = math.sqrt(var)
    dt_mismatch = (mean_dt > nominal_dt * 1.15) or (mean_dt < nominal_dt * 0.85) or (max_dt > nominal_dt * 1.5)

    issues: List[str] = []
    if gap_count > 0:
        issues.append(f"检测到 {gap_count} 处 >200ms 时间断层（最大 {max_dt * 1000:.1f}ms）")
    if backward_count > 0:
        issues.append(f"检测到 {backward_count} 处时间戳倒退")
    if duplicate_count > 0:
        issues.append(f"检测到 {duplicate_count} 处重复时间戳")
    if dt_mismatch and gap_count == 0:
        issues.append(f"检测到帧间隔与标称控制周期不匹配（均值 {mean_dt * 1000:.2f}ms vs 标称 {nominal_dt * 1000:.2f}ms，可能发生降采样或丢帧）")

    return {
        "unwrapped_us": unwrapped,
        "dts": dts_all,
        "mean_dt_ms": round(mean_dt * 1000.0, 3),
        "max_dt_ms": round(max_dt * 1000.0, 3),
        "jitter_ms": round(jitter * 1000.0, 3),
        "gap_count": gap_count,
        "duplicate_count": duplicate_count,
        "backward_count": backward_count,
        "wrap_count": wrap_count,
        "est_dropped_frames": est_dropped,
        "dt_mismatch": dt_mismatch,
        "issues": issues,
    }


def identify_plant(
    frames: List[MandomFrame],
    dt: float,
    robot_type: int,
    fork_index: int,
    compute_post_fork_residual: bool = True,
) -> Dict[str, Any]:
    """
    利用故障前的历史帧做最小二乘系统辨识（使用真实展开时间戳 dt_k）。
    - 模型系数 (a, b, c) 与功率模型严格只读取分叉点 fork_index 之前的数据；
    - 当 compute_post_fork_residual=True（条件推演模式）时，反算全程残差 dist[k] 供“沿用本次历史扰动的条件推演”；
    - 当 compute_post_fork_residual=False（独立预测模式）时，严禁读取任何 k > fork_index 的实测反馈，分叉后 dist[k]=0。
    """
    n = len(frames)
    default_pm = {"k_mech": 0.00032, "k_loss": 0.00000095, "p_idle": 10.0}
    defaults = {
        1: (0.085, 5.2, 0.0),    # 云台单轴 deg/s^2 per current
        2: (0.00072, 1.35, 0.0), # 底盘 m/s^2 per current
        3: (11.5, 2.2, 0.0),     # 关节 MIT rad/s^2 per N·m
    }
    def_a, def_b, def_c = defaults.get(robot_type, (0.08, 4.0, 0.0))
    res_src = "post_fork_measured_residual" if compute_post_fork_residual else "zero_post_fork_feedback"

    if n < 30:
        return {
            "a": def_a,
            "b": def_b,
            "c": def_c,
            "r2": 0.0,
            "dist": [0.0] * n,
            "residual_source": res_src,
            "power_model": dict(default_pm),
            "label": f"数据过短（仅 {n} 帧 < 30 帧），不建议闭环辨识",
            "identifiable": False,
            "equiv_inertia": round(1.0 / def_a, 4),
            "equiv_damping": round(def_b / def_a, 4),
        }

    # 严格禁止未来数据泄漏：模型辨识【只能】使用分叉点 fork_index 之前的数据！
    end_fit = max(0, min(fork_index, n - 1))
    ts_scope = frames if compute_post_fork_residual else frames[:end_fit + 1]
    ts_info = analyze_timestamps(ts_scope, dt)
    dts = ts_info["dts"]

    if end_fit < 30:
        return {
            "a": def_a,
            "b": def_b,
            "c": def_c,
            "r2": 0.0,
            "dist": [0.0] * n,
            "residual_source": res_src,
            "power_model": dict(default_pm),
            "label": f"分叉点前数据不足（仅 {end_fit} 帧 < 30 帧），禁止使用未来数据辨识，已切换为先验模型",
            "identifiable": False,
            "fit_end_index": end_fit,
            "equiv_inertia": round(1.0 / def_a, 4),
            "equiv_damping": round(def_b / def_a, 4),
        }
    s_uu = s_uw = s_u1 = 0.0
    s_ww = s_w1 = s_11 = 0.0
    s_ua = s_wa = s_1a = 0.0
    samples: List[Tuple[float, float, float]] = []

    for i in range(1, end_fit):
        f_prev = frames[i - 1]
        f_cur = frames[i]
        dt_i = dts[i] if i < len(dts) else dt
        if dt_i <= 1e-6 or dt_i > 0.2:
            continue
        if not f_prev.power_24v_mask or not f_cur.power_24v_mask or (robot_type == 2 and not (f_prev.power_24v_mask & 2)):
            continue
        if robot_type == 2:
            # 一阶速度模型：d(measure)/dt = a * cmd_out - b * measure - c
            alpha = (f_cur.measure - f_prev.measure) / dt_i
            state_x = f_prev.measure
            if abs(alpha) > 80.0:
                continue
        else:
            # 二阶旋转模型：d(rate)/dt = a * cmd_out - b * rate - c
            alpha = (f_cur.rate - f_prev.rate) / dt_i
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

    excited = len(samples) >= 10 and (s_uu - s_u1 ** 2 / len(samples)) > 1e-8 * max(1.0, s_uu)
    if sol is None or not all(map(math.isfinite, sol)) or sol[0] <= 1e-6 or not excited:
        a, b, c = def_a, def_b, def_c
        label = "激励不足，启用 RM 标准先验模型（预测置信度较低）"
        r2 = 0.0
        identifiable = False
    else:
        a = max(1e-5, sol[0])
        b = max(0.05, min(60.0, sol[1]))
        c = max(-500.0, min(500.0, sol[2]))
        mean_a = sum(x[2] for x in samples) / len(samples)
        ss_tot = sum((x[2] - mean_a) ** 2 for x in samples) + 1e-9
        ss_res = sum((x[2] - (a * x[0] - b * x[1] - c)) ** 2 for x in samples)
        r2 = max(0.0, min(1.0, 1.0 - ss_res / ss_tot))
        label = "最小二乘在线辨识成功"
        identifiable = True

    # 反解残差序列：
    # - 条件推演模式（compute_post_fork_residual=True）：读取全程实测数据反算残差（可能混入建模误差、噪声及随控制变化的接触力）
    # - 独立预测模式（compute_post_fork_residual=False）：严禁读取分叉后实测反馈，分叉后残差严格为 0.0
    dist = [0.0] * n
    dist_limit = (n - 1) if compute_post_fork_residual else max(0, end_fit - 1)
    for i in range(dist_limit):
        dt_i = dts[i + 1] if (i + 1) < len(dts) else dt
        if dt_i <= 1e-6 or dt_i > 0.2:
            dist[i] = 0.0
            continue
        u_act = _actual_actuator_cmd(frames[i])
        if robot_type == 2:
            alpha_real = (frames[i + 1].measure - frames[i].measure) / dt_i
            alpha_pred = a * u_act - b * frames[i].measure - c
            max_dist = 80.0
        else:
            alpha_real = (frames[i + 1].rate - frames[i].rate) / dt_i
            alpha_pred = a * u_act - b * frames[i].rate - c
            max_dist = 25000.0 if robot_type == 1 else 600.0
        d_val = alpha_real - alpha_pred
        dist[i] = max(-max_dist, min(max_dist, d_val))

    # 功率模型参数辨识（针对全向底盘 60J 缓冲能量工况）
    power_model = dict(default_pm)
    if robot_type == 2:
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
        "residual_source": res_src,
        "power_model": power_model,
        "label": label,
        "identifiable": identifiable,
        "valid_samples": len(samples),
        "fit_end_index": end_fit,
        "equiv_inertia": round(1.0 / a, 4),
        "equiv_damping": round(b / a, 4),
    }


def build_provenance_info(
    frames: List[MandomFrame],
    sample_rate_hz: int,
    candidate_code: Optional[str] = None,
    baseline_code: Optional[str] = None,
    candidate_params: Optional[Dict[str, Any]] = None,
    baseline_params: Optional[Dict[str, Any]] = None,
    log_meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """生成用于报告展示的基线代码、参数与日志身份溯源摘要。"""
    def _short_sha(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]

    def _canon_params(p: Optional[Dict[str, Any]]) -> str:
        if not p:
            return "{}"
        norm: Dict[str, Any] = {}
        for k in sorted(p.keys()):
            v = p[k]
            if isinstance(v, list):
                norm[k] = [round(float(x), 6) for x in v]
            elif isinstance(v, (int, float)):
                norm[k] = round(float(v), 6)
            else:
                norm[k] = v
        return json.dumps(norm, sort_keys=True, ensure_ascii=False)

    cand_code_str = (candidate_code or "").strip()
    base_code_str = (baseline_code or "").strip()
    cand_code_sha = _short_sha(cand_code_str) if cand_code_str else "未提供"
    base_code_sha = _short_sha(base_code_str) if base_code_str else "未绑定"
    code_matches = bool(cand_code_str and base_code_str and cand_code_str == base_code_str)

    cand_p_canon = _canon_params(candidate_params)
    base_p_canon = _canon_params(baseline_params)
    cand_p_sha = _short_sha(cand_p_canon) if candidate_params is not None else "未提供"
    base_p_sha = _short_sha(base_p_canon) if baseline_params is not None else "未绑定"
    params_match = bool(candidate_params is not None and baseline_params is not None and cand_p_canon == base_p_canon)

    changed_keys: List[str] = []
    if candidate_params is not None and baseline_params is not None:
        all_keys = sorted(set(candidate_params.keys()) | set(baseline_params.keys()))
        for k in all_keys:
            if _canon_params({k: candidate_params.get(k)}) != _canon_params({k: baseline_params.get(k)}):
                changed_keys.append(k)

    meta = log_meta or {}
    return {
        "log_identity": {
            "filename": meta.get("filename", "内存中帧序列"),
            "scene_name": meta.get("scene_name", ""),
            "content_sha256": meta.get("content_sha256", "未计算"),
            "protocol_version": meta.get("protocol_version", "V2.0" if (frames and frames[0].custom_values is not None) else "V1.0"),
            "frame_count": len(frames),
            "sample_rate_hz": sample_rate_hz,
            "binding_verified": bool(meta.get("binding_verified", False)),
            "binding_mode": meta.get("binding_mode", "direct_api"),
        },
        "baseline_code": {
            "algo_file": meta.get("algo_file", "未指定"),
            "baseline_sha256": base_code_sha,
            "candidate_sha256": cand_code_sha,
            "matches_baseline": code_matches if base_code_str else None,
        },
        "params_identity": {
            "baseline_sha256": base_p_sha,
            "candidate_sha256": cand_p_sha,
            "matches_baseline": params_match if baseline_params is not None else None,
            "changed_keys": changed_keys,
        },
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
    dts: Optional[List[float]] = None,
    max_out: float = 0.0,
) -> Dict[str, Any]:
    sl = slice(fork_index, len(frames))
    real_targets = [f.target for f in frames[sl]]

    sim_m = sim_measure[sl]
    sim_c = sim_cmd[sl]
    sim_b = sim_buf_j[sl]
    sim_cutoffs = sum(1 for p in sim_p24v[sl] if (p & 0x02) == 0)

    peak_sim_cmd = max((abs(x) for x in sim_c), default=0.0)
    # 第 i 帧的指令作用在 [t_i,t_{i+1})，最后一帧没有后续积分区间。
    step_dts = [(dts[j+1] if dts is not None else dt) for j in range(fork_index, len(frames)-1)] + [0.0]
    total_time = sum(step_dts)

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
        cum_t = [0.0] * len(meas)
        acc = 0.0
        for i in range(len(meas)):
            if i > 0:
                acc += step_dts[i - 1]
            cum_t[i] = acc
        settle_s = total_time
        for i in range(len(meas) - 1, -1, -1):
            if abs(meas[i] - targets[i]) > band:
                settle_s = min(total_time, cum_t[i])
                break
        else:
            settle_s = 0.0
        return round(overshoot_pct, 1), round(settle_s * 1000.0, 0)

    sim_os, sim_settle_ms = calc_overshoot_and_settle(real_targets, sim_m)
    sim_rmse = math.sqrt(sum((a - b) ** 2 for a, b in zip(real_targets, sim_m)) / max(1, len(sim_m)))

    # 综合控制指标：IAE / ISE / ITAE / 稳态误差 / 目标完成率 / 饱和时间 / 指令变化率
    iae = ise = itae = 0.0
    t_rel = 0.0
    sat_s = 0.0
    slew_max = 0.0
    sat_limit = max_out if max_out > 0 else (16384.0 if robot_type == 1 else (15000.0 if robot_type == 2 else 24.0))
    energy_proxy = 0.0
    for i in range(len(real_targets)):
        di = step_dts[i]
        err = real_targets[i] - sim_m[i]
        ae = abs(err)
        iae += ae * di
        ise += (err * err) * di
        itae += t_rel * ae * di
        t_rel += di
        if abs(sim_c[i]) >= sat_limit * 0.98:
            sat_s += di
        if i > 0 and step_dts[i - 1] > 1e-6:
            slew_max = max(slew_max, abs(sim_c[i] - sim_c[i - 1]) / step_dts[i - 1])
        energy_proxy += (sim_c[i] * sim_c[i]) * di

    tail_n = max(1, len(sim_m) // 10)
    steady_state_err = sum(abs(real_targets[-tail_n + i] - sim_m[-tail_n + i]) for i in range(tail_n)) / tail_n

    # 控制目标完成率（以推演起点状态 sim_m[0] 计算，确保 independent_rollout 完全不读取分叉后实测反馈！）
    sim_init_m = sim_m[0] if sim_m else 0.0
    target_span = abs(real_targets[-1] - sim_init_m) if real_targets else 0.0
    actual_progress = abs(sim_m[-1] - sim_init_m) if sim_m else 0.0
    if target_span > 0.5:
        completion_pct = max(0.0, min(100.0, (1.0 - steady_state_err / max(1e-6, target_span)) * 100.0))
    else:
        completion_pct = 100.0 if sim_rmse < 0.15 else max(0.0, min(100.0, (1.0 - sim_rmse) * 100.0))

    if mode == "independent_rollout":
        # 独立预测模式：严格禁止读取任何分叉后实测反馈（measure / cmd_out / ref_buffer_energy / power_24v_mask）！
        zero_gain_fault = (peak_sim_cmd < 1e-3 and target_span > 0.05)
        min_sim_buf = min(sim_b) if sim_b else 60.0
        if zero_gain_fault:
            verdict = "独立预测警告：控制器几乎无有效输出（全零增益/失效），未达成跟踪目标！"
            verdict_kind = "fail"
        elif robot_type == 2:
            if sim_cutoffs == 0 and min_sim_buf >= 10.0 and completion_pct >= 25.0:
                verdict = (
                    f"独立闭环预测完成（未读取分叉后实测反馈/零残差）：预测最低缓冲 {min_sim_buf:.1f}J、0 断电，速度目标误差 RMSE={sim_rmse:.3f}。"
                    "注：未注入未知坡度/打滑残差，需真车复测。"
                )
                verdict_kind = "independent_ok"
            else:
                verdict = (
                    f"独立闭环预测告警：预测最低缓冲 {min_sim_buf:.1f}J，断电 {sim_cutoffs} 帧，目标完成率 {completion_pct:.1f}%。"
                )
                verdict_kind = "warn"
        else:
            if completion_pct < 35.0 and target_span > 1.0:
                verdict = f"独立预测警告：目标完成率仅 {completion_pct:.1f}%（稳态误差 {steady_state_err:.2f}）！"
                verdict_kind = "fail"
            else:
                verdict = (
                    f"独立闭环预测完成（未读取分叉后实测反馈/零残差）：预测超调 {sim_os:.1f}%、调节时间 {int(sim_settle_ms)}ms、目标跟踪 RMSE={sim_rmse:.3f}。"
                    "注：仅反映分叉前辨识的线性模型响应，未包含真实未建模扰动。"
                )
                verdict_kind = "independent_ok"
        return {
            "mode": mode,
            "evidence_kind": "independent_model_rollout",
            "verdict_kind": verdict_kind,
            "improved": False,
            "verdict": verdict,
            "peak_real_cmd": None,
            "peak_sim_cmd": round(peak_sim_cmd, 2),
            "real_overshoot_pct": None,
            "sim_overshoot_pct": sim_os,
            "real_settle_ms": None,
            "sim_settle_ms": int(sim_settle_ms),
            "real_rmse": None,
            "sim_rmse": round(sim_rmse, 3),
            "pred_vs_real_rmse": None,
            "iae": round(iae, 3),
            "ise": round(ise, 3),
            "itae": round(itae, 3),
            "steady_state_err": round(steady_state_err, 3),
            "tracking_completion_pct": round(completion_pct, 1),
            "saturation_ms": int(round(sat_s * 1000.0)),
            "cmd_slew_max": round(slew_max, 1),
            "energy_proxy": round(energy_proxy, 2),
            "min_real_buf_j": None,
            "min_sim_buf_j": round(min_sim_buf, 2),
            "real_cutoffs": None,
            "sim_cutoffs": sim_cutoffs,
        }

    # 非独立预测模式（shadow / closed_loop 条件推演）：读取历史实测序列用于对照
    real_meas = [f.measure for f in frames[sl]]
    real_cmds = [f.cmd_out for f in frames[sl]]
    real_bufs = [f.ref_buffer_energy for f in frames[sl]]
    real_cutoffs = sum(1 for f in frames[sl] if (f.power_24v_mask & 0x02) == 0)
    peak_real_cmd = max((abs(x) for x in real_cmds), default=0.0)
    real_os, real_settle_ms = calc_overshoot_and_settle(real_targets, real_meas)
    real_rmse = math.sqrt(sum((a - b) ** 2 for a, b in zip(real_targets, real_meas)) / max(1, len(real_meas)))

    zero_gain_fault = (
        mode == "closed_loop"
        and peak_real_cmd > 1e-3
        and peak_sim_cmd < 1e-3
        and target_span > 0.05
    )

    min_real_buf = min(real_bufs) if real_bufs else 60.0
    min_sim_buf = min(sim_b) if sim_b else 60.0
    pred_vs_real_rmse = math.sqrt(sum((a - b) ** 2 for a, b in zip(real_meas, sim_m)) / max(1, len(sim_m)))

    verdict = "已生成推演对比"
    verdict_kind = "neutral"
    improved = False
    if mode == "shadow":
        diff_pct = ((peak_real_cmd - peak_sim_cmd) / max(1e-6, peak_real_cmd)) * 100.0
        verdict = (
            f"开环影子回放完成（指令峰值变化 {diff_pct:+.1f}%）。"
            "提示：开环回放仅反映相同历史输入下的输出变化，不能直接证明闭环稳定性提升。"
        )
        verdict_kind = "shadow_only"
        improved = False
    elif zero_gain_fault:
        verdict = "警告：控制器几乎无有效输出（全零增益/失效），未达成跟踪目标，判定为严重退化！"
        verdict_kind = "fail"
        improved = False
    elif robot_type == 2:
        if sim_cutoffs == 0 and real_cutoffs > 0 and completion_pct >= 25.0:
            verdict = f"平行宇宙成功守住 60J 缓冲能量（最低 {min_sim_buf:.1f}J），避免了裁判系统断电！"
            verdict_kind = "improved"
            improved = True
        elif min_sim_buf > min_real_buf + 5.0 and sim_rmse <= real_rmse * 1.1 and actual_progress > 0.2:
            verdict = f"缓冲能量最低点从 {min_real_buf:.1f}J 提升至 {min_sim_buf:.1f}J"
            verdict_kind = "improved"
            improved = True
        else:
            verdict = f"缓冲能量或跟踪性能仍不理想（最低 {min_sim_buf:.1f}J，目标完成率 {completion_pct:.1f}%）"
            verdict_kind = "warn"
    else:
        if completion_pct < 35.0 and target_span > 1.0:
            verdict = f"警告：目标完成率仅 {completion_pct:.1f}%（稳态误差 {steady_state_err:.2f}），当前参数未完成跟踪任务！"
            verdict_kind = "fail"
            improved = False
        elif sim_os < real_os - 5.0 and sim_rmse < real_rmse:
            verdict = f"平行宇宙稳态显著改善！超调从 {real_os:.1f}% 降至 {sim_os:.1f}%，误差下降 {(1 - sim_rmse / max(1e-6, real_rmse)) * 100:.0f}%"
            verdict_kind = "improved"
            improved = True
        elif sim_rmse < real_rmse * 0.85:
            verdict = f"跟踪误差 RMSE 从 {real_rmse:.2f} 降至 {sim_rmse:.2f}，响应更稳"
            verdict_kind = "improved"
            improved = True
        elif sim_rmse > real_rmse * 1.15:
            verdict = f"警告：当前修改导致发散/误差放大（RMSE {real_rmse:.2f} → {sim_rmse:.2f}）"
            verdict_kind = "warn"
        else:
            verdict = "与真实历史表现接近，可进一步微调参数或控制逻辑"

    return {
        "mode": mode,
        "evidence_kind": "open_loop_replay" if mode == "shadow" else "conditional_residual_rollout",
        "verdict_kind": verdict_kind,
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
        "pred_vs_real_rmse": round(pred_vs_real_rmse, 3),
        "iae": round(iae, 3),
        "ise": round(ise, 3),
        "itae": round(itae, 3),
        "steady_state_err": round(steady_state_err, 3),
        "tracking_completion_pct": round(completion_pct, 1),
        "saturation_ms": int(round(sat_s * 1000.0)),
        "cmd_slew_max": round(slew_max, 1),
        "energy_proxy": round(energy_proxy, 2),
        "min_real_buf_j": round(min_real_buf, 2),
        "min_sim_buf_j": round(min_sim_buf, 2),
        "real_cutoffs": real_cutoffs,
        "sim_cutoffs": sim_cutoffs,
    }


def _apply_checkpoint(state: MandomAlgoState, ckpt: MandomCheckpoint | Dict[str, Any]) -> int:
    """将 Checkpoint 快照恢复到 MandomAlgoState 结构体，并返回恢复的 state_mode。"""
    if isinstance(ckpt, dict):
        state.integral = float(ckpt.get("integral", 0.0))
        state.prev_err = float(ckpt.get("prev_err", 0.0))
        state.prev_target = float(ckpt.get("prev_target", 0.0))
        state.filtered_target = float(ckpt.get("filtered_target", 0.0))
        state.prev_d = float(ckpt.get("prev_d", 0.0))
        state.last_out = float(ckpt.get("last_out", 0.0))
        state.tick = int(ckpt.get("tick", 0))
        state_mode = int(ckpt.get("state_mode", 0))
        um = ckpt.get("user_mem") or []
    else:
        state.integral = float(ckpt.integral)
        state.prev_err = float(ckpt.prev_err)
        state.prev_target = float(ckpt.prev_target)
        state.filtered_target = float(ckpt.filtered_target)
        state.prev_d = float(ckpt.prev_d)
        state.last_out = float(ckpt.last_out)
        state.tick = int(ckpt.tick)
        state_mode = int(ckpt.state_mode)
        um = ckpt.user_mem or []
    for i in range(8):
        state.user_mem[i] = float(um[i]) if i < len(um) else 0.0
    return state_mode


CHECKPOINT_SEMANTICS = "pre_step"
CHECKPOINT_SEMANTICS_LABEL = "控制算法执行前状态 (pre_step)"


def _find_nearest_checkpoint(
    frames: List[MandomFrame],
    target_idx: int,
    checkpoints: Optional[List[MandomCheckpoint]],
    nominal_dt: float = 0.001,
) -> Tuple[Optional[int], Optional[MandomCheckpoint]]:
    """
    使用回绕展开后的 uint32 时间戳查找窗口内（>= frames[0] 且 <= frames[target_idx]）
    最近的 pre_step Checkpoint；拒绝窗口外的过期快照（防止误判高可信度！）。
    """
    if not checkpoints or not frames:
        return None, None
    # 快照保存的是同一帧调用前的状态。时间相近或重复的帧都无法唯一定位。
    by_time = {}
    for ck in checkpoints:
        by_time[ck.timestamp_us] = ck if ck.timestamp_us not in by_time else None
    positions = {}
    for idx in range(target_idx + 1):
        ts = frames[idx].timestamp_us
        if ts in by_time:
            positions[ts] = idx if ts not in positions else None
    for ts, idx in reversed(positions.items()):
        if idx is not None and by_time[ts] is not None:
            return idx, by_time[ts]
    return None, None


def _recovery_issue(info, dts, target, nominal):
    first = max(1, target - info["warmup_steps"])
    for k in range(first, target + 1):
        if not 0 < dts[k] <= min(.2, 1.5 * nominal):
            reason = f"预热或起点第 {k} 帧时间异常 ({dts[k] * 1000:.3f} ms)，无法逐拍恢复"
            info.update(recovery_confidence="low", recovery_confidence_label="低（时间不连续）", note=reason)
            return reason
    if info["source"] in ("missing_bridge_frames", "cold_warmup_truncated"):
        return info["note"]
    return None


def _frame_dt(frames: List[MandomFrame], k: int, nominal_dt: float) -> float:
    """使用相邻帧真实微秒时间戳间隔作为控制器 dt（兼容降采样/异步帧日志）。"""
    if k <= 0 or k >= len(frames):
        return nominal_dt
    delta_us = frames[k].timestamp_us - frames[k - 1].timestamp_us
    if delta_us < -(UINT32_MOD // 2):
        delta_us += UINT32_MOD
    if delta_us <= 0:
        return nominal_dt
    dt_k = delta_us / 1_000_000.0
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
        restored_mode: Optional[int] = None,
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
            "restored_state_mode": restored_mode,
            "warmup_steps": warmup_steps,
            "missing_bridge_frames": missing_bridge,
            "recovery_confidence": confidence,
            "recovery_confidence_label": confidence_label,
            "note": note,
        }

    # 1. 显式传入的 initial_checkpoint 优先级最高
    if use_checkpoint and initial_checkpoint is not None:
        if int(initial_checkpoint.get("timestamp_us", target_ts)) != target_ts:
            raise ValueError("外部快照必须与起点时间戳完全一致")
        rmode = _apply_checkpoint(state, initial_checkpoint)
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
            note=f"已直接恢复起点 {t_ms:.3f}ms 处的显式 pre_step 状态快照（state_mode={rmode}，无需预热）。",
            restored_mode=rmode,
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
                age = (target_ts - ck.timestamp_us) % UINT32_MOD
                if not age:
                    exact_ck = ck
                elif age < UINT32_MOD // 2 and (earlier_ck is None or age < (target_ts - earlier_ck.timestamp_us) % UINT32_MOD):
                    earlier_ck = ck

        if exact_ck is not None:
            rmode = _apply_checkpoint(state, exact_ck)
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
                note=f"截断起点恰有对应的 pre_step 快照（{ck_ms:.2f}ms，state_mode={rmode}），已精确恢复。",
                restored_mode=rmode,
            )

        if earlier_ck is not None:
            missing_frames = max(1, int(round(((target_ts - earlier_ck.timestamp_us) % UINT32_MOD) / max(1, step_us))))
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
        ck_idx, ck = _find_nearest_checkpoint(frames, target_index, checkpoints, nominal_dt)

    restored_mode: Optional[int] = None
    if ck_idx is not None and ck is not None:
        restored_mode = _apply_checkpoint(state, ck)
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
        _checked_step(k, algo, algo_in, state, p_struct, algo_out)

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
        restored_mode=restored_mode,
    )


def missing_inputs(frames):
    if not frames:
        return ["有效数据帧"]
    roles = frames[0].valid_roles
    if roles is None:
        return []
    return [name for role, name in enumerate(("目标", "反馈", "速度", "控制输出"), 1)
            if role not in roles]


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
    tolerances: Optional[Dict[str, float]] = None,
    provenance: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    回放一致性自检：与正式影子回放/闭环推演完全共用 _prepare_controller_state()。
    采用分车型/分通道绝对 + 相对 + 满量程归一化阈值，并全面检测 >200ms 断层、倒退、重复与回绕。
    """
    n = len(frames)
    if n == 0:
        raise ValueError("空日志（0 帧），无法执行回放一致性自检")
    if missing_inputs(frames):
        raise ValueError("缺少或无法唯一确定通道 " + "、".join(missing_inputs(frames)))
    nominal_dt = 1.0 / max(1, sample_rate_hz)
    start_index = max(0, min(n - 1, int(start_index)))
    end_index = n if end_index is None else max(start_index + 1, min(n, int(end_index)))

    prof = dict(CONSISTENCY_PROFILES.get(robot_type, CONSISTENCY_PROFILES[0]))
    if tolerances:
        prof.update({k: float(v) for k, v in tolerances.items() if k in prof})

    ts_info = analyze_timestamps(frames, nominal_dt, start_index=start_index, end_index=end_index)
    dts_all = ts_info["dts"]

    p_struct = make_param_struct(params)
    _check_values(start_index, _PARAM_NAMES, struct.unpack("14d", p_struct))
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
    sustained_cur = 0
    sustained_max = 0
    clamped_frames = 0
    power_limited_frames = 0
    safety_cutoff_frames = 0
    has_pipeline_fields = False
    first_divergence: Optional[Dict[str, Any]] = None

    # 识别是否真实记录了 PID 分量（V2.0 自定义通道若未记录 P/I/D，则标记为 None 不参与评价！）
    has_pid_terms = any(f.custom_values is None for f in frames[start_index:end_index])

    for k in range(start_index, end_index):
        f = frames[k]
        _check_values(k, ("cmd_out", "p_term", "i_term", "d_term"), (f.cmd_out, f.p_term, f.i_term, f.d_term))
        if f.has_pipeline:
            has_pipeline_fields = True
            if abs(f.aux1 - f.aux2) > 1e-2:
                clamped_frames += 1
            if abs(f.aux2 - f.cmd_out) > 1e-2:
                power_limited_frames += 1
            if abs(f.cmd_out - f.aux3) > 1e-2:
                safety_cutoff_frames += 1
        prev_f = frames[k - 1] if (k > start_index or (scope == "select_in_log" and k > 0)) else f
        dt_k = dts_all[k] if (k < len(dts_all) and dts_all[k] > 0.0) else nominal_dt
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

        _checked_step(k, algo, algo_in, state, p_struct, algo_out)

        err_cmd = algo_out.cmd_out - f.cmd_out
        abs_err = abs(err_cmd)
        if first_divergence is None and abs_err > prof["abs_rmse"]:
            first_divergence = {
                "index": k,
                "timestamp_ms": round(ts_info["unwrapped_us"][k] / 1000.0, 3),
                "logged_cmd": round(float(f.cmd_out), 4),
                "replayed_cmd": round(float(algo_out.cmd_out), 4),
                "abs_err": round(float(abs_err), 4),
                "threshold": prof["abs_rmse"],
            }
        cmd_sq += err_cmd * err_cmd
        if has_pid_terms:
            p_sq += (algo_out.p_term - f.p_term) ** 2
            i_sq += (algo_out.i_term - f.i_term) ** 2
            d_sq += (algo_out.d_term - f.d_term) ** 2
        if abs_err > cmd_max:
            cmd_max = abs_err
        if abs(f.cmd_out) > peak_ref:
            peak_ref = abs(f.cmd_out)
        if abs_err > prof["sustained_err"]:
            sustained_cur += 1
            sustained_max = max(sustained_max, sustained_cur)
        else:
            sustained_cur = 0

    cnt = max(1, end_index - start_index)
    cmd_rmse = math.sqrt(cmd_sq / cnt)
    p_rmse: Optional[float] = round(math.sqrt(p_sq / cnt), 4) if has_pid_terms else None
    i_rmse: Optional[float] = round(math.sqrt(i_sq / cnt), 4) if has_pid_terms else None
    d_rmse: Optional[float] = round(math.sqrt(d_sq / cnt), 4) if has_pid_terms else None
    rel_pct = (cmd_rmse / max(1e-6, peak_ref)) * 100.0 if peak_ref > 1e-6 else 0.0
    full_scale_pct = (cmd_max / max(1e-6, prof["full_scale"])) * 100.0
    dt_anomaly = bool(ts_info["dt_mismatch"] or ts_info["gap_count"] > 0 or ts_info["backward_count"] > 0 or ts_info["duplicate_count"] > 0)

    # 根因诊断（仅对实际已记录的字段做误差归因！）
    reasons: List[str] = []
    if state_info["source"] == "missing_bridge_frames":
        reasons.append(f"日志已截断，虽存在更早快照但缺少 {state_info['missing_bridge_frames']} 个过渡帧")
    elif state_info["source"] == "cold_warmup_truncated":
        reasons.append("日志已截断且起点缺少 pre_step Checkpoint 快照（只能冷启动）")
    reasons.extend(ts_info["issues"])
    if sustained_max >= int(prof["sustained_frames"]):
        reasons.append(f"存在持续性输出偏差（连续 {sustained_max} 帧超过 {prof['sustained_err']}）")
    if has_pid_terms:
        if i_rmse is not None and i_rmse > prof["abs_rmse"] and i_rmse >= max(p_rmse or 0.0, d_rmse or 0.0) * 0.5:
            reasons.append(f"PID 积分项存在显著偏差（I项 RMSE={i_rmse:.3f}）")
        if d_rmse is not None and d_rmse > prof["abs_rmse"]:
            reasons.append(f"微分滤波历史存在偏差（D项 RMSE={d_rmse:.3f}）")
        if p_rmse is not None and p_rmse > prof["abs_rmse"]:
            reasons.append(f"比例/斜坡规划状态存在偏差（P项 RMSE={p_rmse:.3f}）")
    else:
        reasons.append("V2 自定义通道未记录 P/I/D 分量，已按【未记录】跳过分项误差评价")

    if (
        cmd_rmse <= prof["abs_rmse"]
        and cmd_max <= prof["abs_max"]
        and rel_pct <= prof["rel_pct"]
        and not dt_anomaly
    ):
        level = "pass"
        verdict = f"回放一致性通过（输出 RMSE={cmd_rmse:.4f}，最大误差={cmd_max:.4f}，满量程占比={full_scale_pct:.2f}%），仅表示记录输入下的数值一致，版本请核对基线。"
    elif (
        cmd_rmse <= prof["abs_rmse"] * 40.0
        and full_scale_pct < 10.0
        and ts_info["gap_count"] == 0
        and ts_info["backward_count"] == 0
    ):
        level = "warn"
        verdict = f"回放存在偏差（RMSE={cmd_rmse:.4f}，最大误差={cmd_max:.4f}，满量程={full_scale_pct:.2f}%），请检查参数版本、快照或采样周期。"
    else:
        level = "fail"
        verdict = f"回放一致性未通过（RMSE={cmd_rmse:.4f}，最大误差={cmd_max:.4f}，满量程={full_scale_pct:.2f}%），当前推演对比不可信！"

    recovery_issue = _recovery_issue(state_info, dts_all, start_index, nominal_dt)
    if recovery_issue:
        reasons.insert(0, recovery_issue)
        level, verdict = "fail", recovery_issue
    if not reasons:
        reasons.append(state_info["note"])

    checkpoint_valid = not recovery_issue and state_info["source"] in ("explicit_checkpoint", "checkpoint_exact", "checkpoint_warmup")
    zero_state_warmup = state_info["source"] in ("cold_warmup_full", "cold_warmup_truncated", "missing_bridge_frames")
    prov = provenance if provenance is not None else build_provenance_info(frames, sample_rate_hz, candidate_params=params)

    numeric_level = level
    comparison_only = prov["log_identity"]["binding_mode"] == "unbound_view_only"
    if comparison_only:
        if level == "pass":
            level = "warn"
            verdict = f"数值在容差内（RMSE={cmd_rmse:.4f}），算法与参数版本未核实。"
        reasons.append("只比较当前输入下的控制输出，无法证明算法版本或用于调参推荐")
        if frames[0].valid_roles is not None:
            reasons.append("V2 只映射明确记录的角色，其余辅助输入使用接口默认值")
    return {
        "level": level,
        "recovery_issue": recovery_issue,
        "numeric_replay_level": numeric_level,
        "baseline_identity_verified": bool(prov["log_identity"]["binding_verified"]
            and prov["baseline_code"]["matches_baseline"] and prov["params_identity"]["matches_baseline"]),
        "recommendation_eligible": False,
        "evidence_kind": "numeric_comparison" if comparison_only else "baseline_replay_verification",
        "plant_confidence_note": "开环一致性通过仅说明原始控制器在已记录历史输入下可复现，不代表闭环动力学模型在撞击/打滑下绝对准确。",
        "explicit_state_only_note": "仅 MandomAlgoState_t（含 user_mem[8]）中显式保存的状态可从 MCKP 快照恢复；C 内部 static 变量、全局变量或未写入结构体的滤波器历史无法从快照恢复。",
        "checkpoint_valid": checkpoint_valid,
        "zero_state_warmup": zero_state_warmup,
        "first_divergence": first_divergence,
        "provenance": prov,
        "verdict": verdict,
        "diagnosis": "；".join(reasons),
        "start_index": start_index,
        "end_index": end_index,
        "start_t_ms": round(ts_info["unwrapped_us"][start_index] / 1000.0, 2),
        "end_t_ms": round(ts_info["unwrapped_us"][end_index - 1] / 1000.0, 2),
        "cmd_rmse": round(cmd_rmse, 4),
        "cmd_max_err": round(cmd_max, 4),
        "p_rmse": p_rmse,
        "i_rmse": i_rmse,
        "d_rmse": d_rmse,
        "has_pid_terms": has_pid_terms,
        "rel_pct": round(rel_pct, 3),
        "full_scale_pct": round(full_scale_pct, 3),
        "sustained_err_frames": sustained_max,
        "tolerances": prof,
        "dt_mean_ms": ts_info["mean_dt_ms"],
        "dt_max_ms": ts_info["max_dt_ms"],
        "dt_jitter_ms": ts_info["jitter_ms"],
        "dt_nominal_ms": round(nominal_dt * 1000.0, 3),
        "dt_mismatch": ts_info["dt_mismatch"],
        "time_health": {
            "gap_count": ts_info["gap_count"],
            "duplicate_count": ts_info["duplicate_count"],
            "backward_count": ts_info["backward_count"],
            "wrap_count": ts_info["wrap_count"],
            "est_dropped_frames": ts_info["est_dropped_frames"],
        },
        "state_info": state_info,
        "pipeline_summary": {
            "has_pipeline_fields": has_pipeline_fields,
            "clamped_frames": clamped_frames,
            "power_limited_frames": power_limited_frames,
            "safety_cutoff_frames": safety_cutoff_frames,
        },
    }


def _build_evidence_descriptor(mode: str) -> Dict[str, Any]:
    if mode == "shadow":
        return {
            "evidence_kind": "open_loop_replay",
            "mode_label": "开环影子回放（固定历史实测输入）",
            "uses_post_fork_feedback": True,
            "uses_post_fork_residual": False,
            "exogenous_inputs": [
                "timestamp_us", "target", "measure", "rate", "ref_power_limit",
                "ref_power_actual", "ref_buffer_energy", "motor_rpm",
                "vision_valid", "vision_age_ms", "ctrl_mode",
            ],
            "assumption_note": "固定历史传感器反馈重跑新代码，零物理建模误差，但无法反映新控制输出对未来物理状态的闭环影响。",
        }
    if mode == "independent_rollout":
        return {
            "evidence_kind": "independent_model_rollout",
            "mode_label": "独立闭环预测（零分叉后实测反馈/零残差）",
            "uses_post_fork_feedback": False,
            "uses_post_fork_residual": False,
            "exogenous_inputs": [
                "timestamp_us", "target", "ref_power_limit",
                "vision_valid", "vision_age_ms", "ctrl_mode",
            ],
            "assumption_note": "分叉后严格不读取实测反馈与反算残差（d_k=0），仅依靠分叉前拟合的低阶模型与外部目标指令独立推进，用于检验无残差补偿下的纯模型预测能力。",
        }
    return {
        "evidence_kind": "conditional_residual_rollout",
        "mode_label": "沿用本次历史扰动的条件推演",
        "uses_post_fork_feedback": True,
        "uses_post_fork_residual": True,
        "exogenous_inputs": [
            "timestamp_us", "target", "ref_power_limit",
            "vision_valid", "vision_age_ms", "ctrl_mode",
            "post_fork_residual_d_k",
        ],
        "assumption_note": "模型参数仅用分叉前数据拟合，但分叉后注入了由全程实测数据反算的残差 d_k。残差可能包含未建模误差、测量噪声以及随控制改变的接触力/摩擦力，仅代表假设扰动轨迹不变的条件推演，不构成独立预测证据。",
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
    initial_plant_state: Optional[Dict[str, float]] = None,
    provenance: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    执行三种严格区分证据边界的离线推演模式：
    1. shadow：开环影子回放（固定历史输入对比控制器输出，不依赖系统辨识）；
    2. closed_loop（别名 conditional_residual）：沿用本次历史扰动的条件推演（注入分叉后反算残差）；
    3. independent_rollout：独立闭环预测（分叉后严格不读取实测反馈与反算残差，d_k=0）。
    """
    n = len(frames)
    if n == 0:
        raise ValueError("空日志（0 帧），无法执行回放或推演")
    if missing_inputs(frames):
        raise ValueError("缺少或无法唯一确定通道 " + "、".join(missing_inputs(frames)))
    if mode == "conditional_residual":
        mode = "closed_loop"
    if mode not in ("shadow", "closed_loop", "independent_rollout"):
        raise ValueError(f"未知推演模式 {mode}")

    dt = 1.0 / max(1, sample_rate_hz)
    fork_index = max(0, min(max(0, n - 1), int(fork_index)))

    ts_info = analyze_timestamps(frames, dt)
    dts_all = ts_info["dts"]
    is_independent = (mode == "independent_rollout")

    if mode in ("closed_loop", "independent_rollout"):
        if n < 30:
            raise ValueError(f"数据过短（仅 {n} 帧 < 30 帧），无法执行可靠的闭环动力学辨识；请改用开环影子回放或查看原始波形。")
        want_res_src = "zero_post_fork_feedback" if is_independent else "post_fork_measured_residual"
        if plant_cache is not None and plant_cache.get("residual_source") == want_res_src:
            plant = plant_cache
        else:
            plant = identify_plant(
                frames, dt, robot_type, fork_index,
                compute_post_fork_residual=(not is_independent),
            )
    else:
        # 开环影子回放完全独立于系统辨识，支持 1 帧 / 10 帧 / 25 帧等极短日志
        plant = {
            "a": 0.0, "b": 0.0, "c": 0.0, "r2": 0.0,
            "dist": [0.0] * n,
            "residual_source": "none",
            "power_model": {"k_mech": 0.0, "k_loss": 0.0, "p_idle": 0.0},
            "label": "开环影子回放（跳过动力学辨识）",
            "identifiable": False,
            "equiv_inertia": 0.0,
            "equiv_damping": 0.0,
        }

    a, b, c = plant["a"], plant["b"], plant["c"]
    dist = plant["dist"]
    pm = plant["power_model"]

    p_struct = make_param_struct(params)
    _check_values(fork_index, _PARAM_NAMES, struct.unpack("14d", p_struct))
    algo_in = MandomAlgoInput()
    algo_out = MandomAlgoOutput()

    # 分叉前片段拷贝自历史帧；independent_rollout 在分叉点之后绝不预填任何实测反馈值！
    if is_independent:
        pre = frames[:fork_index]
        tail_zeros_f = [0.0] * (n - fork_index)
        tail_p24 = [0x07] * (n - fork_index)
        sim_measure = [f.measure for f in pre] + list(tail_zeros_f)
        sim_rate = [f.rate for f in pre] + list(tail_zeros_f)
        sim_cmd = [f.cmd_out for f in pre] + list(tail_zeros_f)
        sim_p = [f.p_term for f in pre] + list(tail_zeros_f)
        sim_i = [f.i_term for f in pre] + list(tail_zeros_f)
        sim_d = [f.d_term for f in pre] + list(tail_zeros_f)
        sim_power = [f.ref_power_actual for f in pre] + list(tail_zeros_f)
        sim_buf_j = [f.ref_buffer_energy for f in pre] + list(tail_zeros_f)
        sim_p24v = [f.power_24v_mask for f in pre] + list(tail_p24)
    else:
        sim_measure = [f.measure for f in frames]
        sim_rate = [f.rate for f in frames]
        sim_cmd = [f.cmd_out for f in frames]
        sim_p = [f.p_term for f in frames]
        sim_i = [f.i_term for f in frames]
        sim_d = [f.d_term for f in frames]
        sim_power = [f.ref_power_actual for f in frames]
        sim_buf_j = [f.ref_buffer_energy for f in frames]
        sim_p24v = [f.power_24v_mask for f in frames]

    # 与 check_replay_consistency() 完全统一的状态初始化调用（仅读取 < fork_index 的历史帧/快照）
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

    # 分叉点初始物理状态（支持显式指定 initial_plant_state，否则取分叉时刻 fork_index 的瞬时初值）
    if initial_plant_state is not None:
        cur_pos = float(initial_plant_state.get("measure", 0.0))
        cur_vel = float(initial_plant_state.get("rate", 0.0))
        cur_buf = float(initial_plant_state.get("buffer_energy", 60.0))
        cur_power = float(initial_plant_state.get("power_actual", 0.0))
        prev_pos = float(initial_plant_state.get("prev_measure", frames[fork_index - 1].measure if fork_index > 0 else cur_pos))
        init_p24 = int(initial_plant_state.get("power_24v_mask", 0x07))
    else:
        cur_pos = frames[fork_index].measure
        cur_vel = frames[fork_index].rate
        cur_buf = frames[fork_index].ref_buffer_energy
        cur_power = frames[fork_index].ref_power_actual
        prev_pos = frames[fork_index - 1].measure if fork_index > 0 else cur_pos
        init_p24 = frames[fork_index].power_24v_mask
    recovery_issue = _recovery_issue(state_info, dts_all, fork_index, dt)
    initial_cut = robot_type == 2 and not (init_p24 & 2)
    cutoff_timer = 0.0
    if initial_cut:
        cutoff_timer = float((initial_plant_state or {}).get("cutoff_remaining_s", 0.5))
        if not math.isfinite(cutoff_timer) or cutoff_timer <= 0:
            raise ValueError("断电初值需要正的剩余保护时间")
        state_info["note"] += f" 起点断电，假设剩余保护时间 {cutoff_timer:g} 秒。"
    applied = [_actual_actuator_cmd(row) for row in frames[:fork_index]] + [None] * (n - fork_index)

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

        _checked_step(k, algo, algo_in, state, p_struct, algo_out)
        cmd_k = algo_out.cmd_out
        sim_cmd[k] = round(cmd_k, 3)
        sim_p[k] = round(algo_out.p_term, 3)
        sim_i[k] = round(algo_out.i_term, 3)
        sim_d[k] = round(algo_out.d_term, 3)

        if mode == "shadow":
            continue

        # 推进动力学 + 功率/60J 缓冲能量
        sim_measure[k] = round(cur_pos, 4)
        sim_rate[k] = round(cur_vel, 4)
        sim_power[k] = round(cur_power, 2)
        sim_buf_j[k] = round(cur_buf, 3)

        dt_k = dts_all[k+1] if k+1 < n else 0.0
        base_p24 = (init_p24 | 2) if initial_cut else init_p24
        p24 = base_p24
        d_k = 0.0 if is_independent else dist[k]
        if robot_type == 2:
            if cutoff_timer > 0.0:
                cmd_applied = 0.0
                p24 = base_p24 & ~0x02
                cutoff_timer -= dt_k
            else:
                cmd_applied = cmd_k
            applied[k] = round(cmd_applied, 3)
            cur_power = _estimate_power(cmd_applied, cur_pos, pm) if (p24 & 0x02) else 2.0
            cur_buf = max(0.0, min(60.0, cur_buf + (f.ref_power_limit - cur_power) * dt_k))
            if cur_buf <= 0.05 and cutoff_timer <= 0.0:
                # 模拟裁判系统缓冲能量归零引发底盘 24V 断电 0.5s
                cutoff_timer = 0.5  # 当前拍消耗完能量，下一拍起切断
            sim_p24v[k] = p24
            prev_pos = cur_pos
            accel = a * cmd_applied - b * cur_pos - c + d_k
            cur_pos = max(-6.0, min(6.0, cur_pos + accel * dt_k))
            cur_vel = accel
        else:
            applied[k] = round(cmd_k, 3)
            sim_p24v[k] = p24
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
        dts=dts_all,
        max_out=float(params.get("max_out", 0.0)),
    )

    checkpoint_valid = not recovery_issue and state_info["source"] in ("explicit_checkpoint", "checkpoint_exact", "checkpoint_warmup")
    zero_state_warmup = state_info["source"] in ("cold_warmup_full", "cold_warmup_truncated", "missing_bridge_frames")
    prov = provenance if provenance is not None else build_provenance_info(frames, sample_rate_hz, candidate_params=params)

    reasons = []
    if not plant["identifiable"]:
        reasons.append("历史激励不足，仅使用先验模型演示")
    if n - fork_index < 5:
        reasons.append("评估区间少于 5 帧")
    if recovery_issue:
        reasons.append(recovery_issue)
    if any(not 0 < x <= 1.5 * dt for x in dts_all[fork_index + 1:]):
        reasons.append("分叉后时间不连续")
    if max(abs(f.target - sim_measure[fork_index]) for f in frames[fork_index:]) < 1e-6:
        reasons.append("目标变化过小，无法评价跟踪改善")
    metrics["recommendation_eligible"] = mode != "shadow" and not reasons
    if reasons and mode != "shadow":
        metrics.update(improved=False, verdict_kind="insufficient_evidence",
                       verdict="、".join(reasons) + "。结果仅供查看，不作调参推荐。")
    numbers = {key: x for key, x in metrics.items() if isinstance(x, float)}
    _check_values(n-1, numbers.keys(), tuple(numbers.values()))
    roles = frames[0].valid_roles
    if roles is not None and robot_type != 2:
        if 6 not in roles:
            metrics.update(min_sim_buf_j=None, min_real_buf_j=None)
            sim_buf_j = [None] * n
        if 5 not in roles:
            sim_power = [None] * n
        sim_p24v = [None] * n
    return {
        "compile_ms": algo.compile_ms,
        "cache_hit": algo.cache_hit,
        "fork_index": fork_index,
        "mode": mode,
        "evidence": _build_evidence_descriptor(mode),
        "checkpoint_valid": checkpoint_valid,
        "zero_state_warmup": zero_state_warmup,
        "provenance": prov,
        "state_info": state_info,
        "plant": {
            "label": plant["label"],
            "identifiable": plant["identifiable"],
            "valid_samples": plant.get("valid_samples", 0),
            "source": "none" if mode == "shadow" else ("fit" if plant["identifiable"] else "prior"),
            "r2": plant["r2"],
            "a": round(plant["a"], 5),
            "b": round(plant["b"], 4),
            "c": round(plant["c"], 4),
            "residual_source": plant.get("residual_source", "post_fork_measured_residual"),
            "equiv_inertia": plant["equiv_inertia"],
            "equiv_damping": plant["equiv_damping"],
        },
        "metrics": metrics,
        "series": {
            "measure": sim_measure,
            "rate": sim_rate,
            "cmd_out": sim_cmd,
            "applied_cmd": applied,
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
    mode: str = "closed_loop",
    initial_plant_state: Optional[Dict[str, float]] = None,
) -> List[Dict[str, Any]]:
    """批量参数网格扫描：与自检、影子回放、闭环推演统一使用相同的 Checkpoint 状态恢复逻辑。"""
    dt = 1.0 / max(1, sample_rate_hz)
    if mode == "conditional_residual":
        mode = "closed_loop"
    if mode not in ("closed_loop", "independent_rollout"):
        raise ValueError("参数扫描需要条件推演或独立预测")
    fork_index = max(0, min(len(frames) - 1, fork_index))
    plant = identify_plant(frames, dt, robot_type, fork_index,
                           compute_post_fork_residual=mode != "independent_rollout")
    results: List[Dict[str, Any]] = []
    rejected = []

    for kp in kp_values:
        for kd in kd_values:
            p = dict(base_params)
            p["kp"] = kp
            p["kd"] = kd
            try:
                res = simulate_counterfactual(
                    frames=frames,
                    sample_rate_hz=sample_rate_hz,
                    robot_type=robot_type,
                    algo=algo.fresh_instance() if isinstance(algo, CompiledAlgo) else algo,
                    params=p,
                    fork_index=fork_index,
                    mode=mode,
                    initial_plant_state=initial_plant_state,
                    plant_cache=plant,
                    checkpoints=checkpoints,
                    initial_checkpoint=initial_checkpoint,
                    use_checkpoint=use_checkpoint,
                    scope=scope,
                )
            except (InvalidValue, OverflowError) as exc:
                rejected.append(str(exc))
                continue
            m = res["metrics"]
            if not m["recommendation_eligible"]:
                raise ValueError(m["verdict"])
            # 综合代价分（越低越好；对未完成跟踪/零增益参数施加高额惩罚，杜绝误排第一）
            completion_pen = max(0.0, 75.0 - m["tracking_completion_pct"]) * 5.0
            if robot_type == 2:
                score = m["sim_cutoffs"] * 100.0 + max(0.0, 25.0 - m["min_sim_buf_j"]) * 3.0 + m["sim_rmse"] * 20.0 + completion_pen
            else:
                score = m["sim_rmse"] * 2.0 + m["sim_overshoot_pct"] * 0.25 + m["sim_settle_ms"] * 0.01 + completion_pen
            if not math.isfinite(score):
                rejected.append("评分非有限")
                continue
            results.append({
                "kp": kp,
                "kd": kd,
                "mode": mode,
                "score": round(score, 2),
                "overshoot_pct": m["sim_overshoot_pct"],
                "settle_ms": m["sim_settle_ms"],
                "rmse": m["sim_rmse"],
                "iae": m["iae"],
                "ise": m["ise"],
                "itae": m["itae"],
                "tracking_completion_pct": m["tracking_completion_pct"],
                "min_buf_j": m["min_sim_buf_j"],
                "cutoffs": m["sim_cutoffs"],
                "peak_cmd": m["peak_sim_cmd"],
                "metrics": m,
            })

    if rejected and not results:
        raise ValueError("所有候选均无效，首个异常 " + rejected[0])
    results.sort(key=lambda r: r["score"])
    return results[:12]
