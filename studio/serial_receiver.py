"""Mandom-Studio 串口 / USB CDC 可靠收包管理器（复⽤ reliable_rx.py 的 MXPT 协议状态机）。

设计原则：
1. pyserial 为可选依赖：未安装时不影响 Mandom-Studio 主工作台离线使用；
2. 收包线程自动执行拆包/粘包解析、单包 CRC16 校验、缺包 NACK 重传、整包 CRC16 + MCKP 校验；
3. 校验全部通过后自动落盘至 samples/captures/ 并回传整包完成 ACK(0xFFFF)，车端随后才可安全 Reset；
4. 同时支持作为独立命令行工具运行：python studio/serial_receiver.py --port COM5 --baud 921600。
"""

from __future__ import annotations

import argparse
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional

from reliable_rx import ReliableStreamReceiver, StreamDeframer

ROOT_DIR = Path(__file__).resolve().parent.parent
CAPTURES_DIR = ROOT_DIR / "samples" / "captures"

try:
    import serial  # type: ignore
    import serial.tools.list_ports  # type: ignore
    HAS_PYSERIAL = True
except ImportError:
    serial = None  # type: ignore
    HAS_PYSERIAL = False


def list_serial_ports() -> Dict[str, Any]:
    """枚举当前系统可用串口（未安装 pyserial 时优雅降级）。"""
    if not HAS_PYSERIAL:
        return {
            "pyserial_available": False,
            "ports": [],
            "hint": "未检测到 pyserial，如需直连 USB/串口收包请先执行：pip install pyserial",
        }
    ports = []
    for p in serial.tools.list_ports.comports():
        ports.append({
            "device": str(p.device),
            "description": str(p.description or p.device),
            "hwid": str(p.hwid or ""),
        })
    ports.sort(key=lambda x: x["device"])
    return {
        "pyserial_available": True,
        "ports": ports,
        "hint": "" if ports else "未检测到可用串口设备，请确认 USB 数据线已连接并安装驱动。",
    }


def list_capture_files(captures_dir: Path = CAPTURES_DIR) -> List[Dict[str, Any]]:
    """列出已落盘保存的 .mandom 文件（按修改时间倒序）。"""
    if not captures_dir.exists():
        return []
    items: List[Dict[str, Any]] = []
    for fp in captures_dir.glob("*.mandom"):
        if not fp.is_file():
            continue
        st = fp.stat()
        items.append({
            "filename": fp.name,
            "size_bytes": int(st.st_size),
            "size_kb": round(st.st_size / 1024.0, 2),
            "mtime_str": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            "mtime": float(st.st_mtime),
        })
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return items


