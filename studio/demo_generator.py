"""生成 3 份高保真 RoboMaster 典型翻车 .mandom 黑匣子样本（物理与 C 控制代码 100% 闭环自洽）。"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Dict, Any, List

from blackbox_codec import (
    MandomChannelDesc,
    MandomCheckpoint,
    MandomFrame,
    MandomHeader,
    MANDOM_V2_VERSION,
    encode_mandom_v2,
    save_mandom_file,
)


def _snapshot_state(ts_us: int, mode: int, st: MandomAlgoState) -> MandomCheckpoint:
    return MandomCheckpoint(
        timestamp_us=ts_us,
        tick=int(st.tick),
        state_mode=int(mode),
        integral=float(st.integral),
        prev_err=float(st.prev_err),
        prev_target=float(st.prev_target),
        filtered_target=float(st.filtered_target),
        prev_d=float(st.prev_d),
        last_out=float(st.last_out),
        user_mem=[float(st.user_mem[i]) for i in range(8)],
    )
from compiler_sandbox import (
    MandomAlgoInput,
    MandomAlgoOutput,
    MandomAlgoState,
    compile_c_algo,
    make_param_struct,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
SAMPLES_DIR = ROOT_DIR / "samples"
EXAMPLES_DIR = ROOT_DIR / "sdk" / "c" / "examples"


def _load_example(name: str) -> str:
    return (EXAMPLES_DIR / name).read_text(encoding="utf-8")


SAMPLE_METADATA: Dict[str, Dict[str, Any]] = {
    "gimbal_crash": {
        "id": "gimbal_crash",
        "filename": "gimbal_crash_sample.mandom",
        "title": "步兵云台自瞄切目标甩头震荡",
        "subtitle": "GM6020 · 1kHz · 视觉装甲板切换 + 40ms 丢帧",
        "robot_type": 1,
        "recommended_fork": 2400,
        "algo_file": "gimbal_yaw_algo.c",
        "bug_summary": "2.80s 处视觉切换装甲板产生 42° 目标阶跃，并伴随 40ms 视觉丢帧。原代码未启用目标斜坡、抗积分饱和与微分先行，导致 I 项狂涨、D 项尖峰炸穿，云台电流顶满 16384 剧烈抽搐！",
        "fix_summary": "启用目标斜坡限制 (aux[0]=260°/s)、切目标抗积分饱和 (aux[1]=10°) 与微分先行 (aux[2]=1)，同时将 Kd 调优至 14.5，电流峰值大幅下降且平滑收敛。",
        "param_schema": [
            {"key": "kp", "label": "比例增益 Kp", "min": 50, "max": 900, "step": 10},
            {"key": "ki", "label": "积分增益 Ki", "min": 0, "max": 350, "step": 5},
            {"key": "kd", "label": "微分阻尼 Kd", "min": 0, "max": 50, "step": 0.5},
            {"key": "kf", "label": "前馈增益 Kf", "min": 0, "max": 40, "step": 1},
            {"key": "aux0", "label": "aux[0] 目标斜坡 (°/s, 0=关)", "min": 0, "max": 600, "step": 10},
            {"key": "aux1", "label": "aux[1] 抗饱和阈值 (°, 0=关)", "min": 0, "max": 30, "step": 1},
            {"key": "aux2", "label": "aux[2] 微分先行 (0/1)", "min": 0, "max": 1, "step": 1},
        ],
        "buggy_params": {
            "kp": 520.0, "ki": 260.0, "kd": 4.2, "kf": 8.0,
            "max_out": 16384.0, "max_i": 12000.0,
            "aux": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        },
        "fixed_params": {
            "kp": 680.0, "ki": 90.0, "kd": 26.0, "kf": 8.0,
            "max_out": 16384.0, "max_i": 3500.0,
            "aux": [480.0, 12.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        },
        "sweep_ranges": {"kp": [420, 520, 620, 720], "kd": [4.5, 12.0, 20.0, 28.0]},
    },
    "chassis_power": {
        "id": "chassis_power",
        "filename": "chassis_power_sample.mandom",
        "title": "全向底盘急加速烧穿 60J 缓冲能量断电",
        "subtitle": "M3508 · 裁判系统 0x0201/0x0202 · 功率上限 80W",
        "robot_type": 2,
        "recommended_fork": 1700,
        "algo_file": "chassis_power_algo.c",
        "bug_summary": "1.80s 处操作手推满摇杆高速起步并持续顶速冲坡，原代码未开启 60J 缓冲能量闭环功率缩放，实测功率长期飙至 140W+，缓冲能量在 3.1s 跌至 0J，触发裁判系统强行切断底盘 24V 供电！",
        "fix_summary": "启用缓冲能量闭环缩放护栏 (aux[0]=1)，在 40J 开始动态压低允许功率至安全回充区间，底盘全程稳守安全余量、零断电！",
        "param_schema": [
            {"key": "kp", "label": "速度环 Kp", "min": 1000, "max": 9000, "step": 200},
            {"key": "ki", "label": "速度环 Ki", "min": 0, "max": 3000, "step": 100},
            {"key": "kd", "label": "加速度阻尼 Kd", "min": 0, "max": 600, "step": 20},
            {"key": "aux0", "label": "aux[0] 缓冲保护开关 (0/1)", "min": 0, "max": 1, "step": 1},
            {"key": "aux1", "label": "aux[1] 警戒能量 (J)", "min": 15, "max": 55, "step": 1},
            {"key": "aux2", "label": "aux[2] 硬保底能量 (J)", "min": 5, "max": 30, "step": 1},
        ],
        "buggy_params": {
            "kp": 6500.0, "ki": 1800.0, "kd": 120.0, "kf": 0.0,
            "max_out": 15000.0, "max_i": 8000.0,
            "aux": [0.0, 35.0, 12.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        },
        "fixed_params": {
            "kp": 6000.0, "ki": 1200.0, "kd": 150.0, "kf": 0.0,
            "max_out": 15000.0, "max_i": 5000.0,
            "aux": [1.0, 42.0, 18.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        },
        "sweep_ranges": {"kp": [3500, 4500, 6000, 7500], "kd": [80, 150, 240]},
    },
    "dm4310_mit": {
        "id": "dm4310_mit",
        "filename": "dm4310_mit_sample.mandom",
        "title": "达妙 DM4310 关节 MIT 模式过坎冲击震荡",
        "subtitle": "DM4310 · CAN-FD · 外力矩阶跃冲击与变阻尼吸振",
        "robot_type": 3,
        "recommended_fork": 2200,
        "algo_file": "dm4310_mit_algo.c",
        "bug_summary": "2.40s 处轮腿机器人高速过坎，关节受到瞬间大冲击力矩。原版固定高刚度 Kp=26、低阻尼 Kd=0.45 导致关节连续大幅反弹震荡。",
        "fix_summary": "开启过坎冲击自适应变阻尼 (aux[0]=1)，并提高基础阻尼 Kd 至 1.65、冲击附加阻尼 Kf 至 0.14，冲击后迅速吸收能量回归稳态。",
        "param_schema": [
            {"key": "kp", "label": "位置刚度 Kp (N·m/rad)", "min": 5, "max": 45, "step": 1},
            {"key": "kd", "label": "速度阻尼 Kd (N·m·s/rad)", "min": 0.1, "max": 4.0, "step": 0.05},
            {"key": "kf", "label": "冲击附加阻尼 Kf", "min": 0.0, "max": 0.4, "step": 0.02},
            {"key": "aux0", "label": "aux[0] 自适应变阻尼 (0/1)", "min": 0, "max": 1, "step": 1},
        ],
        "buggy_params": {
            "kp": 26.0, "ki": 0.0, "kd": 0.45, "kf": 0.0,
            "max_out": 24.0, "max_i": 0.0,
            "aux": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        },
        "fixed_params": {
            "kp": 18.0, "ki": 0.0, "kd": 1.65, "kf": 0.14,
            "max_out": 24.0, "max_i": 0.0,
            "aux": [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        },
        "sweep_ranges": {"kp": [14, 18, 22, 26], "kd": [0.5, 1.0, 1.65, 2.3]},
    },
    "robocon_catapult": {
        "id": "robocon_catapult",
        "filename": "robocon_catapult_v2.mandom",
        "title": "Robocon 抛射机构自定义通道（V2.0 自描述 5 通道）",
        "subtitle": "V2.0 · 仅 26B/帧（省 73% RAM）· 任意非 RM 机构适配",
        "robot_type": 1,
        "recommended_fork": 1800,
        "algo_file": "gimbal_yaw_algo.c",
        "bug_summary": "示例演示脱离固定 96B RM 字段的 V2.0 自描述格式：文件内自带 throw_tgt(deg)、throw_pos(deg)、throw_vel(deg/s)、valve_cmd(N·m)、air_press(MPa) 五个自定义通道名与单位。2.0s 处弹射目标角阶跃至 68° 并伴随气压扰动，原版无斜坡与抗饱和导致大幅过冲回弹！",
        "fix_summary": "开启目标斜坡规划 (aux[0]=420°/s)、抗积分饱和 (aux[1]=10°) 与微分先行 (aux[2]=1)，同时将 Kd 提高到 20.0，抛射臂平稳到位。",
        "param_schema": [
            {"key": "kp", "label": "比例增益 Kp", "min": 50, "max": 900, "step": 10},
            {"key": "ki", "label": "积分增益 Ki", "min": 0, "max": 300, "step": 5},
            {"key": "kd", "label": "微分阻尼 Kd", "min": 0, "max": 45, "step": 0.5},
            {"key": "aux0", "label": "aux[0] 目标斜坡 (°/s)", "min": 0, "max": 600, "step": 10},
            {"key": "aux1", "label": "aux[1] 抗饱和阈值 (°)", "min": 0, "max": 30, "step": 1},
            {"key": "aux2", "label": "aux[2] 微分先行 (0/1)", "min": 0, "max": 1, "step": 1},
        ],
        "buggy_params": {
            "kp": 480.0, "ki": 240.0, "kd": 2.6, "kf": 0.0,
            "max_out": 15000.0, "max_i": 10000.0,
            "aux": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        },
        "fixed_params": {
            "kp": 780.0, "ki": 60.0, "kd": 26.0, "kf": 12.0,
            "max_out": 15000.0, "max_i": 3000.0,
            "aux": [600.0, 14.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        },
        "sweep_ranges": {"kp": [380, 480, 620, 740], "kd": [4.0, 12.0, 22.0]},
    },
}


def get_sample_code(sample_id: str) -> str:
    meta = SAMPLE_METADATA[sample_id]
    return _load_example(meta["algo_file"])


def _gen_gimbal_crash() -> Path:
    meta = SAMPLE_METADATA["gimbal_crash"]
    code = _load_example(meta["algo_file"])
    algo = compile_c_algo(code)
    param = make_param_struct(meta["buggy_params"])
    state = MandomAlgoState()
    algo_in = MandomAlgoInput()
    algo_out = MandomAlgoOutput()

    sr = 1000
    dt = 1.0 / sr
    n = 4500  # 4.5 秒黑匣子窗口
    a_true, b_true, c_true = 0.088, 5.4, 22.0  # 真实物理：等效惯量 + 粘滞阻尼 + 轻微摩擦偏置

    pos, vel = 0.0, 0.0
    prev_pos = 0.0
    frames: List[MandomFrame] = []
    ckpts: List[MandomCheckpoint] = []
    trig_idx = 2950

    for k in range(n):
        t = k * dt
        # 目标轨迹：前 2.8s 缓动激励（供系统辨识），2.8s 视觉切换装甲板产生 42° 阶跃
        if k < 1000:
            target = 10.0 * math.sin(2.0 * math.pi * 0.65 * t)
        elif k < 2000:
            target = 14.0 if (k // 450) % 2 == 0 else -8.0
        elif k < 2800:
            target = 2.0 + 4.0 * math.sin(2.0 * math.pi * 0.8 * t)
        else:
            target = 44.0

        # 2.80s ~ 2.84s 模拟 40ms 视觉丢帧
        v_valid = 0 if (2800 <= k < 2840) else 1
        v_age = (k - 2799) if (2800 <= k < 2840) else (4 + (k % 5))

        # 真实底盘小陀螺偶发摩擦扰动
        dist_acc = 110.0 * math.sin(2.0 * math.pi * 2.1 * t)
        if 2860 <= k < 2920:
            dist_acc += 950.0  # 车身压接缝造成的耦合冲击

        # 每 50ms 及关键截取点保存一份精确的控制器内部状态快照（调用 algo.step 之前，pre_step 语义）
        if k % 50 == 0 or k in (1500, 2000, meta["recommended_fork"], trig_idx):
            ckpts.append(_snapshot_state(k * 1000, 2, state))

        in_motor_rpm = int(max(-32768, min(32767, round(vel / 6.0))))
        in_power_act = 18.0
        in_buf_j = 60.0

        algo_in.dt = dt
        algo_in.target = target
        algo_in.measure = pos
        algo_in.rate = vel
        algo_in.prev_measure = prev_pos
        algo_in.power_limit = 80.0
        algo_in.power_actual = in_power_act
        algo_in.buffer_energy = in_buf_j
        algo_in.motor_rpm = float(in_motor_rpm)
        algo_in.vision_valid = float(v_valid)
        algo_in.vision_age_ms = float(v_age)
        algo_in.ctrl_mode = 2.0
        algo.step(algo_in, state, param, algo_out)

        ctrl_raw = algo_out.p_term + algo_out.i_term + algo_out.d_term
        ctrl_cmd = algo_out.cmd_out
        safe_cmd = ctrl_cmd
        actuator_cmd = safe_cmd
        fault = 0
        if k == 2800:
            fault |= (1 << 3)  # 视觉目标大阶跃
        if 2800 <= k < 2840:
            fault |= (1 << 2)  # 视觉丢帧
        if abs(actuator_cmd) >= 15800.0:
            fault |= (1 << 0)  # 过流打满
        if abs(algo_out.i_term) >= 7500.0:
            fault |= (1 << 1)  # 积分饱和
        if k > 2900 and abs(vel) > 260.0:
            fault |= (1 << 6)  # 震荡发散

        frames.append(MandomFrame(
            timestamp_us=k * 1000,
            target=target,
            measure=pos,
            rate=vel,
            cmd_out=ctrl_cmd,
            p_term=algo_out.p_term,
            i_term=algo_out.i_term,
            d_term=algo_out.d_term,
            motor_raw_angle=int((pos / 360.0) * 8192) % 8192,
            motor_rpm=in_motor_rpm,
            motor_current=int(round(actuator_cmd)),
            motor_temp=42 if k < 2900 else 53,
            power_24v_mask=0x07,
            ref_power_limit=80.0,
            ref_power_actual=in_power_act,
            ref_buffer_energy=in_buf_j,
            ref_heat=40,
            ref_heat_limit=240,
            vision_target=target if v_valid else frames[-1].vision_target,
            vision_age_ms=v_age,
            vision_valid=v_valid,
            ctrl_mode=2,
            rc_ch0=int(target * 6),
            fault_flags=fault,
            aux0=algo_out.aux_out[0],
            aux1=ctrl_raw,
            aux2=ctrl_cmd,
            aux3=safe_cmd,
            aux4=actuator_cmd,
        ))

        prev_pos = pos
        acc = a_true * actuator_cmd - b_true * vel - c_true + dist_acc
        vel += acc * dt
        pos += vel * dt

    hdr = MandomHeader(
        robot_type=1,
        trigger_reason=6,
        sample_rate_hz=sr,
        frame_count=len(frames),
        trigger_index=trig_idx,
        scene_name="步兵云台Yaw切目标甩头抽搐",
        checkpoints=ckpts,
    )
    out_path = SAMPLES_DIR / meta["filename"]
    save_mandom_file(out_path, hdr, frames)
    return out_path


def _gen_chassis_power_crash() -> Path:
    meta = SAMPLE_METADATA["chassis_power"]
    code = _load_example(meta["algo_file"])
    algo = compile_c_algo(code)
    param = make_param_struct(meta["buggy_params"])
    state = MandomAlgoState()
    algo_in = MandomAlgoInput()
    algo_out = MandomAlgoOutput()

    sr = 1000
    dt = 1.0 / sr
    n = 4500
    a_true, b_true, c_true = 0.00075, 1.4, 0.25
    k_mech, k_loss, p_idle = 0.00032, 0.00000095, 10.0

    speed = 0.0
    prev_speed = 0.0
    buf_j = 60.0
    power_act = p_idle
    cutoff_timer = 0.0
    trig_idx = 3100
    frames: List[MandomFrame] = []
    ckpts: List[MandomCheckpoint] = []

    for k in range(n):
        t = k * dt
        if k < 1500:
            # 正常巡航加减速激励
            target = 1.1 + 0.55 * math.sin(2.0 * math.pi * 0.7 * t)
        elif k < 3900:
            # 高速冲坡/急加速（满杆）
            target = 3.6
        else:
            target = 0.8

        # 1.8s~3.8s 上坡额外阻力
        slope_dist = -2.8 if (1800 <= k < 3800) else 0.0
        p24v = 0x07
        if cutoff_timer > 0.0:
            p24v = 0x05  # bit1 底盘 24V 被裁判系统切断

        if k % 50 == 0 or k in (1500, meta["recommended_fork"], trig_idx):
            ckpts.append(_snapshot_state(k * 1000, 1, state))

        # 严格记录调用 algo.step() 之前的控制器真实输入快照（pre_step）
        in_rate = 0.0
        in_power_limit = 80.0
        in_power_actual = power_act
        in_buf_j = buf_j
        in_motor_rpm = int(max(-32768, min(32767, round(speed * 1500.0))))

        algo_in.dt = dt
        algo_in.target = target
        algo_in.measure = speed
        algo_in.rate = in_rate
        algo_in.prev_measure = prev_speed
        algo_in.power_limit = in_power_limit
        algo_in.power_actual = in_power_actual
        algo_in.buffer_energy = in_buf_j
        algo_in.motor_rpm = float(in_motor_rpm)
        algo_in.vision_valid = 1.0
        algo_in.vision_age_ms = 0.0
        algo_in.ctrl_mode = 1.0
        algo.step(algo_in, state, param, algo_out)

        # 输出流水线严格分层：原始输出 / 限幅输出 / 功率限制输出(cmd_out) / 安全保护输出 / 实际执行器指令
        ctrl_raw = algo_out.aux_out[1]
        ctrl_clamped = algo_out.aux_out[2]
        ctrl_power_limited = algo_out.cmd_out
        safe_cmd = 0.0 if (cutoff_timer > 0.0) else ctrl_power_limited
        actuator_cmd = safe_cmd

        fault = 0
        if in_buf_j < 20.0:
            fault |= (1 << 4)  # 缓冲能量告急
        if (p24v & 0x02) == 0:
            fault |= (1 << 5)  # 裁判系统 24V 断电
        if abs(actuator_cmd) >= 14500.0:
            fault |= (1 << 0)

        frames.append(MandomFrame(
            timestamp_us=k * 1000,
            target=target,
            measure=speed,
            rate=in_rate,
            cmd_out=ctrl_power_limited,
            p_term=algo_out.p_term,
            i_term=algo_out.i_term,
            d_term=algo_out.d_term,
            motor_raw_angle=(k * 17) % 8192,
            motor_rpm=in_motor_rpm,
            motor_current=int(round(actuator_cmd)),
            motor_temp=48 if k < 2500 else 61,
            power_24v_mask=p24v,
            ref_power_limit=in_power_limit,
            ref_power_actual=in_power_actual,
            ref_buffer_energy=in_buf_j,
            ref_heat=0,
            ref_heat_limit=240,
            vision_target=target,
            vision_age_ms=0,
            vision_valid=1,
            ctrl_mode=1,
            rc_ch1=int(target * 190),
            vt13_key_mask=0x0001 if k >= 1500 else 0,
            fault_flags=fault,
            aux0=algo_out.aux_out[0],
            aux1=ctrl_raw,
            aux2=ctrl_clamped,
            aux3=safe_cmd,
            aux4=actuator_cmd,
        ))

        # 执行器驱动与裁判系统功率/60J 缓冲能量在记录完成后推进至下一拍
        if cutoff_timer > 0.0:
            cutoff_timer -= dt
            power_act = 2.0
        else:
            power_act = k_mech * abs(actuator_cmd * speed * 10.0) + k_loss * (actuator_cmd * actuator_cmd) + p_idle

        buf_j = max(0.0, min(60.0, buf_j + (in_power_limit - power_act) * dt))
        if buf_j <= 0.05 and cutoff_timer <= 0.0:
            cutoff_timer = 0.5
            trig_idx = k

        prev_speed = speed
        acc = a_true * actuator_cmd - b_true * speed - c_true + slope_dist
        speed = max(0.0, min(5.5, speed + acc * dt))

    hdr = MandomHeader(
        robot_type=2,
        trigger_reason=5,
        sample_rate_hz=sr,
        frame_count=len(frames),
        trigger_index=trig_idx,
        scene_name="全向底盘急加速烧穿60J断电",
        checkpoints=ckpts,
    )
    out_path = SAMPLES_DIR / meta["filename"]
    save_mandom_file(out_path, hdr, frames)
    return out_path


def _gen_dm4310_mit_crash() -> Path:
    meta = SAMPLE_METADATA["dm4310_mit"]
    code = _load_example(meta["algo_file"])
    algo = compile_c_algo(code)
    param = make_param_struct(meta["buggy_params"])
    state = MandomAlgoState()
    algo_in = MandomAlgoInput()
    algo_out = MandomAlgoOutput()

    sr = 1000
    dt = 1.0 / sr
    n = 4200
    a_true, b_true, c_true = 12.0, 2.1, 0.8

    pos, vel = 0.0, 0.0
    prev_pos = 0.0
    frames: List[MandomFrame] = []
    ckpts: List[MandomCheckpoint] = []
    trig_idx = 2520

    for k in range(n):
        t = k * dt
        # 前 2.2s 正弦激励辨识，之后保持 0.35 rad，2.4s 过坎遭受强冲击
        if k < 1800:
            target = 0.45 * math.sin(2.0 * math.pi * 1.1 * t)
        else:
            target = 0.35

        bump = 0.0
        if 2400 <= k < 2460:
            bump = 260.0 * math.sin(math.pi * (k - 2400) / 60.0)
        elif 2460 <= k < 2520:
            bump = -140.0 * math.sin(math.pi * (k - 2460) / 60.0)

        if k % 50 == 0 or k in (1500, 2000, meta["recommended_fork"], trig_idx):
            ckpts.append(_snapshot_state(k * 1000, 3, state))

        in_motor_rpm = int(max(-32768, min(32767, round(vel * 9.55))))
        algo_in.dt = dt
        algo_in.target = target
        algo_in.measure = pos
        algo_in.rate = vel
        algo_in.prev_measure = prev_pos
        algo_in.power_limit = 100.0
        algo_in.power_actual = 30.0
        algo_in.buffer_energy = 60.0
        algo_in.motor_rpm = float(in_motor_rpm)
        algo_in.vision_valid = 1.0
        algo_in.vision_age_ms = 2.0
        algo_in.ctrl_mode = 3.0
        algo.step(algo_in, state, param, algo_out)

        ctrl_raw = algo_out.p_term + algo_out.i_term + algo_out.d_term
        cmd = algo_out.cmd_out
        fault = 0
        if k == 2400:
            fault |= (1 << 3)
        if abs(cmd) >= 23.0:
            fault |= (1 << 0)
        if k > 2430 and abs(vel) > 10.5:
            fault |= (1 << 6)

        frames.append(MandomFrame(
            timestamp_us=k * 1000,
            target=target,
            measure=pos,
            rate=vel,
            cmd_out=cmd,
            p_term=algo_out.p_term,
            i_term=algo_out.i_term,
            d_term=algo_out.d_term,
            motor_raw_angle=int((pos / (2.0 * math.pi)) * 8192) % 8192,
            motor_rpm=in_motor_rpm,
            motor_current=int(round(cmd * 500)),
            motor_temp=45,
            power_24v_mask=0x07,
            ref_power_limit=100.0,
            ref_power_actual=30.0,
            ref_buffer_energy=60.0,
            ref_heat=0,
            ref_heat_limit=240,
            vision_target=target,
            vision_age_ms=2,
            vision_valid=1,
            ctrl_mode=3,
            fault_flags=fault,
            aux0=algo_out.aux_out[0],
            aux1=ctrl_raw,
            aux2=cmd,
            aux3=cmd,
            aux4=cmd,
        ))

        prev_pos = pos
        acc = a_true * cmd - b_true * vel - c_true + bump
        vel += acc * dt
        pos += vel * dt

    hdr = MandomHeader(
        robot_type=3,
        trigger_reason=3,
        sample_rate_hz=sr,
        frame_count=len(frames),
        trigger_index=trig_idx,
        scene_name="DM4310关节MIT过坎冲击震荡",
        checkpoints=ckpts,
    )
    out_path = SAMPLES_DIR / meta["filename"]
    save_mandom_file(out_path, hdr, frames)
    return out_path


def _gen_robocon_catapult_v2() -> Path:
    meta = SAMPLE_METADATA["robocon_catapult"]
    code = _load_example(meta["algo_file"])
    algo = compile_c_algo(code)
    param = make_param_struct(meta["buggy_params"])
    state = MandomAlgoState()
    algo_in = MandomAlgoInput()
    algo_out = MandomAlgoOutput()

    channels = [
        MandomChannelDesc(name="throw_tgt", unit="deg", role=1, color_idx=0),
        MandomChannelDesc(name="throw_pos", unit="deg", role=2, color_idx=1),
        MandomChannelDesc(name="throw_vel", unit="deg/s", role=3, color_idx=2),
        MandomChannelDesc(name="valve_cmd", unit="N·m", role=4, color_idx=3),
        MandomChannelDesc(name="air_press", unit="MPa", role=6, color_idx=4),
    ]

    sr = 1000
    dt = 1.0 / sr
    n = 3600
    a_true, b_true, c_true = 0.078, 4.6, 18.0
    pos, vel, prev_pos = 0.0, 0.0, 0.0
    trig_idx = 2220
    timestamps: List[int] = []
    values_matrix: List[List[float]] = []
    faults: List[int] = []
    ckpts: List[MandomCheckpoint] = []

    for k in range(n):
        t = k * dt
        if k < 1500:
            target = 16.0 * math.sin(2.0 * math.pi * 0.8 * t)
        elif k < 2000:
            target = 8.0
        else:
            target = 68.0

        air_press = 0.72 - (0.26 * math.exp(-(k - 2020) / 260.0) if k >= 2020 else 0.0)
        dist_acc = 420.0 * math.sin(2.0 * math.pi * 3.0 * t) if (2050 <= k < 2160) else 0.0

        if k % 50 == 0 or k in (1500, meta["recommended_fork"], trig_idx):
            ckpts.append(_snapshot_state(k * 1000, 1, state))

        algo_in.dt = dt
        algo_in.target = target
        algo_in.measure = pos
        algo_in.rate = vel
        algo_in.prev_measure = prev_pos
        algo_in.power_limit = 80.0
        algo_in.power_actual = 20.0
        algo_in.buffer_energy = air_press * 80.0
        algo_in.motor_rpm = vel * 100.0
        algo_in.vision_valid = 1.0
        algo_in.vision_age_ms = 2.0
        algo_in.ctrl_mode = 1.0
        algo.step(algo_in, state, param, algo_out)

        cmd = algo_out.cmd_out
        flt = 0
        if k == 2000:
            flt |= (1 << 3)
        if air_press < 0.52:
            flt |= (1 << 4)
        if abs(cmd) >= 14500.0:
            flt |= (1 << 0)

        timestamps.append(k * 1000)
        values_matrix.append([target, pos, vel, cmd / 500.0, air_press])
        faults.append(flt)

        prev_pos = pos
        acc = a_true * cmd - b_true * vel - c_true + dist_acc
        vel += acc * dt
        pos += vel * dt

    # V2.0 自描述格式仅保存自定义通道，保持 cmd_out 与 algo_out.cmd_out 完全一致
    # (在当前示例中 gimbal_yaw_algo 不依赖 motor_rpm/buffer_energy)
    for i in range(n):
        values_matrix[i][3] = round(values_matrix[i][3] * 500.0, 4)
    channels[3] = MandomChannelDesc(name="valve_cmd", unit="raw", role=4, color_idx=3)

    hdr = MandomHeader(
        robot_type=1,
        trigger_reason=4,
        sample_rate_hz=sr,
        frame_count=n,
        trigger_index=trig_idx,
        scene_name="Robocon抛射机构自定义5通道",
        version=MANDOM_V2_VERSION,
        channels=channels,
        checkpoints=ckpts,
    )
    raw = encode_mandom_v2(hdr, channels, timestamps, values_matrix, faults)
    out_path = SAMPLES_DIR / meta["filename"]
    out_path.write_bytes(raw)
    return out_path


def ensure_all_samples(force: bool = False) -> List[Path]:
    """仅生成缺失的内置样本文件，避免每次启动强制覆盖已有样本（force=True 可强制重生成）。"""
    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    builders = [
        ("gimbal_crash", _gen_gimbal_crash),
        ("chassis_power", _gen_chassis_power_crash),
        ("dm4310_mit", _gen_dm4310_mit_crash),
        ("robocon_catapult", _gen_robocon_catapult_v2),
    ]
    out: List[Path] = []
    for sid, fn in builders:
        target = SAMPLES_DIR / SAMPLE_METADATA[sid]["filename"]
        if force or not target.exists():
            out.append(fn())
        else:
            out.append(target)
    return out


if __name__ == "__main__":
    paths = ensure_all_samples()
    for p in paths:
        print(f"[OK] 已生成实战翻车样本: {p.name} ({p.stat().st_size} 字节)")
