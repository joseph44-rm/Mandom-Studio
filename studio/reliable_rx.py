"""Mandom 可靠分包导出协议 PC 端接收重组器（与 sdk/c/mandom_export.c 字节级完全一致）。

协议版本与兼容策略（MXPT v1.1 向后兼容 v1.0）：
1. v1.1 发送端在 MandomPacketHeader_t.flags 中置位 PKT_FLAG_HAS_DIGEST (0x04)，
   并在 (flags[7:3], reserved[15:0]) 中携带覆盖整包（主体 + MCKP）字节流的 21-bit CRC32 折叠摘要；
2. 旧版 v1.0 接收端忽略 flags 高位与 reserved，仍可无缝接收并校验 v1.1 数据包；
3. 新版 v1.1 接收端可正常重组旧版 v1.0（无 0x04 标志）完整分包流；但当收到无整包摘要的孤立重复末包时，
   因单凭 (session_id, total_packets, 末包载荷) 无法证明前置分包一致，管理器层会拒绝盲发 ACK(0xFFFF)，
   以保护车端冻结原件并引导重新导出。
"""

from __future__ import annotations

import struct
import zlib
import time
from dataclasses import dataclass
from typing import Dict, List, Optional

from blackbox_codec import crc16_ccitt, decode_mandom

PKT_MAGIC = b"MXPT"
PKT_HDR_STRUCT = struct.Struct("<4sBBHHHHH")  # 16 bytes
PKT_FOOTER_STRUCT = struct.Struct("<H")      # 2 bytes
PKT_OVERHEAD = PKT_HDR_STRUCT.size + PKT_FOOTER_STRUCT.size

PKT_FLAG_SOF = 0x01
PKT_FLAG_EOF = 0x02
PKT_FLAG_HAS_DIGEST = 0x04

MSG_DATA = 1
MSG_ABORT = 2
MSG_ACK = 3
MSG_NACK = 4


def compute_stream_digest21(data: bytes) -> int:
    """计算整包字节流的 21-bit IEEE CRC32 折叠摘要（与 mandom_export.c 严格一致）。"""
    c = zlib.crc32(data) & 0xFFFFFFFF
    return ((c >> 11) ^ c) & 0x1FFFFF


def extract_packet_digest21(flags: int, reserved: int) -> Optional[int]:
    """从分包头部提取可选的 21-bit 整包摘要；旧版 v1.0 未携带时返回 None。"""
    if (flags & PKT_FLAG_HAS_DIGEST) == 0:
        return None
    return (int(reserved) & 0xFFFF) | (((int(flags) >> 3) & 0x1F) << 16)


def encode_packet_digest_fields(base_flags: int, digest21: Optional[int]) -> tuple[int, int]:
    """将 21-bit 整包摘要编码进 (flags, reserved) 字段。"""
    if digest21 is None:
        return base_flags & 0x03, 0
    d = int(digest21) & 0x1FFFFF
    flags = (base_flags & 0x03) | PKT_FLAG_HAS_DIGEST | (((d >> 16) & 0x1F) << 3)
    reserved = d & 0xFFFF
    return flags, reserved


def pack_data_packet(
    session_id: int,
    seq: int,
    total_packets: int,
    payload: bytes,
    stream_digest21: Optional[int] = None,
    corrupt_crc: bool = False,
) -> bytes:
    """构造单条 MXPT 数据包（可选携带 v1.1 整包摘要，支持测试注入 CRC 损坏）。"""
    base_flags = (PKT_FLAG_SOF if seq == 0 else 0) | (PKT_FLAG_EOF if seq + 1 >= total_packets else 0)
    flags, reserved = encode_packet_digest_fields(base_flags, stream_digest21)
    hdr = PKT_HDR_STRUCT.pack(
        PKT_MAGIC, MSG_DATA, flags, session_id, seq, total_packets, len(payload), reserved
    )
    body = hdr + payload
    crc = crc16_ccitt(body)
    if corrupt_crc:
        crc ^= 0x00FF
    return body + PKT_FOOTER_STRUCT.pack(crc)