class SerialCaptureManager:
    """线程安全的后台串口/USB 黑匣子接收管理器。"""

    def __init__(
        self,
        captures_dir: Path = CAPTURES_DIR,
        serial_factory: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.captures_dir = Path(captures_dir)
        self._serial_factory = serial_factory
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._ser: Any = None
        self._logs: Deque[str] = deque(maxlen=60)
        self._state: Dict[str, Any] = {
            "running": False,
            "connected": False,
            "status": "idle",  # idle | listening | receiving | completed | error
            "port": "",
            "baudrate": 921600,
            "auto_save": True,
            "session_id": None,
            "received_packets": 0,
            "total_packets": 0,
            "progress_pct": 0.0,
            "bytes_rx": 0,
            "nack_count": 0,
            "completed_count": 0,
            "latest_file": "",
            "latest_seq_id": 0,
            "last_error": "",
        }

    def _log(self, msg: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        with self._lock:
            self._logs.append(f"[{stamp}] {msg}")

    def _update(self, **kwargs: Any) -> None:
        with self._lock:
            self._state.update(kwargs)

    def _save_mandom(self, data: bytes, session_id: int) -> Path:
        self.captures_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        base = f"mandom_{ts}_s{session_id}"
        target = self.captures_dir / f"{base}.mandom"
        idx = 1
        while target.exists():
            target = self.captures_dir / f"{base}_{idx}.mandom"
            idx += 1
        target.write_bytes(data)
        return target

    def start(self, port: str, baudrate: int = 921600, auto_save: bool = True) -> Dict[str, Any]:
        port = str(port or "").strip()
        if not port:
            raise ValueError("请先选择要监听的 COM / 串口设备")
        baud = max(1200, int(baudrate or 921600))

        if self._serial_factory is None and not HAS_PYSERIAL:
            raise RuntimeError("未安装 pyserial，请先执行：pip install pyserial")

        self.stop()

        factory = self._serial_factory or (lambda p, b: serial.Serial(p, b, timeout=0.1, write_timeout=0.5))
        try:
            ser = factory(port, baud)
        except Exception as exc:
            self._update(
                running=False,
                connected=False,
                status="error",
                port=port,
                baudrate=baud,
                last_error=f"打开串口失败: {exc}",
            )
            self._log(f"打开串口 {port} @ {baud} 失败：{exc}")
            raise

        self._stop_evt.clear()
        with self._lock:
            self._ser = ser
            self._state.update({
                "running": True,
                "connected": True,
                "status": "listening",
                "port": port,
                "baudrate": baud,
                "auto_save": bool(auto_save),
                "session_id": None,
                "received_packets": 0,
                "total_packets": 0,
                "progress_pct": 0.0,
                "bytes_rx": 0,
                "nack_count": 0,
                "last_error": "",
            })
        self._log(f"已打开 {port} @ {baud}，等待车端发送 MXPT 黑匣子分包...")

        t = threading.Thread(target=self._rx_loop, args=(ser, bool(auto_save)), daemon=True)
        self._thread = t
        t.start()
        return self.get_status()

    def stop(self) -> Dict[str, Any]:
        self._stop_evt.set()
        with self._lock:
            ser = self._ser
            self._ser = None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass
        t = self._thread
        self._thread = None
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)
        with self._lock:
            was_running = self._state["running"]
            self._state["running"] = False
            self._state["connected"] = False
            if self._state["status"] in ("listening", "receiving"):
                self._state["status"] = "idle"
        if was_running:
            self._log("已停止监听串口")
        return self.get_status()

    def _rx_loop(self, ser: Any, auto_save: bool) -> None:
        deframer = StreamDeframer()
        rx = ReliableStreamReceiver()
        try:
            while not self._stop_evt.is_set():
                try:
                    in_wait = getattr(ser, "in_waiting", 0) or 0
                    read_size = max(1, min(4096, int(in_wait))) if in_wait > 0 else 256
                    chunk = ser.read(read_size)
                except Exception as exc:
                    if self._stop_evt.is_set():
                        break
                    self._update(
                        running=False,
                        connected=False,
                        status="error",
                        last_error=f"读取串口异常: {exc}",
                    )
                    self._log(f"读取串口异常，监听已停止：{exc}")
                    break

                if not chunk:
                    time.sleep(0.01)
                    continue

                with self._lock:
                    self._state["bytes_rx"] += len(chunk)

                for pkt in deframer.feed(bytes(chunk)):
                    res = rx.feed_packet(pkt)
                    if res.reply_packet:
                        try:
                            ser.write(res.reply_packet)
                        except Exception as wexc:
                            self._log(f"回传 ACK/NACK 失败：{wexc}")

                    if res.error:
                        with self._lock:
                            self._state["nack_count"] += 1
                            self._state["last_error"] = res.error
                        self._log(f"校验/重传：{res.error}")

                    total = res.total_packets or 0
                    recvd = res.received_packets or 0
                    pct = round((recvd / total) * 100.0, 1) if total > 0 else 0.0

                    if res.completed and res.mandom_bytes is not None:
                        saved_name = ""
                        if auto_save:
                            fp = self._save_mandom(res.mandom_bytes, res.session_id)
                            saved_name = fp.name
                        with self._lock:
                            self._state["status"] = "completed"
                            self._state["session_id"] = res.session_id
                            self._state["received_packets"] = total
                            self._state["total_packets"] = total
                            self._state["progress_pct"] = 100.0
                            self._state["completed_count"] += 1
                            self._state["latest_seq_id"] += 1
                            self._state["last_error"] = ""
                            if saved_name:
                                self._state["latest_file"] = saved_name
                        self._log(
                            f"✅ 会话 #{res.session_id} 接收完成（{len(res.mandom_bytes)} B，已回传 ACK(0xFFFF)）"
                            + (f"，已保存：{saved_name}" if saved_name else "")
                        )
                        rx.reset()
                    elif total > 0:
                        self._update(
                            status="receiving",
                            session_id=res.session_id,
                            received_packets=recvd,
                            total_packets=total,
                            progress_pct=pct,
                        )
        finally:
            try:
                ser.close()
            except Exception:
                pass
            with self._lock:
                if self._ser is ser:
                    self._ser = None
                self._state["running"] = False
                self._state["connected"] = False
                if self._state["status"] in ("listening", "receiving"):
                    self._state["status"] = "idle"

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            snap = dict(self._state)
            snap["logs"] = list(self._logs)
        snap["pyserial_available"] = HAS_PYSERIAL
        snap["captures_dir"] = str(self.captures_dir)
        snap["files"] = list_capture_files(self.captures_dir)
        return snap


def _cli_main() -> None:
    parser = argparse.ArgumentParser(description="Mandom-Studio 串口/USB 黑匣子可靠接收工具")
    parser.add_argument("--list", action="store_true", help="列出可用串口")
    parser.add_argument("--port", type=str, help="串口设备名，如 COM5 或 /dev/ttyACM0")
    parser.add_argument("--baud", type=int, default=921600, help="波特率（默认 921600）")
    args = parser.parse_args()

    if args.list or not args.port:
        info = list_serial_ports()
        print("pyserial 可用:", info["pyserial_available"])
        if info["hint"]:
            print(info["hint"])
        for p in info["ports"]:
            print(f"  {p['device']}  -  {p['description']}")
        if not args.port:
            return

    mgr = SerialCaptureManager()
    mgr.start(args.port, args.baud, auto_save=True)
    last_log_idx = 0
    print(f"正在监听 {args.port} @ {args.baud}，按 Ctrl+C 退出...")
    try:
        while True:
            st = mgr.get_status()
            logs = st["logs"]
            for line in logs[last_log_idx:]:
                print(line)
            last_log_idx = len(logs)
            if not st["running"]:
                break
            time.sleep(0.2)
    except KeyboardInterrupt:
        print("\n正在停止监听...")
    finally:
        mgr.stop()


if __name__ == "__main__":
    _cli_main()
