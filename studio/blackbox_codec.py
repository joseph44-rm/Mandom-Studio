"""Mandom .mandom 二进制黑匣子编解码器（与 sdk/c/mandom_blackbox.h 字节级完全一致）。"""

from __future__ import annotations

import struct
import math
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import List, Dict, Any

MANDOM_MAGIC = b"MNDM"
MANDOM_CKPT_MAGIC = b"MCKP"
MANDOM_VERSION = 0x0100
MANDOM_V2_VERSION = 0x0200
MANDOM_HEADER_SIZE = 64
MANDOM_FRAME_SIZE = 96
MANDOM_V2_DESC_SIZE = 32
MANDOM_CHECKPOINT_SIZE = 128
MANDOM_FOOTER_SIZE = 4

# 严格对齐 C 结构体 #pragma pack(push, 1)
HEADER_STRUCT = struct.Struct("<4sHHBBHIII40s")
V2_HEADER_STRUCT = struct.Struct("<4sHHBBHIIBBH40s")
V2_DESC_STRUCT = struct.Struct("<16s8sBB6s")
FRAME_STRUCT = struct.Struct("<IfffffffhhhBBfffHHfHBBhhhhHH5f")
CKPT_BLK_HDR_STRUCT = struct.Struct("<4sI")
CKPT_STRUCT = struct.Struct("<4sIII6d8d")

assert HEADER_STRUCT.size == MANDOM_HEADER_SIZE, f"Header size mismatch: {HEADER_STRUCT.size}"
assert V2_HEADER_STRUCT.size == MANDOM_HEADER_SIZE, f"V2 Header size mismatch: {V2_HEADER_STRUCT.size}"
assert V2_DESC_STRUCT.size == MANDOM_V2_DESC_SIZE, f"V2 Desc size mismatch: {V2_DESC_STRUCT.size}"
assert FRAME_STRUCT.size == MANDOM_FRAME_SIZE, f"Frame size mismatch: {FRAME_STRUCT.size}"
assert CKPT_STRUCT.size == MANDOM_CHECKPOINT_SIZE, f"Checkpoint size mismatch: {CKPT_STRUCT.size}"

CHANNEL_ROLE_NAMES = {
    0: "普通观测",
    1: "控制目标",
    2: "主反馈",
    3: "速率/角速度",
    4: "输出指令",
    5: "功率",
    6: "缓冲/气压",
}

CHANNEL_PALETTE = [
    "#629ed4", "#d46a6a", "#52b086", "#c9a24b",
    "#9b8bc9", "#d48d59", "#c77ea4", "#8e96a0",
]

ROBOT_TYPE_NAMES = {
    0: "通用自定义系统",
    1: "云台单轴旋转系统（Yaw/Pitch）",
    2: "全向/麦轮底盘功率与 60J 缓冲能量系统",
    3: "达妙 DM4310 关节 MIT 力位混合系统",
}

TRIGGER_REASON_NAMES = {
    0: "无触发（常规记录）",
    1: "操作手拨杆手动抓拍",
    2: "电机堵转/过流异常",
    3: "陀螺仪角速度异常阶跃/撞击",
    4: "裁判系统 60J 缓冲能量跌破危险阈值",
    5: "裁判系统 24V 供电被强行切断",
    6: "视觉目标异常跳变或长时丢帧",
}

FAULT_BITS = [
    (1 << 0, "电机过流/限幅打满", "overcurrent"),
    (1 << 1, "PID 积分饱和", "i_saturated"),
    (1 << 2, "视觉丢帧超时", "vision_drop"),
    (1 << 3, "视觉目标大阶跃", "vision_jump"),
    (1 << 4, "缓冲能量告急", "buffer_low"),
    (1 << 5, "裁判系统24V断电", "power_24v_off"),
    (1 << 6, "检测到震荡发散", "osc_detected"),
    (1 << 7, "手动标记点", "user_mark"),
]


