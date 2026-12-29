"""Mandom-Studio 串口 / USB CDC 可靠收包管理器（复用 reliable_rx.py 的 MXPT 协议状态机）。

核心可靠性与断电保证范围：
1. 严格四阶段提交顺序（收齐 reassembled -> 校验 verified -> 落盘 persisted -> 确认 final_ack_sent）：
   - 普通中间分包返回单包 ACK(seq)；
   - 整包完成确认 ACK(0xFFFF) 【必须】等到整包 CRC16（含可选 MCKP）校验通过，且目标目录中存在可恢复的完整文件副本后才允许发送！
2. 原子落盘与断电保证范围：
   - 先在目标目录写入隐藏临时文件（.tmp_*.part，不会被 *.mandom 列为已完成文件），执行 flush() + os.fsync() 将数据刷入存储控制器，
     再通过 os.replace() 原子改名为最终 .mandom 文件并核对文件大小；
   - 保证进程崩溃、异常退出或中途报错时绝不产生半成品 .mandom，也绝不在落盘前放行车端清空数据；
   - 物理断电保证边界：os.fsync() 保证操作系统页缓存已提交至存储设备，但若消费级 SSD/SD 卡自身带易失写缓存且无掉电保护电容（PLP），
     极端主控与电脑同时断电仍受限于存储介质硬件特性。
3. 取消自动保存（auto_save=False）的安全语义：
   - 当 auto_save=False 时，内存中虽暂存已校验通过的数据（可通过 save_pending() 手动落盘），但因磁盘上尚无可恢复持久副本，
     管理器【严禁】发送 ACK(0xFFFF)，而是立即回传 MSG_ABORT 让车端退出等待并保留 SRAM 冻结原件（避免车端无限死等人工操作）。
4. 有界已保存会话记录与重复末包 / 冲突防护：
   - 保留最近 MAX_SAVED_SESSIONS (32) 条已持久化会话摘要；
   - 若完成 ACK 在链路丢失导致车端重传末包，仅在同时满足 (session_id, total_packets, last_seq, v1.1 21-bit 整包摘要,
     末包载荷 SHA-256, 磁盘文件仍完整存在) 时幂等重发 ACK(0xFFFF)，不重复写盘、不累加完成次数、不重复触发界面跳转；
   - 若会话号复用但整包摘要不同（如“相同末包但前文不同”）、或旧版协议缺少整包摘要无法证明前文一致，立即回传 MSG_ABORT 保留车端原件并提示重新导出。
"""

from __future__ import annotations

import argparse
import hashlib
import os
import threading
import time
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional

from vofa_stream import VofaRecorder
from blackbox_codec import crc16_ccitt
from reliable_rx import (
    MSG_ABORT,
    MSG_ACK,
    MSG_DATA,
    PKT_FOOTER_STRUCT,
    PKT_HDR_STRUCT,
    PKT_MAGIC,
    PKT_OVERHEAD,
    ReliableStreamReceiver,
    StreamDeframer,
    build_control_packet,
    extract_packet_digest21,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
CAPTURES_DIR = ROOT_DIR / "samples" / "captures"
MAX_SAVED_SESSIONS = 32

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
            "usb": getattr(p, "vid", None) is not None or "USB" in str(p.hwid).upper(),
        })
    ports.sort(key=lambda x: x["device"])
    return {
        "pyserial_available": True,
        "ports": ports,
        "hint": "" if ports else "未检测到可用串口设备，请确认 USB 数据线已连接并安装驱动。",
    }


def list_capture_files(captures_dir: Path = CAPTURES_DIR) -> List[Dict[str, Any]]:
    """列出已落盘的 .mandom 和 VOFA 数值文件（按修改时间倒序；自动忽略 .part 临时文件）。"""
    if not captures_dir.exists():
        return []
    items: List[Dict[str, Any]] = []
    for fp in [*captures_dir.glob("*.mandom"), *captures_dir.glob("vofa_*.csv")]:
        if not fp.is_file() or fp.name.startswith("."):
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


@dataclass
class SavedSessionRecord:
    session_id: int
    total_packets: int
    last_seq: int
    has_digest: bool
    digest21: Optional[int]
    last_payload_sha256: str
    stream_sha256: str
    saved_path: Path
    saved_size: int
    ack_sent: bool = False
    completion_counted: bool = False


