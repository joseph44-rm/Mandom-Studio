"""Mandom 可靠分包导出协议 PC 端接收重组器（与 sdk/c/mandom_export.c 字节级完全一致）。"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Optional, Dict, Any

from blackbox_codec import crc16_ccitt, decode_mandom

PKT_MAGIC = b"MXPT"
PKT_HDR_STRUCT = struct.Struct("<4sBBHHHHH")  # 16 bytes
PKT_FOOTER_STRUCT = struct.Struct("<H")      # 2 bytes
PKT_OVERHEAD = PKT_HDR_STRUCT.size + PKT_FOOTER_STRUCT.size

MSG_DATA = 1
MSG_ABORT = 2
MSG_ACK = 3
MSG_NACK = 4


def build_control_packet(msg_type: int, session_id: int, seq: int, total_packets: int = 0) -> bytes:
    """构造 18 字节 ACK / NACK / ABORT 控制帧回传给车端 MCU。"""
    hdr = PKT_HDR_STRUCT.pack(PKT_MAGIC, msg_type, 0, session_id, seq, total_packets, 0, 0)
    crc = crc16_ccitt(hdr)
    return hdr + PKT_FOOTER_STRUCT.pack(crc)


@dataclass
class RxResult:
    reply_packet: Optional[bytes]
    completed: bool = False
    error: Optional[str] = None
    mandom_bytes: Optional[bytes] = None
    session_id: int = 0
    received_packets: int = 0
    total_packets: int = 0


class ReliableStreamReceiver:
    """
    接收来自 STM32 MandomExporter_t 的 "MXPT" 分包流：
    - 校验每包 CRC16，出错立即回 NACK 请求重传；
    - 处理重复包（幂等重回 ACK，不重复拼装）；
    - 会话 ID 变化时自动丢弃旧残片并开启新会话重组（支持中断传输后重新导出）；
    - 全部收齐后校验整包 .mandom CRC16（含可选 MCKP 扩展块），通过后回 ACK 确认 MCU 可安全 Reset！
    """

    def __init__(self) -> None:
        self.session_id: Optional[int] = None
        self.total_packets: int = 0
        self.chunks: Dict[int, bytes] = {}
        self.finished: bool = False

    def reset(self) -> None:
        self.session_id = None
        self.total_packets = 0
        self.chunks.clear()
        self.finished = False

    def feed_packet(self, raw: bytes) -> RxResult:
        if len(raw) < PKT_OVERHEAD:
            return RxResult(reply_packet=None, error="分包长度不足")
        if raw[:4] != PKT_MAGIC:
            return RxResult(reply_packet=None, error="分包魔数错误")

        _, msg_type, flags, sid, seq, total, plen, _ = PKT_HDR_STRUCT.unpack_from(raw, 0)
        if len(raw) != PKT_OVERHEAD + plen:
            return RxResult(
                reply_packet=build_control_packet(MSG_NACK, sid, seq, total),
                error="分包载荷长度不匹配",
                session_id=sid,
            )

        body = raw[:-2]
        (got_crc,) = PKT_FOOTER_STRUCT.unpack_from(raw, len(raw) - 2)
        if crc16_ccitt(body) != got_crc:
            return RxResult(
                reply_packet=build_control_packet(MSG_NACK, sid, seq, total),
                error=f"包 #{seq} CRC16 校验失败，已请求重传",
                session_id=sid,
                received_packets=len(self.chunks),
                total_packets=self.total_packets,
            )

        if msg_type == MSG_ABORT:
            self.reset()
            return RxResult(reply_packet=None, error="发送端主动中止会话", session_id=sid)

        if msg_type != MSG_DATA:
            return RxResult(reply_packet=None, error=f"未知消息类型: {msg_type}", session_id=sid)

        # 新会话开始（支持中断后重传）
        if self.session_id is None or sid != self.session_id:
            self.session_id = sid
            self.total_packets = total
            self.chunks = {}
            self.finished = False

        if seq >= self.total_packets:
            return RxResult(
                reply_packet=build_control_packet(MSG_NACK, sid, seq, total),
                error=f"越界包序号: {seq}/{total}",
                session_id=sid,
            )

        payload = raw[PKT_HDR_STRUCT.size:PKT_HDR_STRUCT.size + plen]
        self.chunks[seq] = payload

        # 尚未收齐所有分包：
        if len(self.chunks) < self.total_packets:
            # 关键安全保护：如果 PC 端在末包到达前重启，仅收到最后一个包而缺少前面的包，
            # 绝不能返回普通末包 ACK 误导车端！必须返回 NACK 请求首个缺失的包序号！
            if seq + 1 >= self.total_packets:
                missing_seq = next(i for i in range(self.total_packets) if i not in self.chunks)
                return RxResult(
                    reply_packet=build_control_packet(MSG_NACK, sid, missing_seq, self.total_packets),
                    completed=False,
                    error=f"缺少前置分包 #{missing_seq}（疑似 PC 端重连），已拒绝确认并请求重传",
                    session_id=sid,
                    received_packets=len(self.chunks),
                    total_packets=self.total_packets,
                )
            return RxResult(
                reply_packet=build_control_packet(MSG_ACK, sid, seq, self.total_packets),
                completed=False,
                session_id=sid,
                received_packets=len(self.chunks),
                total_packets=self.total_packets,
            )

        # 全部包到齐：按序号拼装并做整包 .mandom CRC16 完整性终检
        assembled = b"".join(self.chunks[i] for i in range(self.total_packets))
        try:
            decode_mandom(assembled)
        except Exception as exc:
            # 整包校验失败：严禁发完成 ACK，发 ABORT 通知车端保留数据并重新导出
            self.finished = False
            return RxResult(
                reply_packet=build_control_packet(MSG_ABORT, sid, seq, self.total_packets),
                completed=False,
                error=f"整包 .mandom 完整性校验失败（已阻止清空车端）: {exc}",
                session_id=sid,
                received_packets=len(self.chunks),
                total_packets=self.total_packets,
            )

        self.finished = True
        return RxResult(
            reply_packet=build_control_packet(MSG_ACK, sid, 0xFFFF, self.total_packets),
            completed=True,
            mandom_bytes=assembled,
            session_id=sid,
            received_packets=len(self.chunks),
            total_packets=self.total_packets,
        )


class StreamDeframer:
    """
    USB CDC / UART 字节流拆包与粘包解析器：
    将任意分片或粘连的原始字节流准确切分为完整的 "MXPT" 数据包。
    """

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, chunk: bytes) -> list[bytes]:
        self._buf.extend(chunk)
        packets: list[bytes] = []
        while True:
            idx = self._buf.find(PKT_MAGIC)
            if idx < 0:
                # 最多保留末尾 3 字节防止 magic 跨 chunk 截断
                if len(self._buf) > 3:
                    del self._buf[:-3]
                break
            if idx > 0:
                del self._buf[:idx]
            if len(self._buf) < PKT_HDR_STRUCT.size:
                break
            _, _, _, _, _, _, plen, _ = PKT_HDR_STRUCT.unpack_from(self._buf, 0)
            total_len = PKT_OVERHEAD + plen
            if len(self._buf) < total_len:
                break
            pkt = bytes(self._buf[:total_len])
            del self._buf[:total_len]
            packets.append(pkt)
        return packets