def crc16_ccitt(data: bytes, init: int = 0xFFFF) -> int:
    """标准 CRC16-CCITT（多项式 0x1021，初值 0xFFFF），与 C SDK 保持一致。"""
    crc = init
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


@dataclass
class MandomChannelDesc:
    name: str
    unit: str = ""
    role: int = 0
    color_idx: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "unit": self.unit,
            "role": self.role,
            "role_name": CHANNEL_ROLE_NAMES.get(self.role, "普通观测"),
            "color_idx": self.color_idx,
            "color": CHANNEL_PALETTE[self.color_idx % len(CHANNEL_PALETTE)],
        }


@dataclass
class MandomCheckpoint:
    """控制器内部持久化状态快照（与 sdk/c/mandom_blackbox.h 的 MandomCheckpoint_t 1:1 对齐）。"""
    timestamp_us: int
    tick: int = 0
    state_mode: int = 0
    integral: float = 0.0
    prev_err: float = 0.0
    prev_target: float = 0.0
    filtered_target: float = 0.0
    prev_d: float = 0.0
    last_out: float = 0.0
    user_mem: List[float] | None = None

    def to_dict(self) -> Dict[str, Any]:
        um = list(self.user_mem or [])
        while len(um) < 8:
            um.append(0.0)
        return {
            "timestamp_us": int(self.timestamp_us),
            "t_ms": round(self.timestamp_us / 1000.0, 2),
            "tick": int(self.tick),
            "state_mode": int(self.state_mode),
            "integral": self.integral,
            "prev_err": self.prev_err,
            "prev_target": self.prev_target,
            "filtered_target": self.filtered_target,
            "prev_d": self.prev_d,
            "last_out": self.last_out,
            "user_mem": um[:8],
        }


@dataclass
class MandomHeader:
    robot_type: int
    trigger_reason: int
    sample_rate_hz: int
    frame_count: int
    trigger_index: int
    scene_name: str
    version: int = MANDOM_VERSION
    reserved_crc: int = 0
    frame_size: int = MANDOM_FRAME_SIZE
    channels: List[MandomChannelDesc] | None = None
    checkpoints: List[MandomCheckpoint] | None = None

    def to_dict(self) -> Dict[str, Any]:
        ch_list = [c.to_dict() for c in (self.channels or [])]
        ck_list = self.checkpoints or []
        return {
            "version": f"0x{self.version:04X}",
            "is_v2": self.version == MANDOM_V2_VERSION,
            "frame_size": self.frame_size,
            "robot_type": self.robot_type,
            "robot_type_name": ROBOT_TYPE_NAMES.get(self.robot_type, "未知"),
            "trigger_reason": self.trigger_reason,
            "trigger_reason_name": TRIGGER_REASON_NAMES.get(self.trigger_reason, "未知"),
            "sample_rate_hz": self.sample_rate_hz,
            "frame_count": self.frame_count,
            "trigger_index": self.trigger_index,
            "scene_name": self.scene_name,
            "channels": ch_list,
            "checkpoint_count": len(ck_list),
            "checkpoint_times_us": [c.timestamp_us for c in ck_list],
            "checkpoint_times_ms": [round(c.timestamp_us / 1000.0, 2) for c in ck_list],
        }