class SerialCaptureManager:
    """线程安全的后台串口/USB 黑匣子接收管理器。"""

    def __init__(
        self,
        captures_dir: Path = CAPTURES_DIR,
        serial_factory: Optional[Callable[..., Any]] = None,
        max_saved_sessions: int = MAX_SAVED_SESSIONS,
    ) -> None:
        self.captures_dir = Path(captures_dir)
        self._serial_factory = serial_factory
        self._max_saved_sessions = max(1, int(max_saved_sessions))
        self._lock = threading.Lock()
        self._control = threading.RLock()
        self._pending_csv = None
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._ser: Any = None
        self._logs: Deque[str] = deque(maxlen=80)
        self._events: Deque[str] = deque(maxlen=200)
        self._saved_sessions: "OrderedDict[int, SavedSessionRecord]" = OrderedDict()
        self._pending_bytes: Optional[bytes] = None
        self._pending_session_id: Optional[int] = None
        self._state: Dict[str, Any] = {
            "running": False,
            "mode": "mxpt",
            "connected": False,
            "status": "idle",  # idle | listening | receiving | completed | pending_save | error
            "port": "",
            "baudrate": 921600,
            "auto_save": True,
            "session_id": None,
            "received_packets": 0,
            "total_packets": 0,
            "progress_pct": 0.0,
            "bytes_rx": 0,
            "nack_count": 0,
            "reassembled_count": 0,
            "verified_count": 0,
            "persisted_count": 0,
            "final_ack_sent_count": 0,
            "completed_count": 0,
            "has_unsaved_buffer": False,
            "latest_file": "",
            "latest_seq_id": 0,
            "last_error": "",
        }

    def _log(self, msg: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        with self._lock:
            self._logs.append(f"[{stamp}] {msg}")

    def _record_event(self, ev: str) -> None:
        with self._lock:
            self._events.append(ev)

    def _update(self, **kwargs: Any) -> None:
        with self._lock:
            self._state.update(kwargs)

    def _replace_file(self, src: Path, dst: Path) -> None:
        """原子替换目标文件（独立成方法便于单元测试注入改名异常）。"""
        os.replace(src, dst)

    def _save_mandom(self, data: bytes, session_id: int) -> Path:
        """
        在目标目录内原子落盘：
        1. 写入同目录隐藏临时文件 .tmp_*.part；
        2. flush() + os.fsync() 刷盘；
        3. os.replace() 原子改名为 *.mandom 并校验文件长度；
        4. 任何步骤失败时清理临时文件并向上抛出异常（绝不留下半成品）。
        """
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        base = f"mandom_{ts}_s{session_id}"
        return self._persist(data, base, ".mandom")

    def _persist(self, data, base, suffix):
        self.captures_dir.mkdir(parents=True, exist_ok=True)
        target = self.captures_dir / f"{base}{suffix}"
        idx = 1
        while target.exists():
            target = self.captures_dir / f"{base}_{idx}{suffix}"
            idx += 1

        tmp_path = self.captures_dir / f".tmp_{target.stem}_{os.getpid()}_{uuid.uuid4().hex[:8]}.part"
        try:
            with open(tmp_path, "wb") as f:
                written = f.write(data)
                if written != len(data):
                    raise IOError(f"磁盘短写：期望写入 {len(data)} B，实际写入 {written} B")
                f.flush()
                os.fsync(f.fileno())
            self._replace_file(tmp_path, target)
            if not target.exists() or target.stat().st_size != len(data):
                raise IOError("原子改名后目标文件校验失败")
            return target
        except BaseException:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise

    def save_pending(self) -> Dict[str, Any]:
        with self._control:
            if self._pending_csv is not None:
                if self._thread and self._thread.is_alive():
                    raise ValueError("请等待录制结束")
                self._save_csv(*self._pending_csv)
                return self.get_status()
            return self._save_pending_mxpt()

    def _save_pending_mxpt(self) -> Dict[str, Any]:
        """将未自动保存（或此前因磁盘满暂存内存中）的已校验黑匣子手动落盘保存。"""
        with self._lock:
            data = self._pending_bytes
            sid = self._pending_session_id if self._pending_session_id is not None else 0
        if not data:
            raise ValueError("当前没有待保存的内存暂存黑匣子数据")
        fp = self._save_mandom(data, sid)
        self._record_event("manual_persisted")
        with self._lock:
            self._pending_bytes = None
            self._pending_session_id = None
            self._state["persisted_count"] += 1
            self._state["has_unsaved_buffer"] = False
            self._state["latest_file"] = fp.name
            self._state["status"] = "completed" if not self._state["running"] else "listening"
            self._state["last_error"] = ""
        self._log(
            f"💾 已手动将暂存副本落盘为 {fp.name}（注：此前未向车端发送完成确认，车端冻结原件仍保留，如需清空车端请在开启自动落盘后重新导出）"
        )
        return self.get_status()

    def _remember_saved_session(self, rec: SavedSessionRecord) -> None:
        with self._lock:
            if rec.session_id in self._saved_sessions:
                del self._saved_sessions[rec.session_id]
            self._saved_sessions[rec.session_id] = rec
            while len(self._saved_sessions) > self._max_saved_sessions:
                self._saved_sessions.popitem(last=False)

    def _write_control_packet(self, ser: Any, pkt: bytes) -> tuple[bool, str]:
        """严格写出 18B 控制包：检测异常、写超时与短写，绝不伪报成功。"""
        try:
            written = ser.write(pkt)
            if written is not None and int(written) != len(pkt):
                return False, f"串口短写（期望 {len(pkt)} B，实际 {int(written)} B）"
            flush_fn = getattr(ser, "flush", None)
            if callable(flush_fn):
                flush_fn()
            return True, ""
        except Exception as exc:
            return False, str(exc)

    def start(self, port: str, baudrate: int = 921600, auto_save: bool = True,
              *, mode="mxpt", hz=1000, channels=4, names=None) -> Dict[str, Any]:
        with self._control:
            stream = None if mode == "mxpt" else VofaRecorder(mode, hz, channels, names)
            return self._start(port, baudrate, auto_save, stream)

    def _start(self, port, baudrate, auto_save, stream):
        port = str(port or "").strip()
        if not port:
            raise ValueError("请先选择要监听的 COM / 串口设备")
        baud = max(1200, int(baudrate or 921600))

        if self._serial_factory is None and not HAS_PYSERIAL:
            raise RuntimeError("未安装 pyserial，请先执行：pip install pyserial")

        self.stop()
        if self._pending_csv or (stream and self._pending_bytes):
            raise ValueError("请先保存上一次接收的暂存数据")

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
                mode=stream.mode if stream else "mxpt",
                received_packets=0, bytes_rx=0, rejected_frames=0, latest_values=None,
                last_error=f"打开串口失败，请关闭占用端口的其他软件并检查连接。{exc}",
            )
            self._log(f"打开串口 {port} @ {baud} 失败：{exc}")
            raise

        self._stop_evt.clear()
        with self._lock:
            self._ser = ser
            self._state.update({
                "running": True,
                "connected": True,
                "mode": stream.mode if stream else "mxpt",
                "hz": stream.hz if stream else None,
                "channels": stream.channels if stream else None,
                "rejected_frames": 0,
                "channel_names": stream.names if stream else None,
                "latest_values": None,
                "last_valid_at": None,
                "resyncs": 0,
                "status": "listening",
                "port": port,
                "baudrate": baud,
                "auto_save": bool(auto_save) or stream is not None,
                "session_id": None,
                "received_packets": 0,
                "total_packets": 0,
                "progress_pct": 0.0,
                "bytes_rx": 0,
                "nack_count": 0,
                "last_error": "",
            })
        if stream:
            self._log(f"已打开 {port} · {stream.mode} · {stream.channels} 通道 · {stream.hz} Hz，停止后保存 CSV")
            t = threading.Thread(target=self._vofa_loop, args=(ser, stream), daemon=True)
            self._thread = t
            t.start()
            return self.get_status()
        if auto_save:
            self._log(f"已打开 {port} @ {baud}（自动原子落盘已开启），等待车端发送 MXPT 黑匣子分包...")
        else:
            self._log(
                f"⚠️ 已打开 {port} @ {baud}（未开启自动落盘：收齐后仅暂存内存并回传 ABORT 保留车端原件，不会发送完成确认）"
            )

        t = threading.Thread(target=self._rx_loop, args=(ser, bool(auto_save)), daemon=True)
        self._thread = t
        t.start()
        return self.get_status()

    def stop(self) -> Dict[str, Any]:
        with self._control:
            return self._stop()

    def _stop(self):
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
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=3)
            if t.is_alive():
                raise RuntimeError("上一次接收仍在结束或保存，请稍后再试")
        self._thread = None
        with self._lock:
            was_running = self._state["running"]
            self._state["running"] = False
            self._state["connected"] = False
            if self._state["status"] in ("listening", "receiving"):
                self._state["status"] = "idle"
        if was_running:
            self._log("已停止监听串口")
        return self.get_status()

    def _save_csv(self, data, base):
        fp = self._persist(data, base, ".csv")
        with self._lock:
            self._pending_csv = None
            self._state.update(status="completed", latest_file=fp.name, last_error="",
                               has_unsaved_buffer=False)
            self._state["persisted_count"] += 1
            self._state["latest_seq_id"] += 1
        self._log(f"已保存 {fp.name}，时间由设定频率生成，无法验证丢帧")

    def _vofa_loop(self, ser, stream):
        error = ""
        last_valid_at = None
        try:
            while not self._stop_evt.is_set() and not stream.full:
                try:
                    size = min(4096, max(1, getattr(ser, "in_waiting", 0) or 1))
                    chunk = ser.read(size)
                except Exception:
                    if self._stop_evt.is_set():
                        break
                    raise
                if not chunk:
                    self._stop_evt.wait(0.005)
                    continue
                before = stream.frames
                stream.feed(chunk)
                if stream.frames > before:
                    last_valid_at = time.monotonic()
                self._update(status="receiving", received_packets=stream.frames,
                             bytes_rx=stream.bytes_rx, rejected_frames=stream.rejected,
                             latest_values=stream.latest,
                             last_valid_at=last_valid_at)
        except Exception as exc:
            error = f"录制中断，已停止读取：{exc}"
        finally:
            try:
                ser.close()
            except Exception:
                pass
        data = stream.finish()
        self._update(connected=False, received_packets=stream.frames,
                     bytes_rx=stream.bytes_rx, rejected_frames=stream.rejected)
        if stream.full:
            self._log("已达单次录制上限，自动结束")
        if stream.frames >= 2:
            base = f"vofa_{stream.mode}_{datetime.now():%Y%m%d_%H%M%S}_{stream.hz}Hz"
            try:
                self._save_csv(data, base)
            except Exception as exc:
                self._pending_csv = (data, base)
                self._update(has_unsaved_buffer=True, status="pending_save",
                             last_error=f"CSV 保存失败，已暂存内存，请重试：{exc}")
            if error:
                self._log(error)
                if not self._pending_csv:
                    self._update(last_error=error + "，已保存中断前的有效数据")
        else:
            self._update(status="error", last_error=error or "不足 2 帧，未保存。请检查波特率、协议和通道数")
        self._log(f"有效 {stream.frames} 帧，丢弃 {stream.rejected} 帧")
        with self._lock:
            if self._ser is ser:
                self._ser = None
            self._state["running"] = False

    def _inspect_valid_data_header(self, pkt: bytes) -> Optional[tuple[int, int, int, int, int, Optional[int], bytes]]:
        """预检合法的 MSG_DATA 分包头（用于管理器层比对有界已保存会话表）。"""
        if len(pkt) < PKT_OVERHEAD or pkt[:4] != PKT_MAGIC:
            return None
        _, msg_type, flags, sid, seq, total, plen, reserved = PKT_HDR_STRUCT.unpack_from(pkt, 0)
        if len(pkt) != PKT_OVERHEAD + plen:
            return None
        (got_crc,) = PKT_FOOTER_STRUCT.unpack_from(pkt, len(pkt) - 2)
        if crc16_ccitt(pkt[:-2]) != got_crc:
            return None
        if msg_type != MSG_DATA:
            return None
        d21 = extract_packet_digest21(flags, reserved)
        payload = pkt[PKT_HDR_STRUCT.size:PKT_HDR_STRUCT.size + plen]
        return sid, seq, total, flags, plen, d21, payload

    def _handle_saved_session_lookup(
        self,
        ser: Any,
        rx: ReliableStreamReceiver,
        pkt: bytes,
    ) -> bool:
        """
        检查入站数据包是否命中已持久化会话记录：
        - 返回 True 表示本包已由管理器处理完毕（幂等重回 ACK(0xFFFF) 或检测到冲突回 ABORT）；
        - 返回 False 表示应继续交由 rx.feed_packet() 常规状态机处理。
        """
        parsed = self._inspect_valid_data_header(pkt)
        if parsed is None:
            return False
        sid, seq, total, _flags, _plen, pkt_d21, payload = parsed

        # 若 rx 当前正在重组同一个 sid 的进行中分包，交由 rx 处理
        if rx.session_id == sid and len(rx.chunks) > 0:
            return False

        with self._lock:
            rec = self._saved_sessions.get(sid)
        if rec is None:
            return False

        # 情况 1：收到多包新会话的第 0 包 -> 若整包摘要不同或无摘要，说明车端复用了该会话号开始新传输
        if seq == 0 and total > 1:
            with self._lock:
                self._saved_sessions.pop(sid, None)
            return False

        # 情况 2：收到孤立末包（seq == total - 1） -> 判断是“完成 ACK 丢失导致的末包重传”还是“内容冲突/无法确认”
        if total > 0 and seq == total - 1:
            payload_sha = hashlib.sha256(payload).hexdigest()
            try:
                file_intact = (rec.saved_path.stat().st_size == rec.saved_size and
                               hashlib.sha256(rec.saved_path.read_bytes()).hexdigest() == rec.stream_sha256)
            except OSError:
                file_intact = False
            can_prove_identical = (
                total == rec.total_packets
                and seq == rec.last_seq
                and rec.has_digest
                and pkt_d21 is not None
                and pkt_d21 == rec.digest21
                and payload_sha == rec.last_payload_sha256
                and file_intact
            )
            if can_prove_identical:
                final_ack = build_control_packet(MSG_ACK, sid, 0xFFFF, total, rec.digest21)
                ok, werr = self._write_control_packet(ser, final_ack)
                if ok:
                    with self._lock:
                        self._state["final_ack_sent_count"] += 1
                        first_confirm = not rec.completion_counted
                        rec.ack_sent = True
                        rec.completion_counted = True
                        if first_confirm:
                            self._state["completed_count"] += 1
                            self._state["latest_seq_id"] += 1
                            self._state["status"] = "completed"
                            self._state["last_error"] = ""
                    if first_confirm:
                        self._record_event("final_ack_sent")
                        self._record_event("completed")
                        self._log(
                            f"✅ 会话 #{sid} 末包重传后成功补发 ACK(0xFFFF)（文件已安全存在于 {rec.saved_path.name}，未重复写盘）"
                        )
                    else:
                        self._record_event("duplicate_final_reacked")
                        self._log(
                            f"↺ 会话 #{sid} 收到重复末包，已验证整包摘要与落盘文件 {rec.saved_path.name} 完全一致，仅重发 ACK(0xFFFF)"
                        )
                else:
                    self._record_event("final_ack_send_failed")
                    self._update(
                        status="error",
                        last_error=f"重发整包确认 ACK(0xFFFF) 失败（车端原件仍保留）: {werr}",
                    )
                    self._log(f"⚠️ 会话 #{sid} 重发 ACK(0xFFFF) 失败：{werr}")
                return True

            # 无法证明与已保存副本为同一份完整日志（例如前文不同导致摘要冲突、总包数不同、或旧协议无整包摘要）
            with self._lock:
                self._saved_sessions.pop(sid, None)
                self._state["nack_count"] += 1
            abort_pkt = build_control_packet(MSG_ABORT, sid, seq, total)
            ok, _ = self._write_control_packet(ser, abort_pkt)
            self._record_event("session_conflict_aborted")
            if ok:
                self._record_event("abort_sent")
            msg = (
                f"会话 #{sid} 孤立末包无法确认与已保存副本一致（整包摘要冲突或缺少整包摘要，疑似设备重启/新日志缺包），"
                "已拒绝发送完成确认并回传 ABORT 保留车端原件，请在车端重新发起导出"
            )
            if not file_intact:
                msg = (f"已保存副本 {rec.saved_path.name} 丢失、不可读或内容已变化。"
                       "已拒绝补发完成确认，请保留车端冻结记录并重新导出。")
            self._update(status="error", last_error=msg)
            self._log(f"❌ {msg}")
            return True

        # 情况 3：收到非首包且非末包（0 < seq < total - 1） -> 会话被复用且丢失了前置包，清除旧记录交给 rx 发 NACK(0)
        with self._lock:
            self._saved_sessions.pop(sid, None)
        return False

    def _rx_loop(self, ser: Any, auto_save: bool) -> None:
        deframer = StreamDeframer()
        rx = ReliableStreamReceiver(defer_final_ack=True)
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

                packets = deframer.feed(bytes(chunk or b""))
                self._update(framing_errors=deframer.errors, resyncs=deframer.resyncs)
                if not chunk and not packets:
                    time.sleep(0.01)
                    continue

                with self._lock:
                    self._state["bytes_rx"] += len(chunk or b"")

                for pkt in packets:
                    if self._handle_saved_session_lookup(ser, rx, pkt):
                        continue

                    res = rx.feed_packet(pkt)
                    total = res.total_packets or 0
                    recvd = res.received_packets or 0
                    pct = round((recvd / total) * 100.0, 1) if total > 0 else 0.0

                    if not res.completed:
                        if res.error:
                            with self._lock:
                                self._state["nack_count"] += 1
                                self._state["last_error"] = res.error
                            self._record_event("packet_nack_or_error")
                            self._log(f"校验/重传：{res.error}")

                        if res.reply_packet:
                            ok, werr = self._write_control_packet(ser, res.reply_packet)
                            if not ok:
                                self._record_event("reply_send_failed")
                                self._update(last_error=f"回传控制帧失败: {werr}")
                                self._log(f"⚠️ 回传 ACK/NACK 控制帧失败：{werr}")

                        if total > 0:
                            self._update(
                                status="receiving",
                                session_id=res.session_id,
                                received_packets=recvd,
                                total_packets=total,
                                progress_pct=pct,
                            )
                        continue

                    # ====== 已收齐全部数据包并通过整包 CRC16 + MCKP 校验 ======
                    assert res.mandom_bytes is not None
                    self._record_event("reassembled")
                    self._record_event("verified")
                    with self._lock:
                        self._state["reassembled_count"] += 1
                        self._state["verified_count"] += 1
                        self._state["session_id"] = res.session_id
                        self._state["received_packets"] = total
                        self._state["total_packets"] = total
                        self._state["progress_pct"] = 100.0

                    # 分支 A：用户取消了自动保存（磁盘上尚无可恢复持久副本）
                    if not auto_save:
                        with self._lock:
                            self._pending_bytes = res.mandom_bytes
                            self._pending_session_id = res.session_id
                            self._state["has_unsaved_buffer"] = True
                        self._record_event("unpersisted_hold")
                        abort_pkt = build_control_packet(MSG_ABORT, res.session_id, res.seq, total)
                        ok, werr = self._write_control_packet(ser, abort_pkt)
                        if ok:
                            self._record_event("abort_sent")
                        else:
                            self._record_event("abort_send_failed")
                        rx.reset()
                        hold_msg = (
                            f"会话 #{res.session_id} 已收齐并校验通过（{len(res.mandom_bytes)} B），但当前未启用自动落盘；"
                            "因磁盘尚无可恢复副本，已拒绝发送完成确认并通知车端保留冻结原件。"
                            "请点击【保存暂存副本】落盘，或勾选自动落盘后在车端重新导出。"
                        )
                        if not ok:
                            hold_msg += f"（附：发送中止通知失败：{werr}）"
                        self._update(status="pending_save", last_error=hold_msg)
                        self._log(f"⚠️ {hold_msg}")
                        continue

                    # 分支 B：原子落盘保存（必须在发送 ACK(0xFFFF) 之前完成！）
                    try:
                        fp = self._save_mandom(res.mandom_bytes, res.session_id)
                    except Exception as exc:
                        self._record_event("persist_failed")
                        with self._lock:
                            self._pending_bytes = res.mandom_bytes
                            self._pending_session_id = res.session_id
                            self._state["has_unsaved_buffer"] = True
                        abort_pkt = build_control_packet(MSG_ABORT, res.session_id, res.seq, total)
                        ok, _ = self._write_control_packet(ser, abort_pkt)
                        if ok:
                            self._record_event("abort_sent")
                        rx.reset()
                        err_msg = (
                            f"保存 .mandom 文件失败（未发送完成确认，车端冻结数据已完整保留；"
                            f"可清理磁盘/修复权限后点击【保存暂存副本】或重新导出）: {exc}"
                        )
                        self._update(status="error", last_error=err_msg)
                        self._log(f"❌ 会话 #{res.session_id} 落盘失败，已阻止清空车端：{exc}")
                        continue

                    # 阶段 3 成功：目标目录中已存在完整可恢复文件
                    self._record_event("persisted")
                    last_sha = hashlib.sha256(res.payload_bytes or b"").hexdigest()
                    full_sha = hashlib.sha256(res.mandom_bytes).hexdigest()
                    rec = SavedSessionRecord(
                        session_id=res.session_id,
                        total_packets=total,
                        last_seq=res.seq,
                        has_digest=res.stream_digest21 is not None,
                        digest21=res.stream_digest21,
                        last_payload_sha256=last_sha,
                        stream_sha256=full_sha,
                        saved_path=fp,
                        saved_size=len(res.mandom_bytes),
                        ack_sent=False,
                        completion_counted=False,
                    )
                    self._remember_saved_session(rec)
                    with self._lock:
                        self._pending_bytes = None
                        self._pending_session_id = None
                        self._state["has_unsaved_buffer"] = False
                        self._state["persisted_count"] += 1
                        self._state["latest_file"] = fp.name
                    rx.reset()

                    # 阶段 4：落盘确认无误后，才向车端发送整包完成确认 ACK(0xFFFF)
                    assert res.final_ack_packet is not None
                    ok, werr = self._write_control_packet(ser, res.final_ack_packet)
                    if not ok:
                        self._record_event("final_ack_send_failed")
                        ack_err = (
                            f"文件已安全保存为 {fp.name}，但回传整包完成确认 ACK(0xFFFF) 失败（车端仍保留冻结数据，"
                            f"待车端重传末包时将自动补发确认）: {werr}"
                        )
                        self._update(status="error", last_error=ack_err)
                        self._log(f"⚠️ 会话 #{res.session_id} {ack_err}")
                        continue

                    with self._lock:
                        rec.ack_sent = True
                        rec.completion_counted = True
                        self._state["final_ack_sent_count"] += 1
                        self._state["completed_count"] += 1
                        self._state["latest_seq_id"] += 1
                        self._state["status"] = "completed"
                        self._state["last_error"] = ""
                    self._record_event("final_ack_sent")
                    self._record_event("completed")
                    self._log(
                        f"✅ 会话 #{res.session_id} 校验、原子落盘并回传 ACK(0xFFFF) 全部完成（{len(res.mandom_bytes)} B，文件：{fp.name}）"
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
            snap["events"] = list(self._events)
            snap["saved_session_ids"] = list(self._saved_sessions.keys())
        last = snap.pop("last_valid_at", None)
        snap["last_valid_age_ms"] = round((time.monotonic() - last) * 1000) if last is not None else None
        snap["pyserial_available"] = HAS_PYSERIAL
        snap["captures_dir"] = str(self.captures_dir)
        snap["files"] = list_capture_files(self.captures_dir)
        return snap


def _cli_main() -> None:
    parser = argparse.ArgumentParser(description="Mandom-Studio 串口/USB 黑匣子可靠接收工具")
    parser.add_argument("--list", action="store_true", help="列出可用串口")
    parser.add_argument("--port", type=str, help="串口设备名，如 COM5 或 /dev/ttyACM0")
    parser.add_argument("--baud", type=int, default=921600, help="波特率（默认 921600）")
    parser.add_argument(
        "--out-dir",
        type=str,
        default=str(CAPTURES_DIR),
        help="落盘保存目录（默认 samples/captures）",
    )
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

    mgr = SerialCaptureManager(captures_dir=Path(args.out_dir))
    mgr.start(args.port, args.baud, auto_save=True)
    last_log_idx = 0
    exit_code = 0
    print(f"正在监听 {args.port} @ {args.baud}（保存目录：{args.out_dir}），按 Ctrl+C 退出...")
    try:
        while True:
            st = mgr.get_status()
            logs = st["logs"]
            for line in logs[last_log_idx:]:
                print(line)
            last_log_idx = len(logs)
            if st["status"] == "error" and st["last_error"]:
                exit_code = 1
            if not st["running"]:
                break
            time.sleep(0.2)
    except KeyboardInterrupt:
        print("\n正在停止监听...")
    finally:
        mgr.stop()
    if exit_code != 0:
        raise SystemExit(exit_code)


if __name__ == "__main__":
    _cli_main()
