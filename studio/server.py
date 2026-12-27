"""Mandom-Studio 独立桌面应用本地后端服务（专属端口 19660，避免与 8765 等仿真冲突）。"""

from __future__ import annotations

import base64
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
from compiler_sandbox import compile_c_algo, get_compiler_info
from demo_generator import (
    SAMPLE_METADATA,
    SAMPLES_DIR,
    ensure_all_samples,
    get_sample_code,
)
from sim_engine import check_replay_consistency, simulate_counterfactual, sweep_parameters

WEB_DIR = STUDIO_DIR / "web"
DEFAULT_PORT = 19660
ACTIVE_PORT = DEFAULT_PORT

# 内存缓存已上传的自定义 .mandom 黑匣子
UPLOAD_CACHE: Dict[str, Tuple[MandomHeader, List[MandomFrame], Dict[str, Any]]] = {}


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


def generate_stm32_snippet(robot_type: int, sample_rate_hz: int, window_sec: int, scene_name: str) -> str:
    """根据用户选择的车型与主控参数，生成可直接粘贴进 STM32 工程的 C99 接入代码。"""
    total_frames = max(200, min(10000, sample_rate_hz * window_sec))
    post_frames = max(50, total_frames // 5)
    ram_kb = round((total_frames * 96) / 1024.0, 1)
    type_enum = {
        1: "MANDOM_ROBOT_GIMBAL_1AXIS",
        2: "MANDOM_ROBOT_CHASSIS_POWER",
        3: "MANDOM_ROBOT_JOINT_MIT",
    }.get(robot_type, "MANDOM_ROBOT_GENERIC")
    trig_cond = {
        1: "if (fabsf(frm.rate) > 320.0f) {\n        frm.fault_flags |= MANDOM_FAULT_OSC_DETECTED;\n        if (trig_reason == MANDOM_TRIG_NONE) trig_reason = MANDOM_TRIG_GYRO_SPIKE;\n    }\n    if (abs(frm.motor_current) >= 16000) {\n        frm.fault_flags |= MANDOM_FAULT_OVERCURRENT;\n        if (trig_reason == MANDOM_TRIG_NONE) trig_reason = MANDOM_TRIG_OVERCURRENT;\n    }",
        2: "if (frm.ref_buffer_energy < 15.0f) {\n        frm.fault_flags |= MANDOM_FAULT_BUFFER_LOW;\n        if (trig_reason == MANDOM_TRIG_NONE) trig_reason = MANDOM_TRIG_POWER_BUFFER;\n    }\n    if ((frm.power_24v_mask & 0x02u) == 0u) {\n        frm.fault_flags |= MANDOM_FAULT_24V_OFF;\n        if (trig_reason == MANDOM_TRIG_NONE) trig_reason = MANDOM_TRIG_POWER_CUTOFF;\n    }",
        3: "if (fabsf(frm.rate) > 12.0f) {\n        frm.fault_flags |= MANDOM_FAULT_OSC_DETECTED;\n        if (trig_reason == MANDOM_TRIG_NONE) trig_reason = MANDOM_TRIG_GYRO_SPIKE;\n    }",
    }.get(robot_type, "if (abs(frm.motor_current) >= 15000) {\n        frm.fault_flags |= MANDOM_FAULT_OVERCURRENT;\n        if (trig_reason == MANDOM_TRIG_NONE) trig_reason = MANDOM_TRIG_OVERCURRENT;\n    }")

    ram_warning = ""
    if ram_kb > 100.0:
        ram_warning = " * ⚠️ 注意：超过 100KB，STM32F407（C板）可能 RAM 不足！F407 建议改用 250Hz×2s，或定义 MANDOM_ENABLE=0 正式赛关闭。\n"
    return f"""/* 自动生成：Mandom-Studio STM32 黑匣子接入代码
 * 预计静态 RAM 占用：{ram_kb} KB（{sample_rate_hz}Hz × {window_sec}s = {total_frames} 帧，单帧 96B）
{ram_warning} * 安全规范：
 *   1. g_mandom_buf 必须为 static 全局数组（禁止放函数栈内，防止爆栈 HardFault）；
 *   2. 严禁在 1kHz 控制任务内调用 Mandom_ExportStream()，请在停稳后的低优先级任务中异步导出。
 */
#include "mandom_blackbox.h"
#include <math.h>
#include <stdlib.h>

static MandomFrame_t g_mandom_buf[{total_frames}];
static MandomBlackbox_t g_blackbox;

void Mandom_UserInit(void)
{{
    Mandom_Init(&g_blackbox,
                g_mandom_buf,
                {total_frames}u,
                {post_frames}u,          /* 异常后补录 {round(post_frames / sample_rate_hz, 2)}s */
                {sample_rate_hz}u,
                {type_enum},
                "{scene_name}");
}}

void Mandom_UserTick(void)
{{
    MandomFrame_t frm = {{0}};
    frm.timestamp_us      = DWT_GetMicros();
    frm.target            = ctrl.target;
    frm.measure           = ctrl.measure;
    frm.rate              = ctrl.rate;
    frm.cmd_out           = ctrl.cmd_out;
    frm.p_term            = ctrl.p_term;
    frm.i_term            = ctrl.i_term;
    frm.d_term            = ctrl.d_term;
    frm.motor_raw_angle   = motor.ecd;
    frm.motor_rpm         = motor.speed_rpm;
    frm.motor_current     = motor.given_current;
    frm.ref_power_limit   = referee.robot_status.chassis_power_limit;
    frm.ref_power_actual  = referee.power_heat.chassis_power;
    frm.ref_buffer_energy = referee.power_heat.chassis_power_buffer;
    frm.vision_target     = vision.target;
    frm.vision_age_ms     = vision.age_ms;
    frm.vision_valid      = vision.valid;
    frm.power_24v_mask    = referee.power_24v_mask;

    /* 异常标志全部保留，首次触发原因通过原子接口 Mandom_PushAndTrigger 写入后精确触发 */
    MandomTriggerReason_t trig_reason = MANDOM_TRIG_NONE;
    {trig_cond}

    Mandom_PushAndTrigger(&g_blackbox, &frm, frm.fault_flags, trig_reason);
}}
"""


def generate_v2_snippet(channels: List[Dict[str, Any]], sample_rate_hz: int, window_sec: int, scene_name: str) -> str:
    """生成 Mandom V2.0 自描述自定义通道 C99 接入代码（支持 Robocon / 机械臂 / 无人机等任意场景）。"""
    clean_chs = channels[:32] or [
        {"name": "target", "unit": "deg", "role": 1},
        {"name": "measure", "unit": "deg", "role": 2},
        {"name": "output", "unit": "raw", "role": 4},
    ]
    ch_count = len(clean_chs)
    frame_bytes = 4 + ch_count * 4 + 2
    total_frames = max(100, min(12000, sample_rate_hz * window_sec))
    post_frames = max(20, total_frames // 5)
    ram_kb = round((total_frames * frame_bytes) / 1024.0, 1)
    v1_kb = round((total_frames * 96) / 1024.0, 1)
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
    ch_lines = []
    val_lines = []
    for idx, ch in enumerate(clean_chs):
        cname = str(ch.get("name", f"ch_{idx}"))[:15]
        cunit = str(ch.get("unit", ""))[:7]
        crole = role_enum_map.get(int(ch.get("role", 0)), "MANDOM_ROLE_GENERIC")
        ch_lines.append(f'    MandomSchema_MakeChannel("{cname}", "{cunit}", {crole}, {idx % 8}),')
        val_lines.append(f'    vals[{idx}] = /* TODO: 填入 {cname} ({cunit}) */;')

    warn = ""
    if ram_kb > 100.0:
        warn = " * ⚠️ 注意：超过 100KB，STM32F407 建议降采样或缩短窗口。\n"

    return (
        f"/* 自动生成：Mandom V2.0 自描述自定义通道接入代码\n"
        f" * 单帧仅 {frame_bytes} 字节（{ch_count} 通道，相比 V1.0 固定 96B {'节省' if saved_pct >= 0 else '增加'} {abs(saved_pct)}% RAM）\n"
        f" * 预计静态 RAM 占用：{ram_kb} KB（V1.0 同窗口需 {v1_kb} KB）\n"
        f"{warn}"
        f" * 安全提示：请保持 static 全局数组，勿在 1kHz 控制环内调用 ExportStream。\n"
        f" */\n"
        f'#include "mandom_schema.h"\n\n'
        f"static const MandomChannelDesc_t g_channels[{ch_count}] = {{\n"
        + "\n".join(ch_lines) + "\n};\n\n"
        f"static uint8_t g_mandom_v2_buf[{total_frames}u * MANDOM_V2_SAMPLE_BYTES({ch_count}u)];\n"
        f"static MandomSchemaBox_t g_schema_box;\n\n"
        f"void Mandom_V2_UserInit(void)\n{{\n"
        f"    MandomSchema_Init(&g_schema_box,\n"
        f"                      g_channels,\n"
        f"                      {ch_count}u,\n"
        f"                      g_mandom_v2_buf,\n"
        f"                      sizeof(g_mandom_v2_buf),\n"
        f"                      {total_frames}u,\n"
        f"                      {post_frames}u,\n"
        f"                      {sample_rate_hz}u,\n"
        f"                      MANDOM_ROBOT_GENERIC,\n"
        f'                      "{scene_name}");\n'
        f"}}\n\n"
        f"void Mandom_V2_UserTick(void)\n{{\n"
        f"    float vals[{ch_count}];\n"
        + "\n".join(val_lines) + "\n"
        f"    uint16_t fault = 0u;\n"
        f"    MandomTriggerReason_t trig_reason = MANDOM_TRIG_NONE;\n"
        f"    /* TODO: 并发故障按位 | 置入 fault，首次异常写入 trig_reason */\n"
        f"    MandomSchema_PushAndTrigger(&g_schema_box, DWT_GetMicros(), vals, fault, trig_reason);\n"
        f"}}\n"
    )


def _load_dataset(sample_id: str) -> Tuple[MandomHeader, List[MandomFrame], Dict[str, Any], str]:
    if sample_id in UPLOAD_CACHE:
        hdr, frms, meta = UPLOAD_CACHE[sample_id]
        fallback_id = "chassis_power" if hdr.robot_type == 2 else ("dm4310_mit" if hdr.robot_type == 3 else "gimbal_crash")
        return hdr, frms, meta, get_sample_code(fallback_id)

    if sample_id not in SAMPLE_METADATA:
        raise FileNotFoundError(f"未找到指定样本: {sample_id}")
    meta = SAMPLE_METADATA[sample_id]
    path = SAMPLES_DIR / meta["filename"]
    if not path.exists():
        ensure_all_samples()
    hdr, frms = load_mandom_file(path)
    return hdr, frms, meta, get_sample_code(sample_id)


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
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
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
                    "version": "1.1.0",
                    "port": ACTIVE_PORT,
                    "repo": "https://github.com/joseph44-rm/Mandom-Studio",
                    "compiler": get_compiler_info(),
                    "sample_count": len(SAMPLE_METADATA),
                })
                return

            if path == "/api/samples":
                items = []
                for sid, m in SAMPLE_METADATA.items():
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
                events = extract_events(frms, hdr.trigger_index)
                self._send_json(200, {
                    "ok": True,
                    "sample_id": sid,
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

            if path == "/api/upload":
                filename = str(body.get("filename", "custom.mandom"))
                b64 = str(body.get("content_b64", ""))
                raw = base64.b64decode(b64)
                hdr, frms = decode_mandom(raw)
                uid = f"upload_{uuid.uuid4().hex[:8]}"
                rec_fork = max(10, min(len(frms) - 2, hdr.trigger_index - int(hdr.sample_rate_hz * 0.5)))
                fallback_id = "chassis_power" if hdr.robot_type == 2 else ("dm4310_mit" if hdr.robot_type == 3 else "gimbal_crash")
                base_meta = SAMPLE_METADATA[fallback_id]
                meta = {
                    "id": uid,
                    "filename": filename,
                    "title": f"已导入: {hdr.scene_name or filename}",
                    "subtitle": f"{hdr.sample_rate_hz}Hz · {len(frms)} 帧 · CRC16 校验通过",
                    "robot_type": hdr.robot_type,
                    "recommended_fork": rec_fork,
                    "algo_file": base_meta["algo_file"],
                    "bug_summary": "自定义导入的真机黑匣子文件。可拖动时间轴查看异常红点，并修改右侧 C 控制代码进行时间倒流推演。",
                    "fix_summary": base_meta["fix_summary"],
                    "param_schema": base_meta["param_schema"],
                    "buggy_params": base_meta["buggy_params"],
                    "fixed_params": base_meta["fixed_params"],
                    "sweep_ranges": base_meta["sweep_ranges"],
                }
                UPLOAD_CACHE[uid] = (hdr, frms, meta)
                events = extract_events(frms, hdr.trigger_index)
                self._send_json(200, {
                    "ok": True,
                    "sample_id": uid,
                    "header": hdr.to_dict(),
                    "meta": meta,
                    "code": get_sample_code(fallback_id),
                    "events": events,
                    "frames": [f.to_compact_dict() for f in frms],
                })
                return

            if path == "/api/simulate":
                sid = str(body.get("sample_id", "gimbal_crash"))
                hdr, frms, meta, default_code = _load_dataset(sid)
                source_code = str(body.get("code") or default_code)
                params = body.get("params") or meta["buggy_params"]
                fork_index = int(body.get("fork_index", meta["recommended_fork"]))
                mode = str(body.get("mode", "closed_loop"))
                use_checkpoint = bool(body.get("use_checkpoint", True))
                initial_checkpoint = body.get("initial_checkpoint")
                scope = str(body.get("scope", "select_in_log"))
                if mode not in ("shadow", "closed_loop"):
                    mode = "closed_loop"

                algo = compile_c_algo(source_code)
                result = simulate_counterfactual(
                    frames=frms,
                    sample_rate_hz=hdr.sample_rate_hz,
                    robot_type=hdr.robot_type,
                    algo=algo,
                    params=params,
                    fork_index=fork_index,
                    mode=mode,
                    checkpoints=hdr.checkpoints,
                    initial_checkpoint=initial_checkpoint,
                    use_checkpoint=use_checkpoint,
                    scope=scope,
                )
                self._send_json(200, {"ok": True, "result": result})
                return

            if path == "/api/verify_replay":
                sid = str(body.get("sample_id", "gimbal_crash"))
                hdr, frms, meta, default_code = _load_dataset(sid)
                source_code = str(body.get("code") or default_code)
                params = body.get("params") or meta["buggy_params"]
                start_index = int(body.get("start_index", 0))
                end_index_raw = body.get("end_index")
                end_index = int(end_index_raw) if end_index_raw is not None else None
                use_checkpoint = bool(body.get("use_checkpoint", True))
                initial_checkpoint = body.get("initial_checkpoint")
                scope = str(body.get("scope", "select_in_log"))

                algo = compile_c_algo(source_code)
                report = check_replay_consistency(
                    frames=frms,
                    sample_rate_hz=hdr.sample_rate_hz,
                    robot_type=hdr.robot_type,
                    algo=algo,
                    params=params,
                    start_index=start_index,
                    end_index=end_index,
                    checkpoints=hdr.checkpoints,
                    initial_checkpoint=initial_checkpoint,
                    use_checkpoint=use_checkpoint,
                    scope=scope,
                )
                self._send_json(200, {"ok": True, "report": report})
                return

            if path == "/api/sweep":
                sid = str(body.get("sample_id", "gimbal_crash"))
                hdr, frms, meta, default_code = _load_dataset(sid)
                source_code = str(body.get("code") or default_code)
                params = body.get("params") or meta["fixed_params"]
                fork_index = int(body.get("fork_index", meta["recommended_fork"]))
                use_checkpoint = bool(body.get("use_checkpoint", True))
                initial_checkpoint = body.get("initial_checkpoint")
                scope = str(body.get("scope", "select_in_log"))
                ranges = meta["sweep_ranges"]
                kp_vals = body.get("kp_values") or ranges["kp"]
                kd_vals = body.get("kd_values") or ranges["kd"]

                algo = compile_c_algo(source_code)
                ranking = sweep_parameters(
                    frames=frms,
                    sample_rate_hz=hdr.sample_rate_hz,
                    robot_type=hdr.robot_type,
                    algo=algo,
                    base_params=params,
                    fork_index=fork_index,
                    kp_values=[float(x) for x in kp_vals],
                    kd_values=[float(x) for x in kd_vals],
                    checkpoints=hdr.checkpoints,
                    initial_checkpoint=initial_checkpoint,
                    use_checkpoint=use_checkpoint,
                    scope=scope,
                )
                self._send_json(200, {"ok": True, "ranking": ranking})
                return

            if path == "/api/snippet_v2":
                channels = body.get("channels") or []
                hz = int(body.get("hz", 500))
                sec = int(body.get("sec", 5))
                name = str(body.get("name", "自定义机构黑匣子"))
                code = generate_v2_snippet(channels, hz, sec, name)
                frame_bytes = 4 + max(1, min(32, len(channels))) * 4 + 2
                self._send_json(200, {
                    "ok": True,
                    "frame_bytes": frame_bytes,
                    "ram_kb": round((hz * sec * frame_bytes) / 1024.0, 1),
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
        srv.server_close()


if __name__ == "__main__":
    main()