def pack_stream_packets(
    stream_bytes: bytes,
    session_id: int,
    max_payload: int = 128,
    include_digest: bool = True,
) -> List[bytes]:
    """将完整 .mandom 字节流切分为 MXPT 数据包列表。"""
    if not stream_bytes:
        raise ValueError("stream_bytes 不能为空")
    parts = [stream_bytes[i:i + max_payload] for i in range(0, len(stream_bytes), max_payload)]
    total = len(parts)
    d21 = compute_stream_digest21(stream_bytes) if include_digest else None
    return [pack_data_packet(session_id, i, total, p, stream_digest21=d21) for i, p in enumerate(parts)]


def build_control_packet(msg_type: int, session_id: int, seq: int, total_packets: int = 0,
                         digest21: Optional[int] = None) -> bytes:
    """构造 18 字节 ACK / NACK / ABORT 控制帧回传给车端 MCU。"""
    flags, reserved = encode_packet_digest_fields(0, digest21)
    hdr = PKT_HDR_STRUCT.pack(PKT_MAGIC, msg_type, flags, session_id, seq, total_packets, 0, reserved)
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
    final_ack_packet: Optional[bytes] = None
    seq: int = 0
    flags: int = 0
    stream_digest21: Optional[int] = None
    payload_bytes: Optional[bytes] = None


