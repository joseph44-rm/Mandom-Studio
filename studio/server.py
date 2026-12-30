"""Mandom-Studio 独立桌面应用本地后端服务（专属端口 19660，避免与 8765 等仿真冲突）。"""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import shutil
import socket
import subprocess
import sys
import traceback
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, Any, Tuple, List, Optional
from urllib.parse import urlparse, parse_qs

STUDIO_DIR = Path(__file__).resolve().parent
if str(STUDIO_DIR) not in sys.path:
    sys.path.insert(0, str(STUDIO_DIR))

from blackbox_codec import (
    MandomFrame,
    MandomHeader,
    decode_mandom,
    extract_events,
    load_mandom_file,
)
import analysis_worker
import projects
import csv_log
import sdk_bundle
import quick_pid
import algo_wrap
from compiler_sandbox import get_compiler_info
from demo_generator import (
    SAMPLE_METADATA,
    SAMPLES_DIR,
    ensure_all_samples,
    get_sample_code,
)
from sim_engine import build_provenance_info, missing_inputs
from serial_receiver import CAPTURES_DIR, HAS_PYSERIAL, SerialCaptureManager, list_serial_ports

WEB_DIR = STUDIO_DIR / "web"
DEFAULT_PORT = 19660
ACTIVE_PORT = DEFAULT_PORT

# 内存缓存已上传或已接收的自定义 .mandom 黑匣子
UPLOAD_CACHE: Dict[str, Tuple[MandomHeader, List[MandomFrame], Dict[str, Any]]] = {}
CAPTURE_MANAGER = SerialCaptureManager(captures_dir=CAPTURES_DIR)


def _project_hash(raw_sha, options, config, aliases):
    fields = [raw_sha, options, config]
    if aliases is not None:
        fields.append(aliases)
    return projects.signature(fields)


def _build_upload_payload(filename: str, raw: bytes, project=None, csv_options=None, aliases=None) -> Dict[str, Any]:
    """解析 .mandom 并按内容 SHA256 指纹匹配基线（供 /api/upload 与 /api/capture/open 共用）。"""
    is_csv = csv_options is not None
    hdr, frms = csv_log.decode(raw, filename, csv_options) if is_csv else decode_mandom(raw)
    if aliases is not None:
        if (not isinstance(aliases, list) or len(aliases) != len(hdr.channels)
                or any(not isinstance(x, str) or not x.strip() or len(x) > 64
                       or not x.isprintable() for x in aliases)):
            raise ValueError("通道名称须逐列提供，每项 1 到 64 个可显示字符")
        for ch, alias in zip(hdr.channels, aliases):
            ch.name = alias.strip()
    uid = f"upload_{uuid.uuid4().hex[:8]}"
    rec_fork = max(0, min(len(frms) - 2, hdr.trigger_index - int(hdr.sample_rate_hz * 0.5))) if hdr.trigger_reason else 0
    raw_sha = hashlib.sha256(raw).hexdigest()
    matched_sid = None
    for k_sid, k_meta in (() if is_csv else SAMPLE_METADATA.items()):
        kp = SAMPLES_DIR / k_meta["filename"]
        if kp.exists() and hashlib.sha256(kp.read_bytes()).hexdigest() == raw_sha:
            matched_sid = k_sid
            break

    fallback_id = matched_sid or (
        "chassis_power" if hdr.robot_type == 2 else ("dm4310_mit" if hdr.robot_type == 3 else "gimbal_crash")
    )
    base_meta = SAMPLE_METADATA[fallback_id]
    is_bound = matched_sid is not None
    binding_mode = "content_sha256" if is_bound else "unbound_view_only"
    warn_prefix = "" if is_bound else "⚠️【未绑定算法/参数基线】该文件尚未绑定工程配置（SHA256 未匹配已知基线），当前默认进入数据查看模式；请先确认控制代码、通道映射与参数快照后再进行验证！"
    if is_bound:
        for frame in frms:
            frame.has_pipeline = frame.custom_values is None
    missing = missing_inputs(frms)
    if missing:
        warn_prefix = "仅查看原始数据。缺少或无法唯一确定通道 " + "、".join(missing)
    meta = {
        "id": uid,
        "filename": filename,
        "matched_sample_id": matched_sid,
        "content_sha256": raw_sha[:16],
        "binding_mode": binding_mode,
        "title": f"已导入: {hdr.scene_name or filename}",
        "subtitle": f"{hdr.sample_rate_hz}Hz · {len(frms)} 帧 · CRC16 校验通过 · {'指纹已绑定' if is_bound else '仅查看/待绑定'}",
        "robot_type": hdr.robot_type,
        "recommended_fork": base_meta["recommended_fork"] if is_bound else rec_fork,
        "numeric_comparison_available": not missing and not is_bound,
        "algo_file": base_meta["algo_file"],
        "binding_verified": is_bound,
        "binding_warning": warn_prefix,
        "bug_summary": warn_prefix if warn_prefix else base_meta["bug_summary"],
        "fix_summary": base_meta["fix_summary"] if is_bound else "当前编辑器和参数是示例，请按本次记录核对。",
        "param_schema": base_meta["param_schema"],
        "buggy_params": base_meta["buggy_params"],
        "fixed_params": base_meta["fixed_params"],
        "sweep_ranges": base_meta["sweep_ranges"],
    }
    source = dict(filename=filename, content_b64=base64.b64encode(raw).decode(), sha256=raw_sha)
    if aliases is not None:
        source["aliases"] = aliases
    if is_csv:
        source["csv_options"] = csv_options
        meta.update(is_csv=True, subtitle=f"CSV · {len(frms)} 帧 · {hdr.sample_rate_hz} Hz",
                    binding_warning="原始表格已打开。选择「绑定工程」确认通道和控制代码。",
                    bug_summary="周期按时间列的中位间隔估算。" if csv_options.get("time") is not None and not csv_options.get("fixed")
                                else "时间由固定采样率生成，无法识别漏拍。")
    if project is not None:
        projects.configure(hdr, frms, project, meta)
        meta["project_hash"] = _project_hash(raw_sha, csv_options, project, aliases)
    UPLOAD_CACHE[uid] = (hdr, frms, meta)
    events = extract_events(frms, hdr.trigger_index if hdr.trigger_reason else -1)
    return {
        "ok": True,
        "sample_id": uid,
        "header": hdr.to_dict(),
        "meta": meta,
        "source": source,
        "code": project["code"] if project else get_sample_code(fallback_id),
        "events": events,
        "frames": [f.to_compact_dict(csv_values=is_csv) for f in frms],
    }


def pick_free_port(start_port: int = DEFAULT_PORT, span: int = 30) -> int:
    """从专属端口段自动选择可用端口，彻底避免与其他本地仿真服务冲突。"""
    for port in range(start_port, start_port + span):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return 0


def _sanitize_utf8_c(text: str, max_bytes: int) -> str:
    """按 UTF-8 实际字节数安全截断字符串（保留完整多字节中文字符，杜绝数组溢出与转义风险）。"""
    cleaned = str(text).replace("\\", "").replace('"', "").replace("\r", "").replace("\n", "")
    limit = max(0, max_bytes - 1)  # 预留 '\0'
    out_chars: List[str] = []
    used = 0
    for ch in cleaned:
        cb = len(ch.encode("utf-8"))
        if used + cb > limit:
            break
        out_chars.append(ch)
        used += cb
    return "".join(out_chars)


def _dedupe_channel_names(channels: List[Dict[str, Any]]) -> List[str]:
    seen = set()
    names: List[str] = []
    for idx, ch in enumerate(channels):
        base = _sanitize_utf8_c(ch.get("name", f"ch_{idx}"), 16) or f"ch_{idx}"
        cand = base
        suffix = 1
        while cand in seen:
            sfx = f"_{suffix}"
            cand = _sanitize_utf8_c(base, 16 - len(sfx)) + sfx
            suffix += 1
        seen.add(cand)
        names.append(cand)
    return names