@dataclass
class MandomFrame:
    timestamp_us: int
    target: float = 0.0
    measure: float = 0.0
    rate: float = 0.0
    cmd_out: float = 0.0
    p_term: float = 0.0
    i_term: float = 0.0
    d_term: float = 0.0
    motor_raw_angle: int = 0
    motor_rpm: int = 0
    motor_current: int = 0
    motor_temp: int = 35
    power_24v_mask: int = 0x07
    ref_power_limit: float = 80.0
    ref_power_actual: float = 0.0
    ref_buffer_energy: float = 60.0
    ref_heat: int = 0
    ref_heat_limit: int = 240
    vision_target: float = 0.0
    vision_age_ms: int = 5
    vision_valid: int = 1
    ctrl_mode: int = 1
    rc_ch0: int = 0
    rc_ch1: int = 0
    rc_ch2: int = 0
    rc_ch3: int = 0
    vt13_key_mask: int = 0
    fault_flags: int = 0
    aux0: float = 0.0
    aux1: float = 0.0
    aux2: float = 0.0
    aux3: float = 0.0
    aux4: float = 0.0
    custom_values: List[float] | None = None
    valid_roles: frozenset[int] | None = None
    has_pipeline: bool = False
    has_chassis_mapping: bool = False  # 工程显式指定限功率和供电掩码，不写入协议

    def to_tuple(self) -> tuple:
        return (
            int(self.timestamp_us),
            float(self.target), float(self.measure), float(self.rate), float(self.cmd_out),
            float(self.p_term), float(self.i_term), float(self.d_term),
            int(max(-32768, min(32767, round(self.motor_raw_angle)))),
            int(max(-32768, min(32767, round(self.motor_rpm)))),
            int(max(-32768, min(32767, round(self.motor_current)))),
            int(max(0, min(255, self.motor_temp))),
            int(max(0, min(255, self.power_24v_mask))),
            float(self.ref_power_limit), float(self.ref_power_actual), float(self.ref_buffer_energy),
            int(max(0, min(65535, self.ref_heat))),
            int(max(0, min(65535, self.ref_heat_limit))),
            float(self.vision_target),
            int(max(0, min(65535, self.vision_age_ms))),
            int(max(0, min(255, self.vision_valid))),
            int(max(0, min(255, self.ctrl_mode))),
            int(max(-32768, min(32767, self.rc_ch0))),
            int(max(-32768, min(32767, self.rc_ch1))),
            int(max(-32768, min(32767, self.rc_ch2))),
            int(max(-32768, min(32767, self.rc_ch3))),
            int(max(0, min(65535, self.vt13_key_mask))),
            int(max(0, min(65535, self.fault_flags))),
            float(self.aux0), float(self.aux1), float(self.aux2), float(self.aux3), float(self.aux4),
        )

    def to_compact_dict(self, *, csv_values=False) -> Dict[str, Any]:
        d = {
            "timestamp_us": self.timestamp_us,
            "t": round(self.timestamp_us / 1000.0, 2),
            "target": round(self.target, 4),
            "measure": round(self.measure, 4),
            "rate": round(self.rate, 4),
            "cmd_out": round(self.cmd_out, 3),
            "p": round(self.p_term, 3),
            "i": round(self.i_term, 3),
            "d": round(self.d_term, 3),
            "rpm": self.motor_rpm,
            "cur": self.motor_current,
            "angle_raw": self.motor_raw_angle,
            "temp": self.motor_temp,
            "p24v": self.power_24v_mask,
            "p_lim": round(self.ref_power_limit, 2),
            "p_act": round(self.ref_power_actual, 2),
            "buf_j": round(self.ref_buffer_energy, 3),
            "heat": self.ref_heat,
            "heat_lim": self.ref_heat_limit,
            "v_tgt": round(self.vision_target, 3),
            "v_age": self.vision_age_ms,
            "v_ok": self.vision_valid,
            "mode": self.ctrl_mode,
            "fault": self.fault_flags,
            "aux0": round(self.aux0, 4),
            "ctrl_raw": round(self.aux1, 3),
            "ctrl_clamped": round(self.aux2, 3),
            "ctrl_safe": round(self.aux3, 3),
            "actuator_cmd": round(self.aux4, 3),
        }
        if not self.has_pipeline:
            for key in ("ctrl_raw", "ctrl_clamped", "ctrl_safe", "actuator_cmd"):
                d[key] = None
        if self.valid_roles is not None:
            for role, key in enumerate(("target", "measure", "rate", "cmd_out", "p_act", "buf_j"), 1):
                if role not in self.valid_roles:
                    d[key] = None
            if not self.has_chassis_mapping:
                d["p24v"] = d["p_lim"] = None
            for key in ("p", "i", "d", "rpm", "cur", "angle_raw", "temp",
                        "heat", "heat_lim", "v_tgt", "v_age", "v_ok", "mode", "aux0"):
                d[key] = None
        if self.custom_values is not None:
            # CSV 已是用户填写的十进制值。V2 是 float32，显示七位有效数字以消除二进制尾差。
            d["ch"] = [(v if csv_values else float(f"{v:.7g}")) if math.isfinite(v) else None
                       for v in self.custom_values]
        return {key: None if isinstance(v, float) and not math.isfinite(v) else v for key, v in d.items()}


