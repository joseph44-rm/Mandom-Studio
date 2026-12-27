"""Mandom .mandom 二进制黑匣子编解码器（与 sdk/c/mandom_blackbox.h 字节级完全一致）。"""

from __future__ import annotations

import struct
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import List, Dict, Any

MANDOM_MAGIC = b"MNDM"
MANDOM_VERSION = 0x0100
MANDOM_HEADER_SIZE = 64
MANDOM_FRAME_SIZE = 96
MANDOM_FOOTER_SIZE = 4

# 严格对齐 C 结构体 #pragma pack(push, 1)
HEADER_STRUCT = struct.Struct("<4sHHBBHIII40s")
FRAME_STRUCT = struct.Struct("<IfffffffhhhBBfffHHfHBBhhhhHH5f")

assert HEADER_STRUCT.size == MANDOM_HEADER_SIZE, f"Header size mismatch: {HEADER_STRUCT.size}"
assert FRAME_STRUCT.size == MANDOM_FRAME_SIZE, f"Frame size mismatch: {FRAME_STRUCT.size}"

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
class MandomHeader:
    robot_type: int
    trigger_reason: int
    sample_rate_hz: int
    frame_count: int
    trigger_index: int
    scene_name: str
    version: int = MANDOM_VERSION
    reserved_crc: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": f"0x{self.version:04X}",
            "robot_type": self.robot_type,
            "robot_type_name": ROBOT_TYPE_NAMES.get(self.robot_type, "未知"),
            "trigger_reason": self.trigger_reason,
            "trigger_reason_name": TRIGGER_REASON_NAMES.get(self.trigger_reason, "未知"),
            "sample_rate_hz": self.sample_rate_hz,
            "frame_count": self.frame_count,
            "trigger_index": self.trigger_index,
            "scene_name": self.scene_name,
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

    def to_compact_dict(self) -> Dict[str, Any]:
        return {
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
        }


def encode_mandom(header: MandomHeader, frames: List[MandomFrame]) -> bytes:
    """将头与帧列表编码为完整 .mandom 二进制字节流（含 CRC16 校验尾）。"""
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
    return body + footer


def decode_mandom(data: bytes) -> tuple[MandomHeader, List[MandomFrame]]:
    """解析并校验 .mandom 二进制字节流。"""
    if len(data) < MANDOM_HEADER_SIZE + MANDOM_FOOTER_SIZE:
        raise ValueError("文件长度不足，不是合法的 .mandom 黑匣子文件")

    body = data[:-MANDOM_FOOTER_SIZE]
    footer = data[-MANDOM_FOOTER_SIZE:]
    expected_crc, _ = struct.unpack("<HH", footer)
    actual_crc = crc16_ccitt(body)
    if expected_crc != actual_crc:
        raise ValueError(f"CRC16 校验失败：期望 0x{expected_crc:04X}，实际 0x{actual_crc:04X}")

    magic, ver, fsize, rtype, trig_reason, sr_hz, fcount, trig_idx, rcrc, raw_name = HEADER_STRUCT.unpack_from(data, 0)
    if magic != MANDOM_MAGIC:
        raise ValueError("文件魔数不匹配，期望 MNDM")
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
    )

    frames: List[MandomFrame] = []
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
    return decode_mandom(path.read_bytes())


def save_mandom_file(path: Path, header: MandomHeader, frames: List[MandomFrame]) -> int:
    raw = encode_mandom(header, frames)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return len(raw)
