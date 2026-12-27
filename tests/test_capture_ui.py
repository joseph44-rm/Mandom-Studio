"""收黑匣子视图与串口可靠接收管理器端到端自动化测试（无需真实 COM 硬件）。"""

from __future__ import annotations

import io
import json
import struct
import sys
import tempfile
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "studio"))

from blackbox_codec import crc16_ccitt
from reliable_rx import MSG_ACK, MSG_DATA, MSG_NACK, PKT_FOOTER_STRUCT, PKT_HDR_STRUCT, PKT_MAGIC
from serial_receiver import SerialCaptureManager
import server as srv


def _pack_data(session_id: int, seq: int, total: int, payload: bytes, corrupt: bool = False) -> bytes:
    flags = (1 if seq == 0 else 0) | (2 if seq + 1 == total else 0)
    hdr = PKT_HDR_STRUCT.pack(PKT_MAGIC, MSG_DATA, flags, session_id, seq, total, len(payload), 0)
    body = hdr + payload
    crc = crc16_ccitt(body)
    if corrupt:
        crc ^= 0x00FF
    return body + PKT_FOOTER_STRUCT.pack(crc)


class _FakeSerial:
    """模拟支持拆包/粘包并记录 PC 回传 ACK/NACK 的虚拟串口。"""

    def __init__(self, rx_stream: list[bytes]) -> None:
        self._chunks = list(rx_stream)
        self._closed = False
        self.tx_written = bytearray()

    @property
    def in_waiting(self) -> int:
        return len(self._chunks[0]) if self._chunks else 0

    def read(self, size: int = 256) -> bytes:
        if self._closed or not self._chunks:
            time.sleep(0.01)
            return b""
        return self._chunks.pop(0)

    def write(self, data: bytes) -> int:
        self.tx_written.extend(data)
        return len(data)

    def close(self) -> None:
        self._closed = True


class _FakeSocket:
    def __init__(self, raw_req: bytes) -> None:
        self._rfile = io.BytesIO(raw_req)
        self._wfile = io.BytesIO()

    def makefile(self, mode: str, *args, **kwargs):
        return self._rfile if "r" in mode else self._wfile

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    def raw_response(self) -> bytes:
        return self._wfile.getvalue()