def encode_checkpoints_block(checkpoints: List[MandomCheckpoint]) -> bytes:
    """将控制器状态快照列表编码为可选尾部扩展块（MCKP + count + 128B*N + CRC16）。"""
    if not checkpoints:
        return b""
    chunks = [CKPT_BLK_HDR_STRUCT.pack(MANDOM_CKPT_MAGIC, len(checkpoints))]
    for ck in checkpoints:
        um = list(ck.user_mem or [])
        while len(um) < 8:
            um.append(0.0)
        chunks.append(CKPT_STRUCT.pack(
            MANDOM_CKPT_MAGIC,
            int(ck.timestamp_us),
            int(ck.tick),
            int(ck.state_mode),
            float(ck.integral),
            float(ck.prev_err),
            float(ck.prev_target),
            float(ck.filtered_target),
            float(ck.prev_d),
            float(ck.last_out),
            *[float(x) for x in um[:8]],
        ))
    body = b"".join(chunks)
    crc = crc16_ccitt(body)
    return body + struct.pack("<HH", crc, 0)


def _split_and_decode_checkpoints(data: bytes) -> tuple[bytes, List[MandomCheckpoint]]:
    """
    若文件末尾附带 MCKP Checkpoint 扩展块，则安全剥离并校验 CRC16；
    否则原样返回 data 与空列表，保持与旧版 .mandom 严格字节级兼容。
    """
    if len(data) < MANDOM_HEADER_SIZE + MANDOM_FOOTER_SIZE:
        return data, []

    magic, ver = struct.unpack_from("<4sH", data, 0)
    if magic != MANDOM_MAGIC:
        return data, []

    if ver == MANDOM_V2_VERSION:
        _, _, fsize, ch_count, _, _, fcount, _, _, _, _, _ = V2_HEADER_STRUCT.unpack_from(data, 0)
        base_len = MANDOM_HEADER_SIZE + ch_count * MANDOM_V2_DESC_SIZE + fcount * fsize + MANDOM_FOOTER_SIZE
    else:
        _, _, fsize, _, _, _, fcount, _, _, _ = HEADER_STRUCT.unpack_from(data, 0)
        base_len = MANDOM_HEADER_SIZE + fcount * fsize + MANDOM_FOOTER_SIZE

    if len(data) <= base_len:
        return data, []

    tail = data[base_len:]
    if len(tail) < 12 or tail[:4] != MANDOM_CKPT_MAGIC:
        return data, []

    _, ck_count = CKPT_BLK_HDR_STRUCT.unpack_from(tail, 0)
    expected_tail_len = 8 + ck_count * MANDOM_CHECKPOINT_SIZE + 4
    if len(tail) != expected_tail_len:
        raise ValueError(f"MCKP 状态快照扩展块长度异常：期望 {expected_tail_len}，实际 {len(tail)}")

    body = tail[:-4]
    expected_crc, _ = struct.unpack("<HH", tail[-4:])
    actual_crc = crc16_ccitt(body)
    if expected_crc != actual_crc:
        raise ValueError(f"MCKP 状态快照 CRC16 校验失败：期望 0x{expected_crc:04X}，实际 0x{actual_crc:04X}")

    ckpts: List[MandomCheckpoint] = []
    off = 8
    for _ in range(ck_count):
        cm, ts, tick, mode, integ, pe, pt, ft, pd, lo, *um = CKPT_STRUCT.unpack_from(tail, off)
        off += MANDOM_CHECKPOINT_SIZE
        if cm != MANDOM_CKPT_MAGIC:
            raise ValueError("MCKP 单条快照魔数错误")
        ckpts.append(MandomCheckpoint(
            timestamp_us=ts,
            tick=tick,
            state_mode=mode,
            integral=integ,
            prev_err=pe,
            prev_target=pt,
            filtered_target=ft,
            prev_d=pd,
            last_out=lo,
            user_mem=list(um),
        ))
    return data[:base_len], ckpts


