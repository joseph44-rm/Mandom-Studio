"""免编译器内置 PID 快速开环重算引擎（纯 Python，零 GCC 依赖）。

用于日常调试（尤其直接导入 VOFA+ / CSV 数值表时）：
无需先安装编译器或改写 Mandom_AlgoStep C 函数，即可拖动 Kp / Ki / Kd 滑块
在固定历史输入下秒级对比控制器输出曲线与历史真实输出差异。

证据边界：仅做固定历史输入下的开环输出对比，不等价于闭环稳定性或固件版本验证。
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from blackbox_codec import MandomFrame
from sim_engine import _solve_linear_3x3, analyze_timestamps


def _extract_channel(frames: List[MandomFrame], spec: Any) -> Optional[List[Optional[float]]]:
    """根据字段名（如 'target'）或自定义通道索引（如 'ch:0' 或 0）提取序列。"""
    if spec is None or spec == "":
        return None
    if isinstance(spec, int):
        idx = spec
        return [
            float(f.custom_values[idx])
            if f.custom_values is not None and 0 <= idx < len(f.custom_values) and math.isfinite(f.custom_values[idx])
            else None
            for f in frames
        ]
    s = str(spec)
    if s.startswith("ch:"):
        try:
            idx = int(s[3:])
        except ValueError:
            return None
        return _extract_channel(frames, idx)
    if s in ("target", "measure", "rate", "cmd_out"):
        out: List[Optional[float]] = []
        for f in frames:
            v = getattr(f, s, None)
            out.append(float(v) if isinstance(v, (int, float)) and math.isfinite(v) else None)
        return out
    return None


def _clamp(x: float, limit: float) -> float:
    if limit <= 0.0:
        return x
    return max(-limit, min(limit, x))


def estimate_pid_gains(
    frames: List[MandomFrame],
    sample_rate_hz: int,
    mapping: Dict[str, Any],
    mode: str = "position",
    start_index: int = 0,
    end_index: Optional[int] = None,
) -> Dict[str, Any]:
    """用最小二乘法从历史输出粗略估算初始 Kp/Ki/Kd（仅用于一键填滑块起点）。"""
    tgt = _extract_channel(frames, mapping.get("target"))
    meas = _extract_channel(frames, mapping.get("measure"))
    cmd = _extract_channel(frames, mapping.get("cmd_out"))
    rate = _extract_channel(frames, mapping.get("rate"))
    if tgt is None or meas is None or cmd is None:
        raise ValueError("估算初始增益至少需要指定目标、反馈和实际输出三个通道")

    n = len(frames)
    lo = max(0, int(start_index))
    hi = n if end_index is None else max(lo + 1, min(n, int(end_index)))
    nominal_dt = 1.0 / max(1, int(sample_rate_hz))
    dts = analyze_timestamps(frames, nominal_dt, lo, hi)["dts"]

    integ = 0.0
    prev_err = 0.0
    have_prev = False
    s_00 = s_01 = s_02 = s_11 = s_12 = s_22 = 0.0
    b_0 = b_1 = b_2 = 0.0
    used = 0

    for i in range(lo, hi):
        t_v, m_v, u_v = tgt[i], meas[i], cmd[i]
        if t_v is None or m_v is None or u_v is None:
            have_prev = False
            continue
        dt_i = dts[i] if i < len(dts) and 1e-6 < dts[i] <= 0.2 else nominal_dt
        err = t_v - m_v
        integ += err * dt_i
        if rate is not None and rate[i] is not None:
            deriv = -float(rate[i])
        elif have_prev:
            deriv = (err - prev_err) / dt_i
        else:
            deriv = 0.0
        prev_err = err
        have_prev = True

        x0 = err
        x1 = integ if mode == "position" else 0.0
        x2 = deriv
        s_00 += x0 * x0
        s_01 += x0 * x1
        s_02 += x0 * x2
        s_11 += x1 * x1
        s_12 += x1 * x2
        s_22 += x2 * x2
        b_0 += x0 * u_v
        b_1 += x1 * u_v
        b_2 += x2 * u_v
        used += 1

    if used < 10:
        raise ValueError("有效帧数不足（至少 10 帧），无法估算初始增益")

    reg = 1e-3
    sol = _solve_linear_3x3(
        [[s_00 + reg, s_01, s_02], [s_01, s_11 + reg, s_12], [s_02, s_12, s_22 + reg]],
        [b_0, b_1, b_2],
    )
    if sol is None or not all(math.isfinite(x) for x in sol):
        raise ValueError("当前片段激励不足，请手动拖动滑块")

    kp, ki, kd = sol
    max_abs = max((abs(cmd[i]) for i in range(lo, hi) if cmd[i] is not None), default=10.0)
    return {
        "kp": round(kp, 4),
        "ki": round(ki if mode == "position" else 0.0, 4),
        "kd": round(kd, 4),
        "max_out": round(max(1.0, max_abs * 1.2), 3),
        "max_i": round(max(1.0, max_abs * 0.8), 3),
        "samples": used,
        "note": "仅按当前片段线性回归粗估（忽略饱和与死区），供快速起调参考。",
    }


def run_quick_pid(
    frames: List[MandomFrame],
    sample_rate_hz: int,
    mapping: Dict[str, Any],
    params: Dict[str, Any],
    mode: str = "position",
    start_index: int = 0,
    end_index: Optional[int] = None,
) -> Dict[str, Any]:
    """执行免编译内置 PID 开环重算（固定历史输入，零物理模型误差）。"""
    tgt = _extract_channel(frames, mapping.get("target"))
    meas = _extract_channel(frames, mapping.get("measure"))
    cmd_real = _extract_channel(frames, mapping.get("cmd_out"))
    rate = _extract_channel(frames, mapping.get("rate"))

    if tgt is None or meas is None:
        raise ValueError("请选择目标通道和反馈通道")

    n = len(frames)
    if n < 2:
        raise ValueError("至少需要 2 帧数据")

    lo = max(0, min(n - 1, int(start_index)))
    hi = n if end_index is None else max(lo + 1, min(n, int(end_index)))

    kp = float(params.get("kp", 1.0))
    ki = float(params.get("ki", 0.0))
    kd = float(params.get("kd", 0.0))
    kf = float(params.get("kf", 0.0))
    max_out = float(params.get("max_out", 0.0))
    max_i = float(params.get("max_i", 0.0))
    if not all(math.isfinite(x) for x in (kp, ki, kd, kf, max_out, max_i)):
        raise ValueError("PID 参数必须为有限数值")
    if max_out < 0 or max_i < 0:
        raise ValueError("限幅不能为负数")

    nominal_dt = 1.0 / max(1, int(sample_rate_hz))
    dts = analyze_timestamps(frames, nominal_dt, lo, hi)["dts"]

    sim_cmd: List[Optional[float]] = [None] * n
    p_list: List[Optional[float]] = [None] * n
    i_list: List[Optional[float]] = [None] * n
    d_list: List[Optional[float]] = [None] * n

    integ = 0.0
    prev_err = 0.0
    prev_tgt = 0.0
    have_prev = False
    sq_err = 0.0
    cnt_cmp = 0
    max_abs_err = 0.0
    peak_sim = 0.0
    peak_real = 0.0
    sat_frames = 0

    for i in range(lo, hi):
        t_v, m_v = tgt[i], meas[i]
        if t_v is None or m_v is None:
            have_prev = False
            continue
        dt_i = dts[i] if i < len(dts) and 1e-6 < dts[i] <= 0.2 else nominal_dt
        err = t_v - m_v
        ff = kf * ((t_v - prev_tgt) / dt_i if have_prev else 0.0)
        if mode == "velocity":
            p_term = kp * err
            i_term = 0.0
            d_term = kd * (-float(rate[i]) if (rate is not None and rate[i] is not None) else ((err - prev_err) / dt_i if have_prev else 0.0))
        else:
            p_term = kp * err
            integ += err * dt_i
            if max_i > 0.0:
                integ = _clamp(integ, max_i / max(1e-9, abs(ki)) if abs(ki) > 1e-9 else max_i)
            i_term = ki * integ
            if max_i > 0.0:
                i_term = _clamp(i_term, max_i)
            if rate is not None and rate[i] is not None:
                d_term = -kd * float(rate[i])
            elif have_prev:
                d_term = kd * ((err - prev_err) / dt_i)
            else:
                d_term = 0.0

        prev_err = err
        prev_tgt = t_v
        have_prev = True

        raw_out = p_term + i_term + d_term + ff
        out = _clamp(raw_out, max_out) if max_out > 0.0 else raw_out
        if max_out > 0.0 and abs(out) >= max_out * 0.99:
            sat_frames += 1

        sim_cmd[i] = round(out, 6)
        p_list[i] = round(p_term, 6)
        i_list[i] = round(i_term, 6)
        d_list[i] = round(d_term, 6)
        peak_sim = max(peak_sim, abs(out))

        if cmd_real is not None and cmd_real[i] is not None:
            r_v = float(cmd_real[i])
            diff = abs(out - r_v)
            sq_err += diff * diff
            max_abs_err = max(max_abs_err, diff)
            peak_real = max(peak_real, abs(r_v))
            cnt_cmp += 1

    rmse = math.sqrt(sq_err / cnt_cmp) if cnt_cmp > 0 else None
    return {
        "mode": mode,
        "evidence_kind": "quick_pid_open_loop",
        "start_index": lo,
        "end_index": hi,
        "compared_frames": cnt_cmp,
        "rmse_cmd": round(rmse, 4) if rmse is not None else None,
        "max_abs_err": round(max_abs_err, 4) if cnt_cmp > 0 else None,
        "peak_real_cmd": round(peak_real, 4) if cnt_cmp > 0 else None,
        "peak_sim_cmd": round(peak_sim, 4),
        "saturation_frames": sat_frames,
        "has_real_cmd": cnt_cmp > 0,
        "note": "免编译内置 PID 开环重算（固定历史输入，零物理模型误差；不替代闭环或实车验证）。",
        "series": {
            "cmd_out": sim_cmd,
            "p_term": p_list,
            "i_term": i_list,
            "d_term": d_list,
        },
    }