class ReliableStreamReceiver:
    """
    接收来自 STM32 MandomExporter_t 的 "MXPT" 分包流：
    - 校验每包 CRC16，出错立即回 NACK 请求重传；
    - 发现缺失前置包（例如 PC 中途重启后收到中间包或末包）时，立即回 NACK(首个缺失序号) 协商从缺包处重传；
    - 处理重复包（幂等重回 ACK，不重复拼装）；
    - 当 defer_final_ack=True 时，整包校验通过后不把 ACK(0xFFFF) 放入 reply_packet，而是放入 final_ack_packet，
      必须由上层管理器完成持久化落盘并确认可恢复副本存在后，才向车端写出 final_ack_packet！
    """

    def __init__(self, defer_final_ack: bool = False) -> None:
        self.defer_final_ack: bool = bool(defer_final_ack)
        self.session_id: Optional[int] = None
        self.total_packets: int = 0
        self.chunks: Dict[int, bytes] = {}
        self.finished: bool = False
        self.expected_digest21: Optional[int] = None

    def reset(self) -> None:
        self.session_id = None
        self.total_packets = 0
        self.chunks.clear()
        self.finished = False
        self.expected_digest21 = None

    def feed_packet(self, raw: bytes) -> RxResult:
        if len(raw) < PKT_OVERHEAD:
            return RxResult(reply_packet=None, error="分包长度不足")
        if raw[:4] != PKT_MAGIC:
            return RxResult(reply_packet=None, error="分包魔数错误")

        _, msg_type, flags, sid, seq, total, plen, reserved = PKT_HDR_STRUCT.unpack_from(raw, 0)
        if len(raw) != PKT_OVERHEAD + plen:
            return RxResult(
                reply_packet=build_control_packet(MSG_NACK, sid, seq, total),
                error="分包载荷长度不匹配",
                session_id=sid,
                seq=seq,
                flags=flags,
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
                seq=seq,
                flags=flags,
            )

        if msg_type == MSG_ABORT:
            self.reset()
            return RxResult(reply_packet=None, error="发送端主动中止会话", session_id=sid, seq=seq, flags=flags)

        if msg_type != MSG_DATA:
            return RxResult(reply_packet=None, error=f"未知消息类型: {msg_type}", session_id=sid, seq=seq, flags=flags)

        pkt_digest21 = extract_packet_digest21(flags, reserved)

        # 新会话或总包数变更：开启新会话上下文
        if self.session_id is None or sid != self.session_id or total != self.total_packets:
            self.session_id = sid
            self.total_packets = total
            self.chunks = {}
            self.finished = False
            self.expected_digest21 = pkt_digest21
        elif (pkt_digest21 is None) != (self.expected_digest21 is None):
            self.reset()
            return RxResult(build_control_packet(MSG_ABORT, sid, seq, total),
                            error="同一会话的摘要标志改变，已中止", session_id=sid)
        elif pkt_digest21 is not None:
            if self.expected_digest21 is None:
                self.expected_digest21 = pkt_digest21
            elif pkt_digest21 != self.expected_digest21:
                # 同一 session_id 内部出现不同整包摘要（例如车端重启复用了会话号）：立即中止以保护原件
                self.reset()
                return RxResult(
                    reply_packet=build_control_packet(MSG_ABORT, sid, seq, total),
                    completed=False,
                    error=f"会话 #{sid} 整包摘要冲突（疑似设备重启复用会话号），已中止并要求重新导出",
                    session_id=sid,
                    seq=seq,
                    flags=flags,
                    stream_digest21=pkt_digest21,
                )

        if total == 0 or seq >= self.total_packets:
            return RxResult(
                reply_packet=build_control_packet(MSG_NACK, sid, seq, total),
                error=f"越界包序号: {seq}/{total}",
                session_id=sid,
                seq=seq,
                flags=flags,
                stream_digest21=pkt_digest21,
            )

        # 缺失前置包检测：若 seq > 0 且前面有任意包未收到（如 PC 中途重启重连），
        # 绝不能盲目回普通 ACK 推进序号！立即回 NACK(missing_seq) 让 C 发送端退回重传！
        if seq > 0 and len(self.chunks) < seq:
            missing_seq = next((i for i in range(seq) if i not in self.chunks), None)
            if missing_seq is not None:
                return RxResult(
                    reply_packet=build_control_packet(MSG_NACK, sid, missing_seq, self.total_packets),
                    completed=False,
                    error=f"缺少前置分包 #{missing_seq}（当前收到 #{seq}/{self.total_packets}，疑似中途重连），已请求从 #{missing_seq} 重传",
                    session_id=sid,
                    received_packets=len(self.chunks),
                    total_packets=self.total_packets,
                    seq=seq,
                    flags=flags,
                    stream_digest21=pkt_digest21,
                )

        payload = raw[PKT_HDR_STRUCT.size:PKT_HDR_STRUCT.size + plen]
        self.chunks[seq] = payload

        # 尚未收齐所有分包：返回普通单包 ACK(seq)
        if len(self.chunks) < self.total_packets:
            if seq + 1 >= self.total_packets:
                missing_seq = next(i for i in range(self.total_packets) if i not in self.chunks)
                return RxResult(
                    reply_packet=build_control_packet(MSG_NACK, sid, missing_seq, self.total_packets),
                    completed=False,
                    error=f"缺少前置分包 #{missing_seq}，已拒绝确认并请求重传",
                    session_id=sid,
                    received_packets=len(self.chunks),
                    total_packets=self.total_packets,
                    seq=seq,
                    flags=flags,
                    stream_digest21=pkt_digest21,
                    payload_bytes=payload,
                )
            return RxResult(
                reply_packet=build_control_packet(MSG_ACK, sid, seq, self.total_packets),
                completed=False,
                session_id=sid,
                received_packets=len(self.chunks),
                total_packets=self.total_packets,
                seq=seq,
                flags=flags,
                stream_digest21=pkt_digest21,
                payload_bytes=payload,
            )

        # 全部包到齐：按序号拼装并做整包 .mandom CRC16（含 MCKP）与可选 v1.1 摘要终检
        assembled = b"".join(self.chunks[i] for i in range(self.total_packets))
        if self.expected_digest21 is not None:
            actual_d21 = compute_stream_digest21(assembled)
            if actual_d21 != self.expected_digest21:
                self.finished = False
                return RxResult(
                    reply_packet=build_control_packet(MSG_ABORT, sid, seq, self.total_packets),
                    completed=False,
                    error=(
                        f"整包 21-bit 摘要不匹配（期望 0x{self.expected_digest21:06X}，"
                        f"实际 0x{actual_d21:06X}），已阻止清空车端"
                    ),
                    session_id=sid,
                    received_packets=len(self.chunks),
                    total_packets=self.total_packets,
                    seq=seq,
                    flags=flags,
                    stream_digest21=pkt_digest21,
                    payload_bytes=payload,
                )

        try:
            decode_mandom(assembled)
        except Exception as exc:
            self.finished = False
            return RxResult(
                reply_packet=build_control_packet(MSG_ABORT, sid, seq, self.total_packets),
                completed=False,
                error=f"整包 .mandom 完整性校验失败（已阻止清空车端）: {exc}",
                session_id=sid,
                received_packets=len(self.chunks),
                total_packets=self.total_packets,
                seq=seq,
                flags=flags,
                stream_digest21=pkt_digest21,
                payload_bytes=payload,
            )

        self.finished = True
        final_ack = build_control_packet(MSG_ACK, sid, 0xFFFF, self.total_packets, self.expected_digest21)
        return RxResult(
            reply_packet=None if self.defer_final_ack else final_ack,
            final_ack_packet=final_ack,
            completed=True,
            mandom_bytes=assembled,
            session_id=sid,
            received_packets=len(self.chunks),
            total_packets=self.total_packets,
            seq=seq,
            flags=flags,
            stream_digest21=pkt_digest21,
            payload_bytes=payload,
        )


