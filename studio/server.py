"""Mandom-Studio 本地工作台 HTTP 后端服务（零第三方依赖，仅使用 Python 标准库）。"""

from __future__ import annotations

import base64
import json
import mimetypes
import sys
import traceback
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, Any, Tuple, List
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
from sim_engine import simulate_counterfactual, sweep_parameters

WEB_DIR = STUDIO_DIR / "web"

# 内存缓存已上传的自定义 .mandom 黑匣子
UPLOAD_CACHE: Dict[str, Tuple[MandomHeader, List[MandomFrame], Dict[str, Any]]] = {}


def _load_dataset(sample_id: str) -> Tuple[MandomHeader, List[MandomFrame], Dict[str, Any], str]:
    if sample_id in UPLOAD_CACHE:
        hdr, frms, meta = UPLOAD_CACHE[sample_id]
        code = get_sample_code("gimbal_crash")
        if hdr.robot_type == 2:
            code = get_sample_code("chassis_power")
        elif hdr.robot_type == 3:
            code = get_sample_code("dm4310_mit")
        return hdr, frms, meta, code

    if sample_id not in SAMPLE_METADATA:
        raise FileNotFoundError(f"未找到指定样本: {sample_id}")
    meta = SAMPLE_METADATA[sample_id]
    path = SAMPLES_DIR / meta["filename"]
    if not path.exists():
        ensure_all_samples()
    hdr, frms = load_mandom_file(path)
    return hdr, frms, meta, get_sample_code(sample_id)


class MandomHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:
        # 保持终端输出清爽，仅在异常或重要事件时打印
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
            if path == "/" or path == "/index.html":
                self._send_file(WEB_DIR / "index.html")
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
                    "version": "1.0.0",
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
                )
                self._send_json(200, {"ok": True, "result": result})
                return

            if path == "/api/sweep":
                sid = str(body.get("sample_id", "gimbal_crash"))
                hdr, frms, meta, default_code = _load_dataset(sid)
                source_code = str(body.get("code") or default_code)
                params = body.get("params") or meta["fixed_params"]
                fork_index = int(body.get("fork_index", meta["recommended_fork"]))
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
                )
                self._send_json(200, {"ok": True, "ranking": ranking})
                return

            self._send_json(404, {"ok": False, "error": f"未知 POST 接口: {path}"})
        except Exception as exc:
            self._send_json(400, {
                "ok": False,
                "error": str(exc),
                "trace": traceback.format_exc(limit=2),
            })


def create_server(host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    ensure_all_samples()
    return ThreadingHTTPServer((host, port), MandomHandler)


def main() -> None:
    port = 8765
    if len(sys.argv) > 1:
        try:
            port = int(sys.argv[1])
        except ValueError:
            pass
    no_browser = "--no-browser" in sys.argv
    srv = create_server("127.0.0.1", port)
    url = f"http://127.0.0.1:{port}"
    cc = get_compiler_info()
    print("=" * 60)
    print("  Mandom-Studio | 物理世界的 6 秒 Ctrl+Z 时空调试工作台")
    print(f"  工作台地址: {url}")
    print(f"  C 热编译器: {cc['version']} ({cc['path'] or '未找到'})")
    print("  按 Ctrl+C 停止服务")
    print("=" * 60)
    if not no_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[Mandom-Studio] 已安全停止。")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