def encode_mandom(header: MandomHeader, frames: List[MandomFrame]) -> bytes:
    """将头与帧列表编码为完整 .mandom 二进制字节流（含 CRC16 校验尾及可选 MCKP 快照扩展块）。"""
    name_bytes = header.scene_name.encode("utf-8")[:39]
    name_padded = name_bytes + b"\x00" * (40 - len(name_bytes))
    hdr_bytes = HEADER_STRUCT.pack(
        MANDOM_MAGIC,
        header.version,
        MANDOM_FRAME_SIZE,
        header.robot_type,
        header.trigger_reason,
        header.sample_rate_hz,
        len(frames),
        min(header.trigger_index, max(0, len(frames) - 1)),
        header.reserved_crc,
        name_padded,
    )
    chunks = [hdr_bytes]
    for f in frames:
        chunks.append(FRAME_STRUCT.pack(*f.to_tuple()))
    body = b"".join(chunks)
    crc = crc16_ccitt(body)
    footer = struct.pack("<HH", crc, 0)
    return body + footer + encode_checkpoints_block(header.checkpoints or [])


def encode_mandom_v2(
    header: MandomHeader,
    channels: List[MandomChannelDesc],
    timestamps_us: List[int],
    values_matrix: List[List[float]],
    faults: List[int],
) -> bytes:
    """编码 V2.0 自描述自定义通道 .mandom 二进制流（与 sdk/c/mandom_schema.c 字节级一致）。"""
    ch_count = len(channels)
    if ch_count == 0 or ch_count > 32:
        raise ValueError(f"自定义通道数必须在 1..32 范围内，当前: {ch_count}")
    fcount = len(values_matrix)
    sample_size = 4 + ch_count * 4 + 2

    name_bytes = header.scene_name.encode("utf-8")[:39]
    name_padded = name_bytes + b"\x00" * (40 - len(name_bytes))
    hdr_bytes = V2_HEADER_STRUCT.pack(
        MANDOM_MAGIC,
        MANDOM_V2_VERSION,
        sample_size,
        ch_count,
        0x01,  # MANDOM_V2_FLAG_HAS_FAULT
        header.sample_rate_hz,
        fcount,
        min(header.trigger_index, max(0, fcount - 1)),
        header.trigger_reason,
        header.robot_type,
        0,
        name_padded,
    )

    chunks = [hdr_bytes]
    for c in channels:
        nb = c.name.encode("utf-8")[:15]
        ub = c.unit.encode("utf-8")[:7]
        chunks.append(V2_DESC_STRUCT.pack(
            nb + b"\x00" * (16 - len(nb)),
            ub + b"\x00" * (8 - len(ub)),
            c.role,
            c.color_idx,
            b"\x00" * 6,
        ))

    sample_fmt = struct.Struct(f"<I{ch_count}fH")
    for i in range(fcount):
        chunks.append(sample_fmt.pack(int(timestamps_us[i]), *[float(v) for v in values_matrix[i]], int(faults[i])))

    body = b"".join(chunks)
    crc = crc16_ccitt(body)
    return body + struct.pack("<HH", crc, 0) + encode_checkpoints_block(header.checkpoints or [])