def _dispatch_http(method: str, path: str, body_obj: dict | None = None) -> tuple[int, bytes]:
    body = json.dumps(body_obj).encode("utf-8") if body_obj is not None else b""
    req = (
        f"{method} {path} HTTP/1.1\r\n"
        f"Host: 127.0.0.1:19660\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("utf-8") + body
    sock = _FakeSocket(req)
    srv.MandomHandler(sock, ("127.0.0.1", 50000), object())
    raw = sock.raw_response()
    head, payload = raw.split(b"\r\n\r\n", 1)
    status_code = int(head.split(b"\r\n", 1)[0].decode("ascii").split(" ")[1])
    return status_code, payload


def test_serial_capture_split_sticky_and_nack_recovery() -> None:
    src_bytes = (ROOT_DIR / "samples" / "gimbal_crash_sample.mandom").read_bytes()
    # 使用较小的分包做真实多包重组测试（截取前 1024B? 不行，需完整 CRC，用 4096B 载荷）
    # 直接使用真实 robocon_catapult_v2.mandom 文件（较小，含 V2 自描述通道）
    src_bytes = (ROOT_DIR / "samples" / "robocon_catapult_v2.mandom").read_bytes()
    chunk_sz = 128
    parts = [src_bytes[i:i + chunk_sz] for i in range(0, len(src_bytes), chunk_sz)]
    total = len(parts)
    sid = 7

    # 构造带粘包、拆包以及第 1 包一次 CRC 损坏后重传的字节流
    wire = bytearray()
    for i, p in enumerate(parts):
        if i == 1:
            wire.extend(_pack_data(sid, i, total, p, corrupt=True))
        wire.extend(_pack_data(sid, i, total, p))

    # 随机风格切片：包含 7B 小碎片（拆包）和 300B 大块（粘包）
    stream_chunks: list[bytes] = []
    pos = 0
    step_pattern = [7, 300, 19, 512, 3, 250, 1024]
    idx = 0
    while pos < len(wire):
        step = step_pattern[idx % len(step_pattern)]
        stream_chunks.append(bytes(wire[pos:pos + step]))
        pos += step
        idx += 1

    fake_ser = _FakeSerial(stream_chunks)
    with tempfile.TemporaryDirectory() as tmp:
        mgr = SerialCaptureManager(captures_dir=Path(tmp), serial_factory=lambda p, b: fake_ser)
        mgr.start("COM_TEST", 921600, auto_save=True)
        deadline = time.time() + 5.0
        st = mgr.get_status()
        while time.time() < deadline and st["completed_count"] < 1:
            time.sleep(0.05)
            st = mgr.get_status()
        mgr.stop()

        assert st["completed_count"] == 1, f"收包未完成: {st}"
        assert st["nack_count"] >= 1, "应检测到损坏包并记录重传/NACK"
        assert st["latest_file"].endswith(".mandom")
        saved_bytes = (Path(tmp) / st["latest_file"]).read_bytes()
        assert saved_bytes == src_bytes, "落盘 .mandom 与源文件字节不一致！"

        # 验证回传控制帧中包含 NACK(1) 和最终整包完成 ACK(0xFFFF)
        tx = bytes(fake_ser.tx_written)
        assert len(tx) % 18 == 0 and len(tx) > 0
        seen_nack = False
        seen_final_ack = False
        for off in range(0, len(tx), 18):
            _, mtype, _, rsid, rseq, _, _, _ = PKT_HDR_STRUCT.unpack_from(tx, off)
            assert rsid == sid
            if mtype == MSG_NACK and rseq == 1:
                seen_nack = True
            if mtype == MSG_ACK and rseq == 0xFFFF:
                seen_final_ack = True
        assert seen_nack, "未向车端回传 NACK(1)"
        assert seen_final_ack, "未向车端回传整包完成 ACK(0xFFFF)"
    print(f"[PASS] 串口可靠接收管理器通过（{total} 包，拆/粘包 + 损坏重传 + 落盘一致 + ACK(0xFFFF)）")


def test_capture_ui_and_http_apis() -> None:
    st, html_raw = _dispatch_http("GET", "/")
    html = html_raw.decode("utf-8")
    assert st == 200
    assert 'data-page="capture"' in html and 'id="page-capture"' in html and "收黑匣子" in html

    st, raw = _dispatch_http("GET", "/api/info")
    info = json.loads(raw.decode("utf-8"))
    assert st == 200 and "pyserial_available" in info

    st, raw = _dispatch_http("GET", "/api/capture/ports")
    ports = json.loads(raw.decode("utf-8"))
    assert st == 200 and ports["ok"] is True and isinstance(ports["ports"], list)

    st, raw = _dispatch_http("GET", "/api/capture/status")
    cst = json.loads(raw.decode("utf-8"))
    assert st == 200 and cst["ok"] is True and "files" in cst

    # 路径穿越防护
    st, _ = _dispatch_http("POST", "/api/capture/open", {"filename": "../gimbal_crash_sample.mandom"})
    assert st == 400, f"应阻止路径穿越，实际返回 {st}"

    # 打开已落盘文件并验证 SHA256 指纹绑定复用
    with tempfile.TemporaryDirectory() as tmp:
        old_mgr = srv.CAPTURE_MANAGER
        try:
            srv.CAPTURE_MANAGER = SerialCaptureManager(captures_dir=Path(tmp))
            sample_src = (ROOT_DIR / "samples" / "gimbal_crash_sample.mandom").read_bytes()
            (Path(tmp) / "mandom_test_open.mandom").write_bytes(sample_src)
            st, raw = _dispatch_http("POST", "/api/capture/open", {"filename": "mandom_test_open.mandom"})
            opened = json.loads(raw.decode("utf-8"))
            assert st == 200 and opened["ok"] is True
            assert opened["meta"]["binding_verified"] is True
            assert opened["meta"]["binding_mode"] == "content_sha256"
        finally:
            srv.CAPTURE_MANAGER = old_mgr
    print("[PASS] 收黑匣子 UI 入口、HTTP API、路径穿越防护与 SHA256 绑定全部通过")


if __name__ == "__main__":
    test_serial_capture_split_sticky_and_nack_recovery()
    test_capture_ui_and_http_apis()
