"""自有工程的显式映射与参数基线。只处理数据，不执行工程内的 C 代码。"""
import hashlib
import json
import math
from dataclasses import replace

FIELDS = ("target", "measure", "rate", "cmd_out")
PARAMS = ("kp", "ki", "kd", "kf", "max_out", "max_i")


def signature(obj):
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def configure(header, frames, config, meta):
    name = str(config.get("name", "")).strip()
    code = config.get("code")
    model = config.get("model")
    params = config.get("params")
    if not name or model not in (1, 2, 3) or not isinstance(code, str) or "Mandom_AlgoStep" not in code:
        raise ValueError("请填写工程名、控制对象和包含 Mandom_AlgoStep 的 C 源码")
    if not isinstance(params, dict) or set(params) - set(PARAMS) - {"aux"}:
        raise ValueError("参数只支持 kp、ki、kd、kf、max_out、max_i 和 aux")
    aux = params.get("aux", [])
    if not isinstance(aux, list) or len(aux) > 8:
        raise ValueError("aux 最多包含 8 个数值")
    for x in [params.get(key) for key in PARAMS] + aux:
        if type(x) not in (int, float) or not math.isfinite(x):
            raise ValueError("请完整填写六项有限数值参数，aux 也必须为有限数值")
    if params["max_out"] <= 0 or params["max_i"] < 0:
        raise ValueError("输出限幅须大于零，积分限幅不能为负数")
    if len(frames) < 2 or not header.sample_rate_hz:
        raise ValueError("绑定至少需要两帧且记录频率有效")
    if header.channels:
        mapping = config.get("mapping", {})
        keys = list(FIELDS)
        if model == 2:
            keys += ["ref_power_actual", "ref_buffer_energy", "ref_power_limit", "power_24v_mask"]
        indexes = [mapping.get(k) for k in keys]
        if (any(type(i) is not int or not 0 <= i < len(header.channels) for i in indexes)
                or len(set(indexes)) != len(keys)):
            raise ValueError("每个必需字段都应选择不同的原始通道")
        for key, unit in (("ref_power_actual", "W"), ("ref_power_limit", "W"), ("ref_buffer_energy", "J")):
            if key in keys and header.channels[mapping[key]].unit.strip().upper() != unit:
                raise ValueError(f"{key} 需要 {unit} 单位，不能使用其他物理量")
        roles = {idx: i+1 for i, idx in enumerate(indexes[:6])}
        header.channels = [replace(ch, role=roles.get(i, 0)) for i, ch in enumerate(header.channels)]
        for n, frame in enumerate(frames):
            frame.valid_roles = frozenset(roles.values())
            frame.has_chassis_mapping = model == 2
            for key, i in zip(keys, indexes):
                value = frame.custom_values[i]
                if not math.isfinite(value):
                    raise ValueError(f"第 {n} 帧 {key} 不是有限值")
                if key == "power_24v_mask":
                    if not 0 <= value <= 255 or int(value) != value:
                        raise ValueError(f"第 {n} 帧供电掩码应为 0 到 255 的整数")
                    value = int(value)
                setattr(frame, key, value)
    header.robot_type = model
    schema = []
    for key in list(PARAMS) + [f"aux{i}" for i in range(len(aux))]:
        val = aux[int(key[3:])] if key.startswith("aux") else params[key]
        span = max(abs(val), 1)
        schema.append(dict(key=key, label=key, min=0 if key.startswith("max") else val-span,
                           max=val+span, step=span/100))
    ranges = {k: [params[k] + sign * max(abs(params[k]) * .1, .01) for sign in (-1, 0, 1)]
              for k in ("kp", "kd")}
    meta.update(title=name, robot_type=model, binding_mode="user_project", binding_verified=False,
                numeric_comparison_available=False, binding_warning="请用基线代码和参数完成自检",
                bug_summary="用户工程 · 请先自检。数值一致仅对该日志有效，不能证明固件版本。",
                fix_summary="扫描以工程基线 Kp、Kd 为中心，各取三个候选。", algo_file="project.c",
                buggy_params=params, fixed_params=None, param_schema=schema, sweep_ranges=ranges,
                project=config, matched_sample_id=None)