def decode_mandom(data: bytes) -> tuple[MandomHeader, List[MandomFrame]]:
    """自动识别并解析 V1.0（固定 96B）、V2.0（自描述自定义通道）及可选 MCKP 状态快照块。"""
    if len(data) < MANDOM_HEADER_SIZE + MANDOM_FOOTER_SIZE:
        raise ValueError("文件长度不足，不是合法的 .mandom 黑匣子文件")

    data, checkpoints = _split_and_decode_checkpoints(data)

    body = data[:-MANDOM_FOOTER_SIZE]
    footer = data[-MANDOM_FOOTER_SIZE:]
    expected_crc, _ = struct.unpack("<HH", footer)
    actual_crc = crc16_ccitt(body)
    if expected_crc != actual_crc:
        raise ValueError(f"CRC16 校验失败：期望 0x{expected_crc:04X}，实际 0x{actual_crc:04X}")

    magic, ver = struct.unpack_from("<4sH", data, 0)
    if magic != MANDOM_MAGIC:
        raise ValueError("文件魔数不匹配，期望 MNDM")

    if ver == MANDOM_V2_VERSION:
        _, _, fsize, ch_count, flags, sr_hz, fcount, trig_idx, trig_reason, rtype, _, raw_name = V2_HEADER_STRUCT.unpack_from(data, 0)
        has_fault = bool(flags & 0x01)
        expected_fsize = 4 + ch_count * 4 + (2 if has_fault else 0)
        if fsize != expected_fsize:
            raise ValueError(f"V2 单帧长度异常：期望 {expected_fsize}，实际 {fsize}")
        expected_len = MANDOM_HEADER_SIZE + ch_count * MANDOM_V2_DESC_SIZE + fcount * fsize + MANDOM_FOOTER_SIZE
        if len(data) != expected_len:
            raise ValueError(f"V2 文件总字节数异常：期望 {expected_len}，实际 {len(data)}")

        channels: List[MandomChannelDesc] = []
        offset = MANDOM_HEADER_SIZE
        for _ in range(ch_count):
            nb, ub, role, cidx, _ = V2_DESC_STRUCT.unpack_from(data, offset)
            offset += MANDOM_V2_DESC_SIZE
            channels.append(MandomChannelDesc(
                name=nb.split(b"\x00", 1)[0].decode("utf-8", errors="replace"),
                unit=ub.split(b"\x00", 1)[0].decode("utf-8", errors="replace"),
                role=role,
                color_idx=cidx,
            ))

        # 同角色多轴不能按表顺序猜。压力等自定义观测仍通过 ch 原样提供。
        role_map = {}
        ambiguous = set()
        for i, c in enumerate(channels):
            if c.role == 6 and c.unit.strip().lower() != "j":
                continue
            if c.role == 5 and c.unit.strip().lower() != "w":
                continue
            if c.role in role_map:
                ambiguous.add(c.role)
            role_map[c.role] = i
        for role in ambiguous:
            del role_map[role]
        valid_roles = frozenset(role_map)

        sample_fmt = struct.Struct(f"<I{ch_count}f" + ("H" if has_fault else ""))
        frames: List[MandomFrame] = []
        for _ in range(fcount):
            vals = sample_fmt.unpack_from(data, offset)
            offset += fsize
            ts = vals[0]
            ch_vals = list(vals[1:1 + ch_count])
            flt = vals[1 + ch_count] if has_fault else 0
            frames.append(MandomFrame(
                timestamp_us=ts,
                target=ch_vals[role_map[1]] if 1 in role_map else 0.0,
                measure=ch_vals[role_map[2]] if 2 in role_map else 0.0,
                rate=ch_vals[role_map[3]] if 3 in role_map else 0.0,
                cmd_out=ch_vals[role_map[4]] if 4 in role_map else 0.0,
                ref_power_actual=ch_vals[role_map[5]] if 5 in role_map else 0.0,
                ref_buffer_energy=ch_vals[role_map[6]] if 6 in role_map else 0.0,
                fault_flags=flt,
                custom_values=ch_vals, valid_roles=valid_roles,
            ))

        scene_name = raw_name.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
        header = MandomHeader(
            robot_type=rtype,
            trigger_reason=trig_reason,
            sample_rate_hz=sr_hz,
            frame_count=fcount,
            trigger_index=trig_idx,
            scene_name=scene_name,
            version=MANDOM_V2_VERSION,
            frame_size=fsize,
            channels=channels,
            checkpoints=checkpoints,
        )
        return header, frames

    # 默认兼容 V1.0 固定 96 字节 RM 标准帧
    magic, ver, fsize, rtype, trig_reason, sr_hz, fcount, trig_idx, rcrc, raw_name = HEADER_STRUCT.unpack_from(data, 0)
    if fsize != MANDOM_FRAME_SIZE:
        raise ValueError(f"单帧长度不匹配：期望 {MANDOM_FRAME_SIZE}，实际 {fsize}")

    expected_len = MANDOM_HEADER_SIZE + fcount * MANDOM_FRAME_SIZE + MANDOM_FOOTER_SIZE
    if len(data) != expected_len:
        raise ValueError(f"文件总字节数异常：期望 {expected_len}，实际 {len(data)}")

    scene_name = raw_name.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
    header = MandomHeader(
        robot_type=rtype,
        trigger_reason=trig_reason,
        sample_rate_hz=sr_hz,
        frame_count=fcount,
        trigger_index=trig_idx,
        scene_name=scene_name,
        version=ver,
        reserved_crc=rcrc,
        frame_size=MANDOM_FRAME_SIZE,
        channels=[],
        checkpoints=checkpoints,
    )

    frames = []
    offset = MANDOM_HEADER_SIZE
    for _ in range(fcount):
        vals = FRAME_STRUCT.unpack_from(data, offset)
        offset += MANDOM_FRAME_SIZE
        frames.append(MandomFrame(*vals))

    return header, frames