class StreamDeframer:
    """
    USB CDC / UART 字节流拆包与粘包解析器：
    将任意分片或粘连的原始字节流准确切分为完整的 "MXPT" 数据包。
    """

    def __init__(self, max_payload: int = 128, partial_timeout: float = 0.5) -> None:
        self._buf = bytearray()
        self.max_payload = max_payload
        self.partial_timeout = partial_timeout
        self._last_byte = 0.0
        self.errors = 0
        self.resyncs = 0
        self._recovering = False

    def _reject(self) -> None:
        del self._buf[:1]
        self.errors += 1
        self._recovering = True

    def feed(self, chunk: bytes, *, now: Optional[float] = None) -> list[bytes]:
        now = time.monotonic() if now is None else now
        if self._buf and now - self._last_byte >= self.partial_timeout:
            self._reject()
        if chunk:
            self._last_byte = now
            self._buf.extend(chunk)
        packets = []
        while self._buf:
            idx = self._buf.find(PKT_MAGIC)
            if idx < 0:
                # 仅保留可能跨分片的前缀。
                keep = next((i for i in (3, 2, 1) if self._buf.endswith(PKT_MAGIC[:i])), 0)
                del self._buf[:len(self._buf) - keep]
                break
            del self._buf[:idx]
            if len(self._buf) < PKT_HDR_STRUCT.size:
                break
            _, kind, _, _, seq, total, plen, _ = PKT_HDR_STRUCT.unpack_from(self._buf)
            if kind == MSG_DATA:
                valid = 0 < plen <= self.max_payload and seq < total <= 65000
            else:
                valid = kind in (MSG_ACK, MSG_NACK, MSG_ABORT) and plen == 0
            if not valid:
                self._reject()
                continue
            end = PKT_OVERHEAD + plen
            if len(self._buf) < end:
                break
            pkt = bytes(self._buf[:end])
            if crc16_ccitt(pkt[:-2]) != PKT_FOOTER_STRUCT.unpack_from(pkt, end - 2)[0]:
                packets.append(pkt)  # 通知上层回复 NACK，但不按损坏的长度跳过下一包。
                self._reject()
                continue
            if self._recovering:
                self.resyncs += 1
                self._recovering = False
            packets.append(pkt)
            del self._buf[:end]
        return packets