def _budget(hz, sec, channels=None):
    if hz <= 0 or hz > 65535 or sec <= 0:
        raise ValueError("请检查采样频率与窗口长度")
    v2 = channels is not None
    size = 6 + 4 * min(32, channels or 3) if v2 else 96
    count = max(100, min(12000, hz * sec)) if v2 else max(200, min(10000, hz * sec))
    period = max(1, hz // 20)
    cap = max(4, (count + period - 1) // period + 2)
    total = count * size + 2 * cap * 128 + 146
    hint = (f"{count} 帧 × {size} B + 两组快照 × {cap} × 128 B + TX 146 B"
            f" = {total} B ({total/1024:.1f} KiB)，未计控制对象、栈和其他模块。")
    if total > 100 * 1024:
        hint += " 超过 100 KiB，建议缩短窗口或降低记录频率。"
    return dict(frame_bytes=size, total_frames=count, ckpt_period=period, ckpt_cap=cap,
                ram_bytes=total, ram_kb=round(total/1024, 1), ram_hint=hint)


def _sample_guard(hz, prefix, reason):
    # 用无符号差值处理微秒计数器回绕，紧急触发不受抽样间隔限制。
    return (f"    const uint32_t period = {round(1e6 / hz)}u;\n"
            f"    if ({prefix}tick_div && {reason} == MANDOM_TRIG_NONE &&\n"
            f"        (uint32_t)(ts_us - {prefix}last_us) < period - period / 8u) return;\n"
            f"    {prefix}last_us = ts_us;\n")


def generate_stm32_snippet(robot_type: int, sample_rate_hz: int, window_sec: int, scene_name: str, *, require_state=False) -> str:
    """生成可直接编译接入 STM32 工程的完整 V1.0 C99 模板（含零开销开关、窗口同步 Checkpoint 与可靠异步导出）。"""
    safe_scene = _sanitize_utf8_c(scene_name, 40)
    budget = _budget(sample_rate_hz, window_sec)
    total_frames, frame_bytes = budget["total_frames"], budget["frame_bytes"]
    ckpt_period, ckpt_cap = budget["ckpt_period"], budget["ckpt_cap"]
    post_frames = max(50, total_frames // 5)
    tx_bytes = 18 + 128
    type_enum = {
        1: "MANDOM_ROBOT_GIMBAL_1AXIS",
        2: "MANDOM_ROBOT_CHASSIS_POWER",
        3: "MANDOM_ROBOT_JOINT_MIT",
    }.get(robot_type, "MANDOM_ROBOT_GENERIC")
    trig_cond = {
        1: (
            "if (fabsf(frm.rate) > 320.0f) {\n"
            "        frm.fault_flags |= MANDOM_FAULT_OSC_DETECTED;\n"
            "        if (trig_reason == MANDOM_TRIG_NONE) trig_reason = MANDOM_TRIG_GYRO_SPIKE;\n"
            "    }\n"
            "    if (abs(frm.motor_current) >= 16000) {\n"
            "        frm.fault_flags |= MANDOM_FAULT_OVERCURRENT;\n"
            "        if (trig_reason == MANDOM_TRIG_NONE) trig_reason = MANDOM_TRIG_OVERCURRENT;\n"
            "    }"
        ),
        2: (
            "if (sig->referee_status == 1u && frm.ref_buffer_energy < 15.0f) {\n"
            "        frm.fault_flags |= MANDOM_FAULT_BUFFER_LOW;\n"
            "        if (trig_reason == MANDOM_TRIG_NONE) trig_reason = MANDOM_TRIG_POWER_BUFFER;\n"
            "    }\n"
            "    if (sig->referee_status == 1u && (frm.power_24v_mask & 0x02u) == 0u) {\n"
            "        frm.fault_flags |= MANDOM_FAULT_24V_OFF;\n"
            "        if (trig_reason == MANDOM_TRIG_NONE) trig_reason = MANDOM_TRIG_POWER_CUTOFF;\n"
            "    }"
        ),
        3: (
            "if (fabsf(frm.rate) > 12.0f) {\n"
            "        frm.fault_flags |= MANDOM_FAULT_OSC_DETECTED;\n"
            "        if (trig_reason == MANDOM_TRIG_NONE) trig_reason = MANDOM_TRIG_GYRO_SPIKE;\n"
            "    }"
        ),
    }.get(
        robot_type,
        "if (abs(frm.motor_current) >= 15000) {\n"
        "        frm.fault_flags |= MANDOM_FAULT_OVERCURRENT;\n"
        "        if (trig_reason == MANDOM_TRIG_NONE) trig_reason = MANDOM_TRIG_OVERCURRENT;\n"
        "    }",
    )

    return (
        f"/* 自动生成：Mandom-Studio V1.0 STM32 完整 C99 接入模板（可直接通过 GCC / Keil AC6 编译）\n"
        f" * 静态内存预算 {budget['ram_hint']}\n"
        f" * 记录频率 {sample_rate_hz} Hz。每个控制拍调用，过快调用会抽样，触发优先。\n"
        f" * 逐拍复现要求控制与记录同频，漏拍或抽样时只能近似回放。\n"
        f" * 启用 -DMANDOM_ENABLE=0 时，所有静态缓冲区与采样逻辑会在编译期彻底移除（0 字节 RAM）。\n"
        f" */\n"
        f'#include "mandom_blackbox.h"\n'
        f'#include "mandom_export.h"\n'
        f"#include <math.h>\n"
        f"#include <stdlib.h>\n"
        f"#include <string.h>\n\n"
        f"/* 硬件适配接口：请对接你的 DWT/TIM、HAL_GetTick 与 USB/UART DMA */\n"
        f"extern uint32_t MandomPort_GetMicros(void);\n"
        f"extern uint32_t MandomPort_GetMillis(void);\n"
        f"extern MandomTxStatus_t MandomPort_AsyncSend(const uint8_t *buf, size_t len, void *ctx);\n\n"
        f"/* 业务变量结构（请替换为你工程中真实的控制器/电机/裁判/视觉变量） */\n"
        f"typedef struct {{\n"
        f"    float target, measure, rate;\n"
        f"    float ctrl_raw, ctrl_clamped, cmd_out, ctrl_safe, actuator_cmd;\n"
        f"    float p_term, i_term, d_term;\n"
        f"    int16_t motor_ecd, motor_rpm, motor_current;\n"
        f"    float power_limit, power_actual, buffer_energy;\n"
        f"    float vision_target;\n"
        f"    uint16_t vision_age_ms;\n"
        f"    uint8_t referee_status; /* 0 未收到，1 新鲜有效，2 已过期。调用方按接收时间更新 */\n"
        f"    uint8_t vision_valid, power_24v_mask, state_mode, manual_trig;\n"
        f"    double integral, prev_err, prev_target, filtered_target, prev_d, last_out;\n"
        f"    double user_mem[8];\n"
        + ("    uint8_t has_state;\n" if require_state else "")
        + f"    uint32_t algo_tick;\n"
        f"}} MandomUserSignals_t;\n\n"
        f"#if !MANDOM_ENABLE\n"
        f"void Mandom_UserInit(void) {{}}\n"
        f"void Mandom_UserTick(const MandomUserSignals_t *sig) {{ (void)sig; }}\n"
        f"void Mandom_UserBackgroundPoll(void) {{}}\n"
        f"void Mandom_UserOnTxComplete(void) {{}}\n"
        f"void Mandom_UserOnTxError(void) {{}}\n"
        f"void Mandom_UserOnRxCtrl(const uint8_t *rx, size_t len) {{ (void)rx; (void)len; }}\n"
        f"void Mandom_UserRetryExport(void) {{}}\n"
        f"#else\n\n"
        f"static MandomFrame_t g_mandom_buf[{total_frames}u];\n"
        f"static MandomCheckpoint_t g_ckpts[{ckpt_cap}u];\n"
        f"static MandomCheckpoint_t g_ckpts_export[{ckpt_cap}u];\n"
        f"static uint32_t g_last_us;\n"
        f"static uint32_t g_ckpt_write = 0u, g_ckpt_count = 0u, g_tick_div = 0u;\n"
        f"static uint8_t g_tx_buf[{tx_bytes}u];\n"
        f"static MandomBlackbox_t g_blackbox;\n"
        f"static MandomExporter_t g_exporter;\n"
        f"static uint8_t g_export_started = 0u;\n\n"
        f"void Mandom_UserInit(void)\n{{\n"
        f"    Mandom_Init(&g_blackbox, g_mandom_buf, {total_frames}u, {post_frames}u, {sample_rate_hz}u,\n"
        f"                {type_enum}, \"{safe_scene}\");\n"
        f"    MandomExportConfig_t cfg = MandomExport_DefaultConfig();\n"
        f"    MandomExport_Init(&g_exporter, g_tx_buf, sizeof(g_tx_buf), MandomPort_AsyncSend, NULL, &cfg);\n"
        f"    g_ckpt_write = 0u; g_ckpt_count = 0u; g_tick_div = 0u; g_export_started = 0u;\n"
        f"}}\n\n"
        f"static uint32_t collect_valid_ckpts_v1(void)\n{{\n"
        f"    if (g_blackbox.count == 0u || g_ckpt_count == 0u) return 0u;\n"
        f"    uint32_t oldest_idx = (g_blackbox.count < g_blackbox.capacity) ? 0u : g_blackbox.write_idx;\n"
        f"    uint32_t newest_idx = (oldest_idx + g_blackbox.count - 1u) % g_blackbox.capacity;\n"
        f"    uint32_t ts_min = g_blackbox.buffer[oldest_idx].timestamp_us;\n"
        f"    uint32_t ts_max = g_blackbox.buffer[newest_idx].timestamp_us;\n"
        f"    uint32_t c_old  = (g_ckpt_count < {ckpt_cap}u) ? 0u : g_ckpt_write;\n"
        f"    uint32_t out_n  = 0u;\n"
        f"    for (uint32_t i = 0u; i < g_ckpt_count; ++i) {{\n"
        f"        const MandomCheckpoint_t *ck = &g_ckpts[(c_old + i) % {ckpt_cap}u];\n"
        f"        int in_win = (ts_min <= ts_max)\n"
        f"            ? (ck->timestamp_us >= ts_min && ck->timestamp_us <= ts_max)\n"
        f"            : (ck->timestamp_us >= ts_min || ck->timestamp_us <= ts_max);\n"
        f"        if (in_win) g_ckpts_export[out_n++] = *ck;\n"
        f"    }}\n"
        f"    return out_n;\n"
        f"}}\n\n"
        f"static void capture_checkpoint(const MandomUserSignals_t *sig, uint32_t ts_us)\n{{\n"
        f"    if (Mandom_IsFrozen(&g_blackbox)) return;\n"
        f"    MandomCheckpoint_t ck;\n"
        f"    memset(&ck, 0, sizeof(ck));\n"
        f"    ck.magic[0] = MANDOM_CKPT_MAGIC_0; ck.magic[1] = MANDOM_CKPT_MAGIC_1;\n"
        f"    ck.magic[2] = MANDOM_CKPT_MAGIC_2; ck.magic[3] = MANDOM_CKPT_MAGIC_3;\n"
        f"    ck.timestamp_us = ts_us; ck.tick = sig->algo_tick; ck.state_mode = sig->state_mode;\n"
        f"    ck.integral = sig->integral; ck.prev_err = sig->prev_err;\n"
        f"    ck.prev_target = sig->prev_target; ck.filtered_target = sig->filtered_target;\n"
        f"    ck.prev_d = sig->prev_d; ck.last_out = sig->last_out;\n"
        f"    memcpy(ck.user_mem, sig->user_mem, sizeof(ck.user_mem));\n"
        f"    g_ckpts[g_ckpt_write] = ck;\n"
        f"    g_ckpt_write = (g_ckpt_write + 1u) % {ckpt_cap}u;\n"
        f"    if (g_ckpt_count < {ckpt_cap}u) g_ckpt_count++;\n"
        f"}}\n\n"
        f"void Mandom_UserTick(const MandomUserSignals_t *sig)\n{{\n"
        f"    if (!sig || Mandom_IsFrozen(&g_blackbox)) return;\n"
        f"    uint32_t ts_us = MandomPort_GetMicros();\n"
        f"    MandomFrame_t frm;\n"
        f"    memset(&frm, 0, sizeof(frm));\n"
        f"    frm.timestamp_us      = ts_us;\n"
        f"    frm.target            = sig->target;\n"
        f"    frm.measure           = sig->measure;\n"
        f"    frm.rate              = sig->rate;\n"
        f"    frm.cmd_out           = sig->cmd_out;       /* 控制器真实返回输出 */\n"
        f"    frm.p_term            = sig->p_term;\n"
        f"    frm.i_term            = sig->i_term;\n"
        f"    frm.d_term            = sig->d_term;\n"
        f"    frm.motor_raw_angle   = sig->motor_ecd;\n"
        f"    frm.motor_rpm         = sig->motor_rpm;\n"
        f"    frm.motor_current     = sig->motor_current;\n"
        f"    frm.power_24v_mask    = sig->power_24v_mask;\n"
        f"    frm.ref_power_limit   = sig->power_limit;\n"
        f"    frm.ref_power_actual  = sig->power_actual;\n"
        f"    frm.ref_buffer_energy = sig->buffer_energy;\n"
        f"    frm.vision_target     = sig->vision_target;\n"
        f"    frm.vision_age_ms     = sig->vision_age_ms;\n"
        f"    frm.vision_valid      = sig->vision_valid;\n"
        f"    frm.ctrl_mode         = sig->state_mode;\n"
        f"    frm.aux[1]            = sig->ctrl_raw;\n"
        f"    frm.aux[2]            = sig->ctrl_clamped;\n"
        f"    frm.aux[3]            = sig->ctrl_safe;\n"
        f"    frm.aux[4]            = sig->actuator_cmd;\n\n"
        f"    MandomTriggerReason_t trig_reason = MANDOM_TRIG_NONE;\n"
        f"    {trig_cond}\n"
        f"    if (sig->manual_trig) {{\n"
        f"        frm.fault_flags |= MANDOM_FAULT_USER_MARK;\n"
        f"        if (trig_reason == MANDOM_TRIG_NONE) trig_reason = MANDOM_TRIG_MANUAL;\n"
        f"    }}\n"
        + _sample_guard(sample_rate_hz, "g_", "trig_reason")
        + f"    if ((g_tick_div++ % {ckpt_period}u) == 0u{' && sig->has_state' if require_state else ''}) capture_checkpoint(sig, ts_us);\n\n"
        f"    Mandom_PushAndTrigger(&g_blackbox, &frm, frm.fault_flags, trig_reason);\n"
        f"}}\n\n"
        f"void Mandom_UserBackgroundPoll(void)\n{{\n"
        f"    uint32_t now = MandomPort_GetMillis();\n"
        f"    if (Mandom_IsFrozen(&g_blackbox) && !g_export_started) {{\n"
        f"        uint32_t valid_ck = collect_valid_ckpts_v1();\n"
        f"        if (MandomExport_StartV1(&g_exporter, &g_blackbox, g_ckpts_export, valid_ck, now) == 0) {{\n"
        f"            g_export_started = 1u;\n"
        f"        }}\n"
        f"    }}\n"
        f"    MandomExportState_t st = MandomExport_Poll(&g_exporter, now);\n"
        f"    if (st == MANDOM_EXP_DONE) {{\n"
        f"        if (MandomExport_ResetV1IfConfirmed(&g_exporter, &g_blackbox) == 0) {{\n"
        f"            g_ckpt_write = 0u; g_ckpt_count = 0u; g_tick_div = 0u; g_export_started = 0u;\n"
        f"        }}\n"
        f"    }}\n"
        f"    /* 导出失败(FAILED)时严禁 Reset，保留冻结数据，等待调用 Mandom_UserRetryExport() */\n"
        f"}}\n\n"
        f"void Mandom_UserRetryExport(void)\n{{\n"
        f"    if (Mandom_IsFrozen(&g_blackbox) && g_exporter.state == MANDOM_EXP_FAILED) {{\n"
        f"        uint32_t valid_ck = collect_valid_ckpts_v1();\n"
        f"        g_export_started = (MandomExport_StartV1(&g_exporter, &g_blackbox, g_ckpts_export, valid_ck, MandomPort_GetMillis()) == 0) ? 1u : 0u;\n"
        f"    }}\n"
        f"}}\n"
        f"void Mandom_UserOnTxComplete(void) {{ MandomExport_OnTxComplete(&g_exporter, MandomPort_GetMillis()); }}\n"
        f"void Mandom_UserOnTxError(void) {{ MandomExport_OnTxError(&g_exporter, MandomPort_GetMillis()); }}\n"
        f"void Mandom_UserOnRxCtrl(const uint8_t *rx, size_t len) {{ MandomExport_OnRxPacket(&g_exporter, rx, len, MandomPort_GetMillis()); }}\n"
        f"#endif /* MANDOM_ENABLE */\n"
    )


def generate_v2_snippet(channels: List[Dict[str, Any]], sample_rate_hz: int, window_sec: int, scene_name: str, *, require_state=False) -> str:
    """生成合法 C99（GCC/Clang/Keil AC6 均可直接编译）的 V2.0 自描述通道完整接入模板。"""
    clean_chs = channels[:32] or [
        {"name": "target", "unit": "deg", "role": 1},
        {"name": "measure", "unit": "deg", "role": 2},
        {"name": "output", "unit": "raw", "role": 4},
    ]
    ch_count = len(clean_chs)
    budget = _budget(sample_rate_hz, window_sec, ch_count)
    total_frames, frame_bytes = budget["total_frames"], budget["frame_bytes"]
    ckpt_period, ckpt_cap = budget["ckpt_period"], budget["ckpt_cap"]
    post_frames = max(20, total_frames // 5)
    saved_pct = round((1.0 - frame_bytes / 96.0) * 100.0)
    role_enum_map = {
        0: "MANDOM_ROLE_GENERIC",
        1: "MANDOM_ROLE_TARGET",
        2: "MANDOM_ROLE_MEASURE",
        3: "MANDOM_ROLE_RATE",
        4: "MANDOM_ROLE_OUTPUT",
        5: "MANDOM_ROLE_POWER",
        6: "MANDOM_ROLE_BUFFER",
    }
    safe_scene = _sanitize_utf8_c(scene_name, 40)
    unique_names = _dedupe_channel_names(clean_chs)
    ch_lines = []
    for idx, ch in enumerate(clean_chs):
        cname = unique_names[idx]
        cunit = _sanitize_utf8_c(ch.get("unit", ""), 8)
        crole = role_enum_map.get(int(ch.get("role", 0)), "MANDOM_ROLE_GENERIC")
        # 严格使用 C99 合法常量结构体初始化 + UTF-8 实际字节安全截断（中文名绝不溢出数组！）
        ch_lines.append(
            f'    {{ "{cname}", "{cunit}", (uint8_t){crole}, {idx % 8}u, {{0u}} }},'
        )

    return (
        f"/* 自动生成：Mandom V2.0 自描述自定义通道完整 C99 模板（兼容 GCC / Keil AC6 / 中文 UTF-8）\n"
        f" * 单帧仅 {frame_bytes} 字节（{ch_count} 通道，相比 V1.0 固定 96B {'节省' if saved_pct >= 0 else '增加'} {abs(saved_pct)}% RAM）\n"
        f" * 静态内存预算 {budget['ram_hint']}\n"
        f" * 记录频率 {sample_rate_hz} Hz。每个控制拍调用，过快调用会抽样，触发优先。\n"
        f" * 逐拍复现要求控制与记录同频，漏拍或抽样时只能近似回放。\n"
        f" * 启用 -DMANDOM_ENABLE=0 时，所有静态缓冲区在编译期彻底移除（0 字节 RAM）。\n"
        f" */\n"
        f'#include "mandom_schema.h"\n'
        f'#include "mandom_export.h"\n'
        f"#include <string.h>\n\n"
        f"extern uint32_t MandomPort_GetMicros(void);\n"
        f"extern uint32_t MandomPort_GetMillis(void);\n"
        f"extern MandomTxStatus_t MandomPort_AsyncSend(const uint8_t *buf, size_t len, void *ctx);\n\n"
        f"typedef struct {{\n"
        f"    float values[{ch_count}u];\n"
        f"    uint16_t fault_flags;\n"
        f"    uint8_t manual_trig;\n"
        f"    uint8_t state_mode;\n"
        f"    double integral, prev_err, prev_target, filtered_target, prev_d, last_out;\n"
        f"    double user_mem[8];\n"
        + ("    uint8_t has_state;\n" if require_state else "")
        + f"    uint32_t algo_tick;\n"
        f"}} MandomV2Signals_t;\n\n"
        f"#if !MANDOM_ENABLE\n"
        f"void Mandom_V2_UserInit(void) {{}}\n"
        f"void Mandom_V2_UserTick(const MandomV2Signals_t *sig) {{ (void)sig; }}\n"
        f"void Mandom_V2_BackgroundPoll(void) {{}}\n"
        f"void Mandom_V2_OnTxComplete(void) {{}}\n"
        f"void Mandom_V2_OnTxError(void) {{}}\n"
        f"void Mandom_V2_OnRxCtrl(const uint8_t *rx, size_t len) {{ (void)rx; (void)len; }}\n"
        f"void Mandom_V2_RetryExport(void) {{}}\n"
        f"#else\n\n"
        f"/* 合法 C99 静态常量结构体数组初始化（GCC / Clang / Keil AC6 全兼容） */\n"
        f"static const MandomChannelDesc_t g_channels[{ch_count}u] = {{\n"
        + "\n".join(ch_lines) + "\n};\n\n"
        f"static uint8_t g_mandom_v2_buf[{total_frames}u * MANDOM_V2_SAMPLE_BYTES({ch_count}u)];\n"
        f"static MandomCheckpoint_t g_v2_ckpts[{ckpt_cap}u];\n"
        f"static MandomCheckpoint_t g_v2_ckpts_export[{ckpt_cap}u];\n"
        f"static uint32_t g_v2_last_us;\n"
        f"static uint32_t g_v2_ckpt_write = 0u, g_v2_ckpt_count = 0u, g_v2_tick_div = 0u;\n"
        f"static uint8_t g_v2_tx_buf[MANDOM_PKT_OVERHEAD + MANDOM_PKT_MAX_PAYLOAD];\n"
        f"static MandomSchemaBox_t g_schema_box;\n"
        f"static MandomExporter_t g_v2_exporter;\n"
        f"static uint8_t g_v2_export_started = 0u;\n\n"
        f"/* 按故障优先级完整映射 fault_flags -> MandomTriggerReason_t（仅记录型位如积分饱和不误触发冻结） */\n"
        f"static MandomTriggerReason_t map_fault_to_reason(uint16_t fault, uint8_t manual_trig)\n{{\n"
        f"    if (fault & MANDOM_FAULT_24V_OFF)      return MANDOM_TRIG_POWER_CUTOFF;\n"
        f"    if (fault & MANDOM_FAULT_BUFFER_LOW)   return MANDOM_TRIG_POWER_BUFFER;\n"
        f"    if (fault & MANDOM_FAULT_OVERCURRENT)  return MANDOM_TRIG_OVERCURRENT;\n"
        f"    if (fault & MANDOM_FAULT_VISION_JUMP)  return MANDOM_TRIG_VISION_JUMP;\n"
        f"    if (fault & MANDOM_FAULT_OSC_DETECTED) return MANDOM_TRIG_GYRO_SPIKE;\n"
        f"    if (fault & MANDOM_FAULT_VISION_DROP)  return MANDOM_TRIG_VISION_JUMP;\n"
        f"    if (manual_trig || (fault & MANDOM_FAULT_USER_MARK)) return MANDOM_TRIG_MANUAL;\n"
        f"    return MANDOM_TRIG_NONE;\n"
        f"}}\n\n"
        f"static uint32_t collect_valid_ckpts_v2(void)\n{{\n"
        f"    if (g_schema_box.count == 0u || g_v2_ckpt_count == 0u) return 0u;\n"
        f"    uint32_t oldest_idx = (g_schema_box.count < g_schema_box.capacity) ? 0u : g_schema_box.write_idx;\n"
        f"    uint32_t newest_idx = (oldest_idx + g_schema_box.count - 1u) % g_schema_box.capacity;\n"
        f"    uint32_t ts_min = 0u, ts_max = 0u;\n"
        f"    memcpy(&ts_min, g_schema_box.raw_buffer + (size_t)oldest_idx * g_schema_box.sample_bytes, 4u);\n"
        f"    memcpy(&ts_max, g_schema_box.raw_buffer + (size_t)newest_idx * g_schema_box.sample_bytes, 4u);\n"
        f"    uint32_t c_old = (g_v2_ckpt_count < {ckpt_cap}u) ? 0u : g_v2_ckpt_write;\n"
        f"    uint32_t out_n = 0u;\n"
        f"    for (uint32_t i = 0u; i < g_v2_ckpt_count; ++i) {{\n"
        f"        const MandomCheckpoint_t *ck = &g_v2_ckpts[(c_old + i) % {ckpt_cap}u];\n"
        f"        int in_win = (ts_min <= ts_max)\n"
        f"            ? (ck->timestamp_us >= ts_min && ck->timestamp_us <= ts_max)\n"
        f"            : (ck->timestamp_us >= ts_min || ck->timestamp_us <= ts_max);\n"
        f"        if (in_win) g_v2_ckpts_export[out_n++] = *ck;\n"
        f"    }}\n"
        f"    return out_n;\n"
        f"}}\n\n"
        f"void Mandom_V2_UserInit(void)\n{{\n"
        f"    MandomSchema_Init(&g_schema_box, g_channels, {ch_count}u,\n"
        f"                      g_mandom_v2_buf, sizeof(g_mandom_v2_buf),\n"
        f"                      {total_frames}u, {post_frames}u, {sample_rate_hz}u,\n"
        f"                      MANDOM_ROBOT_GENERIC, \"{safe_scene}\");\n"
        f"    MandomExportConfig_t cfg = MandomExport_DefaultConfig();\n"
        f"    MandomExport_Init(&g_v2_exporter, g_v2_tx_buf, sizeof(g_v2_tx_buf), MandomPort_AsyncSend, NULL, &cfg);\n"
        f"    g_v2_ckpt_write = 0u; g_v2_ckpt_count = 0u; g_v2_tick_div = 0u; g_v2_export_started = 0u;\n"
        f"}}\n\n"
        f"void Mandom_V2_UserTick(const MandomV2Signals_t *sig)\n{{\n"
        f"    if (!sig || MandomSchema_IsFrozen(&g_schema_box)) return;\n"
        f"    uint32_t ts_us = MandomPort_GetMicros();\n"
        f"    uint16_t fault = sig->fault_flags;\n"
        f"    if (sig->manual_trig) fault |= MANDOM_FAULT_USER_MARK;\n"
        f"    MandomTriggerReason_t trig_reason = map_fault_to_reason(fault, sig->manual_trig);\n"
        + _sample_guard(sample_rate_hz, "g_v2_", "trig_reason")
        + f"    if ((g_v2_tick_div++ % {ckpt_period}u) == 0u{' && sig->has_state' if require_state else ''}) {{\n"
        f"        MandomCheckpoint_t ck;\n"
        f"        memset(&ck, 0, sizeof(ck));\n"
        f"        ck.magic[0] = MANDOM_CKPT_MAGIC_0; ck.magic[1] = MANDOM_CKPT_MAGIC_1;\n"
        f"        ck.magic[2] = MANDOM_CKPT_MAGIC_2; ck.magic[3] = MANDOM_CKPT_MAGIC_3;\n"
        f"        ck.timestamp_us = ts_us; ck.tick = sig->algo_tick; ck.state_mode = sig->state_mode;\n"
        f"        ck.integral = sig->integral; ck.prev_err = sig->prev_err;\n"
        f"        ck.prev_target = sig->prev_target; ck.filtered_target = sig->filtered_target;\n"
        f"        ck.prev_d = sig->prev_d; ck.last_out = sig->last_out;\n"
        f"        memcpy(ck.user_mem, sig->user_mem, sizeof(ck.user_mem));\n"
        f"        g_v2_ckpts[g_v2_ckpt_write] = ck;\n"
        f"        g_v2_ckpt_write = (g_v2_ckpt_write + 1u) % {ckpt_cap}u;\n"
        f"        if (g_v2_ckpt_count < {ckpt_cap}u) g_v2_ckpt_count++;\n"
        f"    }}\n"
        f"    MandomSchema_PushAndTrigger(&g_schema_box, ts_us, sig->values, fault, trig_reason);\n"
        f"}}\n\n"
        f"void Mandom_V2_BackgroundPoll(void)\n{{\n"
        f"    uint32_t now = MandomPort_GetMillis();\n"
        f"    if (MandomSchema_IsFrozen(&g_schema_box) && !g_v2_export_started) {{\n"
        f"        uint32_t valid_ck = collect_valid_ckpts_v2();\n"
        f"        if (MandomExport_StartV2(&g_v2_exporter, &g_schema_box, g_v2_ckpts_export, valid_ck, now) == 0) {{\n"
        f"            g_v2_export_started = 1u;\n"
        f"        }}\n"
        f"    }}\n"
        f"    MandomExportState_t st = MandomExport_Poll(&g_v2_exporter, now);\n"
        f"    if (st == MANDOM_EXP_DONE) {{\n"
        f"        if (MandomExport_ResetV2IfConfirmed(&g_v2_exporter, &g_schema_box) == 0) {{\n"
        f"            g_v2_ckpt_write = 0u; g_v2_ckpt_count = 0u; g_v2_tick_div = 0u; g_v2_export_started = 0u;\n"
        f"        }}\n"
        f"    }}\n"
        f"    /* 导出失败时保留冻结数据，调用 Mandom_V2_RetryExport() 重试 */\n"
        f"}}\n\n"
        f"void Mandom_V2_RetryExport(void)\n{{\n"
        f"    if (MandomSchema_IsFrozen(&g_schema_box) && g_v2_exporter.state == MANDOM_EXP_FAILED) {{\n"
        f"        uint32_t valid_ck = collect_valid_ckpts_v2();\n"
        f"        g_v2_export_started = (MandomExport_StartV2(&g_v2_exporter, &g_schema_box, g_v2_ckpts_export, valid_ck, MandomPort_GetMillis()) == 0) ? 1u : 0u;\n"
        f"    }}\n"
        f"}}\n"
        f"void Mandom_V2_OnTxComplete(void) {{ MandomExport_OnTxComplete(&g_v2_exporter, MandomPort_GetMillis()); }}\n"
        f"void Mandom_V2_OnTxError(void) {{ MandomExport_OnTxError(&g_v2_exporter, MandomPort_GetMillis()); }}\n"
        f"void Mandom_V2_OnRxCtrl(const uint8_t *rx, size_t len) {{ MandomExport_OnRxPacket(&g_v2_exporter, rx, len, MandomPort_GetMillis()); }}\n"
        f"#endif /* MANDOM_ENABLE */\n"
    )


def _load_dataset(sample_id: str) -> Tuple[MandomHeader, List[MandomFrame], Dict[str, Any], str]:
    if sample_id in UPLOAD_CACHE:
        hdr, frms, meta = UPLOAD_CACHE[sample_id]
        fallback_id = meta.get("matched_sample_id") or (
            "chassis_power" if hdr.robot_type == 2 else ("dm4310_mit" if hdr.robot_type == 3 else "gimbal_crash")
        )
        return hdr, frms, meta, meta["project"]["code"] if "project" in meta else get_sample_code(fallback_id)

    if sample_id not in SAMPLE_METADATA:
        raise FileNotFoundError(f"未找到指定样本: {sample_id}")
    meta = SAMPLE_METADATA[sample_id]
    path = SAMPLES_DIR / meta["filename"]
    if not path.exists():
        ensure_all_samples()
    hdr, frms = load_mandom_file(path)
    return hdr, frms, meta, get_sample_code(sample_id)


def _make_provenance(
    sample_id: str,
    hdr: MandomHeader,
    frms: List[MandomFrame],
    meta: Dict[str, Any],
    baseline_code: str,
    candidate_code: str,
    candidate_params: Dict[str, Any],
) -> Dict[str, Any]:
    if sample_id in SAMPLE_METADATA:
        path = SAMPLES_DIR / meta["filename"]
        sha16 = hashlib.sha256(path.read_bytes()).hexdigest()[:16] if path.exists() else "builtin"
        log_meta = {
            "filename": meta.get("filename", sample_id),
            "scene_name": hdr.scene_name,
            "content_sha256": sha16,
            "protocol_version": f"0x{hdr.version:04X}",
            "binding_verified": True,
            "binding_mode": "builtin_sample",
            "algo_file": meta.get("algo_file", "algo.c"),
        }
        base_params = meta.get("buggy_params")
    else:
        is_bound = bool(meta.get("binding_verified", False))
        log_meta = {
            "filename": meta.get("filename", sample_id),
            "scene_name": hdr.scene_name,
            "content_sha256": meta.get("content_sha256", "unknown"),
            "protocol_version": f"0x{hdr.version:04X}",
            "binding_verified": is_bound,
            "binding_mode": meta.get("binding_mode", "unbound_view_only"),
            "algo_file": meta.get("algo_file", "未绑定") if is_bound else "未绑定基线代码",
        }
        if "project" in meta:
            log_meta["algo_file"] = "用户声明的工程基线"
        base_params = meta.get("buggy_params") if is_bound or "project" in meta else None
        if not is_bound and "project" not in meta:
            baseline_code = ""
    return build_provenance_info(
        frames=frms,
        sample_rate_hz=hdr.sample_rate_hz,
        candidate_code=candidate_code,
        baseline_code=baseline_code,
        candidate_params=candidate_params,
        baseline_params=base_params,
        log_meta=log_meta,
    )


def _find_app_browser() -> Optional[str]:
    """优先查找 Edge/Chrome 用于启动无地址栏独立桌面应用窗口。"""
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for p in candidates:
        if Path(p).exists():
            return p
    for name in ("msedge", "google-chrome", "chromium", "chrome"):
        found = shutil.which(name)
        if found:
            return found
    return None


def launch_ui(url: str, app_mode: bool = True) -> None:
    if app_mode:
        browser = _find_app_browser()
        if browser:
            try:
                subprocess.Popen([
                    browser,
                    f"--app={url}",
                    "--window-size=1440,900",
                    "--disable-features=TranslateUI",
                ])
                return
            except OSError:
                pass
    webbrowser.open(url)


class MandomHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:
        return

    def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path) -> None:
        if not path.exists() or not path.is_file():
            self._send_json(404, {"ok": False, "error": f"资源不存在: {path.name}"})
            return
        ctype, _ = mimetypes.guess_type(str(path))
        if path.suffix == ".js":
            ctype = "application/javascript; charset=utf-8"
        elif path.suffix == ".css":
            ctype = "text/css; charset=utf-8"
        elif path.suffix == ".html":
            ctype = "text/html; charset=utf-8"
        elif path.suffix == ".svg":
            ctype = "image/svg+xml"
        elif path.suffix == ".webmanifest":
            ctype = "application/manifest+json; charset=utf-8"
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        try:
            if path in ("/", "/index.html"):
                self._send_file(WEB_DIR / "index.html")
                return
            if path == "/manifest.webmanifest":
                self._send_file(WEB_DIR / "manifest.webmanifest")
                return
            if path.startswith("/static/"):
                rel = path[len("/static/"):]
                target = (WEB_DIR / rel).resolve()
                if not str(target).startswith(str(WEB_DIR.resolve())):
                    self._send_json(403, {"ok": False, "error": "非法路径访问"})
                    return
                self._send_file(target)
                return

            if path == "/api/info":
                self._send_json(200, {
                    "ok": True,
                    "app": "Mandom-Studio",
                    "version": "1.2.1",
                    "api_version": "1.2",
                    "features": ["csv_preview", "project", "sdk_bundle", "lite_header", "quick_pid"],
                    "port": ACTIVE_PORT,
                    "repo": "https://github.com/joseph44-rm/Mandom-Studio",
                    "compiler": get_compiler_info(),
                    "pyserial_available": HAS_PYSERIAL,
                    "sample_count": len(SAMPLE_METADATA),
                })
                return

            if path == "/api/lite_header":
                hdr_path = STUDIO_DIR.parent / "sdk" / "c" / "mandom_lite.h"
                self._send_json(200, {
                    "ok": True,
                    "filename": "mandom_lite.h",
                    "content": hdr_path.read_text(encoding="utf-8"),
                })
                return

            if path == "/api/snippet_lite":
                hz = max(1, min(65535, int((qs.get("hz") or ["1000"])[0])))
                sec = max(1, min(60, int((qs.get("sec") or ["3"])[0])))
                ch = max(1, min(16, int((qs.get("ch") or ["4"])[0])))
                frames = max(50, min(12000, hz * sec))
                ram_bytes = frames * (4 + 4 * ch + 2) + 32
                hint = (f"极简版静态 RAM ≈ {frames} 帧 × {6 + 4 * ch} B = {ram_bytes} B ({ram_bytes / 1024:.1f} KiB)，"
                        "无快照、无 DMA 状态机；只需复制 1 个 mandom_lite.h。")
                names_list = ["target", "measure", "gyro", "out"][:ch] + [f"ch{i}" for i in range(4, ch)]
                names_c = ", ".join(f'"{n}"' for n in names_list)
                if ch <= 4:
                    params_sig = ", ".join(f"float {n}" for n in names_list)
                    vals_decl = f"    const float v[{ch}] = {{ {', '.join(names_list)} }};\n"
                    push_call = "    g_bb_Push(now_us, v, trig_fault);\n"
                else:
                    # 超过 4 通道直接传数组，杜绝未声明的 ch4..ch15 变量
                    params_sig = f"const float v[{ch}]"
                    vals_decl = ""
                    push_call = "    g_bb_Push(now_us, v, trig_fault);\n"
                code = (
                    "/* 只需把 sdk/c/mandom_lite.h 这一个文件放进工程（不需要添加任何 .c 文件）\n"
                    f" * {hint}\n"
                    " * 比赛 RAM 紧时加编译宏 -DMANDOM_ENABLE=0，静态缓冲区直接变 0 字节。\n"
                    " */\n"
                    '#include "mandom_lite.h"\n\n'
                    f"/* 1) 定义静态黑匣子：名, 通道数, 总帧数({sec}s), 采样频率(Hz) */\n"
                    f"MANDOM_LITE_DEF(g_bb, {ch}, {frames}, {hz});\n\n"
                    "/* 2) 控制环末尾塞一行（trig_fault 非 0 时自动冻结，默认留前 80% + 后 20%） */\n"
                    f"void Control_Loop_Step(uint32_t now_us, {params_sig}, uint16_t trig_fault)\n"
                    "{\n"
                    f"{vals_decl}"
                    f"{push_call}"
                    "}\n\n"
                    "/* 3) 停稳后单向导出（任选一种：CSV 直拖 Studio，或 V2 .mandom 带通道名） */\n"
                    "static int uart_write(const uint8_t *buf, size_t len, void *ctx)\n"
                    "{\n"
                    "    (void)ctx;\n"
                    "    /* 换成你的串口/USB 发送函数，返回 0 表示成功 */\n"
                    "    return (HAL_UART_Transmit(&huart1, (uint8_t *)buf, (uint16_t)len, 100) == HAL_OK) ? 0 : -1;\n"
                    "}\n\n"
                    "void Dump_When_Stopped(void)\n"
                    "{\n"
                    "    if (!g_bb_IsFrozen()) return;\n"
                    f"    static const char *const names[{ch}] = {{ {names_c} }};\n"
                    "    if (g_bb_DumpCSV(uart_write, NULL, names) == 0) {\n"
                    "        g_bb_Reset(); /* 发完清空，准备下一次录制 */\n"
                    "    }\n"
                    "}\n"
                )
                self._send_json(200, {"ok": True, "ram_bytes": ram_bytes, "ram_hint": hint, "code": code})
                return

            if path == "/api/capture/ports":
                info = list_serial_ports()
                self._send_json(200, {"ok": True, **info})
                return

            if path == "/api/capture/status":
                self._send_json(200, {"ok": True, **CAPTURE_MANAGER.get_status()})
                return

            if path == "/api/samples":
                items = []
                for sid, m in SAMPLE_METADATA.items():
                    if not (SAMPLES_DIR / m["filename"]).exists():
                        continue
                    items.append({
                        "id": sid,
                        "title": m["title"],
                        "subtitle": m["subtitle"],
                        "robot_type": m["robot_type"],
                        "filename": m["filename"],
                        "bug_summary": m["bug_summary"],
                    })
                self._send_json(200, {"ok": True, "samples": items})
                return

            if path == "/api/sample":
                sid = (qs.get("id") or ["gimbal_crash"])[0]
                hdr, frms, meta, code = _load_dataset(sid)
                if sid in SAMPLE_METADATA:
                    raw = (SAMPLES_DIR / meta["filename"]).read_bytes()
                    source = dict(filename=meta["filename"], content_b64=base64.b64encode(raw).decode(),
                                  sha256=hashlib.sha256(raw).hexdigest())
                else:
                    source = None
                events = extract_events(frms, hdr.trigger_index if hdr.trigger_reason else -1)
                self._send_json(200, {
                    "ok": True,
                    "sample_id": sid,
                    "source": source,
                    "header": hdr.to_dict(),
                    "meta": meta,
                    "code": code,
                    "events": events,
                    "frames": [f.to_compact_dict() for f in frms],
                })
                return

            if path == "/api/snippet":
                rtype = int((qs.get("type") or ["1"])[0])
                hz = int((qs.get("hz") or ["1000"])[0])
                sec = int((qs.get("sec") or ["5"])[0])
                name = (qs.get("name") or ["步兵云台Yaw-1号车"])[0]
                self._send_json(200, {
                    "ok": True,
                    **_budget(hz, sec),
                    "code": generate_stm32_snippet(rtype, hz, sec, name),
                })
                return

            self._send_json(404, {"ok": False, "error": f"未知接口: {path}"})
        except Exception as exc:
            self._send_json(500, {"ok": False, "error": str(exc)})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            body = self._read_json()

            if path == "/api/cancel":
                self._send_json(200, dict(ok=True, cancelled=analysis_worker.cancel(str(body.get("job_id", "")))))
                return

            if path == "/api/project":
                source, config = body["source"], body["config"]
                raw = base64.b64decode(source["content_b64"], validate=True)
                if hashlib.sha256(raw).hexdigest() != source["sha256"]:
                    raise ValueError("工程内的日志与原始指纹不一致")
                options = source.get("csv_options")
                if body.get("project_hash") is not None and _project_hash(source["sha256"], options, config, source.get("aliases")) != body["project_hash"]:
                    raise ValueError("工程配置已变化，请重新核对代码、参数和通道")
                self._send_json(200, _build_upload_payload(source["filename"], raw, config, options, source.get("aliases")))
                return

            if path == "/api/csv/preview":
                raw = base64.b64decode(body["content_b64"], validate=True)
                self._send_json(200, dict(ok=True, **csv_log.preview(raw)))
                return

            if path == "/api/upload":
                filename = str(body.get("filename", "custom.mandom"))
                b64 = str(body.get("content_b64", ""))
                raw = base64.b64decode(b64)
                self._send_json(200, _build_upload_payload(filename, raw, csv_options=body.get("csv_options"), aliases=body.get("aliases")))
                return

            if path == "/api/capture/start":
                port = str(body.get("port", "")).strip()
                baud = int(body.get("baudrate", 921600))
                auto_save = bool(body.get("auto_save", True))
                st = CAPTURE_MANAGER.start(port=port, baudrate=baud, auto_save=auto_save,
                                           mode=body.get("mode", "mxpt"), hz=int(body.get("hz", 1000)),
                                           channels=int(body.get("channels", 4)), names=body.get("names"))
                self._send_json(200, {"ok": True, **st})
                return

            if path == "/api/capture/stop":
                st = CAPTURE_MANAGER.stop()
                self._send_json(200, {"ok": True, **st})
                return

            if path == "/api/capture/save_pending":
                st = CAPTURE_MANAGER.save_pending()
                self._send_json(200, {"ok": True, **st})
                return

            if path == "/api/capture/open":
                filename = str(body.get("filename", "")).strip()
                if not filename or "/" in filename or "\\" in filename or ".." in filename:
                    self._send_json(400, {"ok": False, "error": "非法文件名"})
                    return
                cap_root = CAPTURE_MANAGER.captures_dir.resolve()
                target = (cap_root / filename).resolve()
                csv = filename.startswith("vofa_") and filename.endswith(".csv")
                if (target.parent != cap_root or not target.is_file() or
                        not (csv or filename.endswith(".mandom"))):
                    self._send_json(404, {"ok": False, "error": f"文件不存在: {filename}"})
                    return
                raw = target.read_bytes()
                opts = dict(header=True, time=0, unit="us") if csv else None
                self._send_json(200, _build_upload_payload(filename, raw, csv_options=opts))
                return

            if path in ("/api/simulate", "/api/verify_replay", "/api/sweep"):
                sid = str(body.get("sample_id", "gimbal_crash"))
                hdr, frms, meta, default_code = _load_dataset(sid)
                mode = str(body.get("mode", "closed_loop"))
                if mode == "conditional_residual":
                    mode = "closed_loop"
                if path != "/api/verify_replay" and (mode not in ("shadow", "closed_loop", "independent_rollout")
                        or (mode == "shadow" and path == "/api/sweep")):
                    self._send_json(422, {"ok": False, "error": "未知推演模式或开环不支持扫描"})
                    return
                missing = missing_inputs(frms)
                bound = meta.get("binding_verified", sid in SAMPLE_METADATA)
                numeric_only = (path == "/api/verify_replay" and body.get("confirm_numeric_only") is True
                                and isinstance(body.get("code"), str) and body["code"].strip()
                                and isinstance(body.get("params"), dict) and bool(body["params"]))
                project = meta.get("project")
                if project and path != "/api/verify_replay" and not meta.get("baseline_passed"):
                    self._send_json(422, dict(ok=False, error="请先用当前工程基线通过自检"))
                    return
                if missing or not (bound or numeric_only or project):
                    reason = "缺少或无法唯一确定通道 " + "、".join(missing) if missing else "未绑定算法及参数基线"
                    self._send_json(422, {"ok": False, "error": reason + "，仅可查看原始波形"})
                    return

                source = str(body.get("code") or default_code)
                params = body.get("params") or meta["buggy_params"]
                options = dict(frames=frms, sample_rate_hz=hdr.sample_rate_hz, robot_type=hdr.robot_type,
                               checkpoints=hdr.checkpoints, initial_checkpoint=body.get("initial_checkpoint"),
                               use_checkpoint=bool(body.get("use_checkpoint", True)),
                               scope=str(body.get("scope", "select_in_log")))
                if path != "/api/verify_replay":
                    options.update(mode=mode, initial_plant_state=body.get("initial_plant_state"),
                                   fork_index=int(body.get("fork_index", meta["recommended_fork"])))
                if path == "/api/sweep":
                    ranges = meta["sweep_ranges"]
                    options.update(base_params=params,
                                   kp_values=list(map(float, body.get("kp_values") or ranges["kp"])),
                                   kd_values=list(map(float, body.get("kd_values") or ranges["kd"])))
                else:
                    options.update(params=params, provenance=_make_provenance(
                        sid, hdr, frms, meta, default_code, source, params))
                if path == "/api/verify_replay":
                    options.update(start_index=int(body.get("start_index", 0)), end_index=body.get("end_index"))
                response = analysis_worker.run_job(str(body.get("job_id") or ""), path[5:], source, options)
                if project and path == "/api/verify_replay":
                    report = response["report"]
                    baseline = source == default_code and params == project["params"]
                    if baseline:
                        enough = report["end_index"] - report["start_index"] >= 5
                        meta["baseline_passed"] = (enough and report["level"] == "pass"
                                                   and report["first_divergence"] is None)
                        if not enough:
                            report.update(level="warn", verdict="用于工程自检的区间至少需要 5 帧")
                    report.update(evidence_kind="user_project", baseline_identity_verified=False,
                                  baseline_passed=bool(meta.get("baseline_passed")))
                self._send_json(200, response)
                return

            if path == "/api/sdk":
                v2 = body.get("mode") == "v2"
                hz, sec, name = int(body["hz"]), int(body["sec"]), str(body["name"])
                channels = body.get("channels", [])
                if v2 and (not isinstance(channels, list) or not 1 <= len(channels) <= 32
                           or not all(isinstance(ch, dict) for ch in channels)):
                    raise ValueError("请配置 1 到 32 个通道")
                budget = _budget(hz, sec, len(channels) if v2 else None)
                if v2:
                    code = generate_v2_snippet(channels, hz, sec, name, require_state=True)
                else:
                    code = generate_stm32_snippet(int(body["type"]), hz, sec, name, require_state=True)
                raw = sdk_bundle.build(code, v2, budget, _dedupe_channel_names(channels) if v2 else [])
                self._send_json(200, {"ok": True, "zip": base64.b64encode(raw).decode()})
                return

            if path == "/api/wrap_formula":
                action = str(body.get("action", "wrap"))
                if action == "simple_template":
                    self._send_json(200, {"ok": True, "code": algo_wrap.SIMPLE_PID_FORMULA})
                elif action == "standard_template":
                    self._send_json(200, {"ok": True, "code": algo_wrap.STANDARD_C_TEMPLATE})
                else:
                    wrapped = algo_wrap.wrap_formula_to_c(str(body.get("formula", "")))
                    self._send_json(200, {"ok": True, "code": wrapped})
                return

            if path == "/api/quick_pid":
                sid = str(body.get("sample_id", ""))
                hdr, frms, _meta, _code = _load_dataset(sid)
                mapping = body.get("mapping") or {}
                pid_mode = str(body.get("pid_mode", "position"))
                if pid_mode not in ("position", "velocity"):
                    pid_mode = "position"
                start_idx = int(body.get("start_index", 0))
                end_raw = body.get("end_index")
                end_idx = int(end_raw) if end_raw is not None else None
                if body.get("action") == "estimate":
                    est = quick_pid.estimate_pid_gains(frms, hdr.sample_rate_hz, mapping, pid_mode, start_idx, end_idx)
                    self._send_json(200, {"ok": True, "estimate": est})
                else:
                    res = quick_pid.run_quick_pid(
                        frms, hdr.sample_rate_hz, mapping, body.get("params") or {}, pid_mode, start_idx, end_idx
                    )
                    self._send_json(200, {"ok": True, "result": res})
                return

            if path == "/api/snippet_v2":
                channels = body.get("channels") or []
                hz = int(body.get("hz", 500))
                sec = int(body.get("sec", 5))
                name = str(body.get("name", "自定义机构黑匣子"))
                code = generate_v2_snippet(channels, hz, sec, name)
                self._send_json(200, {
                    "ok": True,
                    **_budget(hz, sec, len(channels)),
                    "code": code,
                })
                return

            self._send_json(404, {"ok": False, "error": f"未知 POST 接口: {path}"})
        except Exception as exc:
            self._send_json(400, {
                "ok": False,
                "error": str(exc),
                "trace": traceback.format_exc(limit=2),
            })


def create_server(host: str = "127.0.0.1", port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    global ACTIVE_PORT
    if get_compiler_info()["available"]:
        ensure_all_samples()
    srv = ThreadingHTTPServer((host, port), MandomHandler)
    ACTIVE_PORT = srv.server_address[1]
    return srv


def main() -> None:
    requested_port = None
    no_browser = "--no-browser" in sys.argv
    app_mode = "--browser-tab" not in sys.argv
    for arg in sys.argv[1:]:
        if arg.isdigit():
            requested_port = int(arg)

    port = requested_port if requested_port is not None else pick_free_port(DEFAULT_PORT, 30)
    srv = create_server("127.0.0.1", port)
    actual_port = srv.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/"
    cc = get_compiler_info()
    print("=" * 64)
    print("  Mandom-Studio 独立应用服务已启动")
    print(f"  专属地址: {url}  (已避开常见仿真端口 8765)")
    print(f"  窗口模式: {'独立桌面应用窗口 (--app)' if app_mode else '默认浏览器标签页'}")
    print(f"  C 热编译器: {cc['version']}")
    print("  按 Ctrl+C 安全退出应用")
    print("=" * 64)
    if not no_browser:
        launch_ui(url, app_mode=app_mode)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[Mandom-Studio] 应用已安全退出。")
    finally:
        CAPTURE_MANAGER.stop()
        srv.server_close()


if __name__ == "__main__":
    main()