def extract_events(frames: List[MandomFrame], trigger_index: int) -> List[Dict[str, Any]]:
    """从帧序列中提取聚合后的异常事件标记点，用于时间轴高亮打点。"""
    events: List[Dict[str, Any]] = []
    prev_mask = 0
    for idx, f in enumerate(frames):
        newly = f.fault_flags & ~prev_mask
        prev_mask = f.fault_flags
        if not newly:
            continue
        for bit, label, kind in FAULT_BITS:
            if newly & bit:
                events.append({
                    "index": idx,
                    "t_ms": round(f.timestamp_us / 1000.0, 2),
                    "label": label,
                    "kind": kind,
                })
    if 0 <= trigger_index < len(frames):
        events.append({
            "index": trigger_index,
            "t_ms": round(frames[trigger_index].timestamp_us / 1000.0, 2),
            "label": "黑匣子触发冻结",
            "kind": "trigger",
        })
    events.sort(key=lambda e: e["index"])
    return events


def load_mandom_file(path: Path) -> tuple[MandomHeader, List[MandomFrame]]:
    hdr, frames = decode_mandom(path.read_bytes())
    if path.resolve().parent == Path(__file__).resolve().parents[1] / "samples" and path.name in {
            "chassis_power_sample.mandom", "dm4310_mit_sample.mandom", "gimbal_crash_sample.mandom"}:
        for frame in frames:
            frame.has_pipeline = frame.custom_values is None
    return hdr, frames


def save_mandom_file(path: Path, header: MandomHeader, frames: List[MandomFrame]) -> int:
    raw = encode_mandom(header, frames)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return len(raw)
