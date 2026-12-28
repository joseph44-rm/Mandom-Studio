"""验证 C 端 MandomExporter_t 导出的真实 MXPT 分包流与 Python ReliableStreamReceiver 互通。"""

from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
TEST_OUT_DIR = Path(os.environ.get("MANDOM_TEST_OUT_DIR") or (ROOT_DIR / "tests"))
sys.path.insert(0, str(ROOT_DIR / "studio"))

from blackbox_codec import decode_mandom
from reliable_rx import ReliableStreamReceiver, StreamDeframer, MSG_ACK, MSG_NACK, MSG_ABORT, PKT_HDR_STRUCT


def _read_dumped_packets(path: Path) -> list[bytes]:
    raw = path.read_bytes()
    pkts = []
    off = 0
    while off + 2 <= len(raw):
        (plen,) = struct.unpack_from("<H", raw, off)
        off += 2
        pkts.append(raw[off:off + plen])
        off += plen
    return pkts


def _dedupe_by_seq(pkts: list[bytes]) -> list[bytes]:
    by_seq = {}
    for p in pkts:
        _, _, _, _, seq, _, _, _ = PKT_HDR_STRUCT.unpack_from(p, 0)
        by_seq[seq] = p
    return [by_seq[k] for k in sorted(by_seq)]


def main() -> None:
    # 1. V1.0 + MCKP Checkpoint 真实分包流（含模拟位翻转 NACK、重复包幂等）
    v1_pkts_all = _read_dumped_packets(TEST_OUT_DIR / "export_v1_packets.bin")
    v1_pkts = _dedupe_by_seq(v1_pkts_all)
    rx = ReliableStreamReceiver()

    # 先模拟第 0 包位翻转 -> 必须回 NACK
    bad = bytearray(v1_pkts[0])
    bad[20] ^= 0x5A
    res_bad = rx.feed_packet(bytes(bad))
    assert not res_bad.completed and res_bad.reply_packet is not None
    assert res_bad.reply_packet[4] == MSG_NACK

    # 正常喂入第 0 包并重复喂一次 -> 幂等回 ACK
    r0 = rx.feed_packet(v1_pkts[0])
    assert r0.reply_packet[4] == MSG_ACK
    r0_dup = rx.feed_packet(v1_pkts[0])
    assert r0_dup.reply_packet[4] == MSG_ACK and r0_dup.received_packets == 1

    final_res = None
    for p in v1_pkts[1:]:
        final_res = rx.feed_packet(p)
    assert final_res is not None and final_res.completed and final_res.mandom_bytes is not None
    # 末包整包 ACK 必须是 seq == 0xFFFF
    _, _, _, _, ack_seq, _, _, _ = PKT_HDR_STRUCT.unpack_from(final_res.reply_packet, 0)
    assert ack_seq == 0xFFFF

    hdr, frms = decode_mandom(final_res.mandom_bytes)
    assert hdr.scene_name == "可靠导出V1"
    assert len(frms) == 6 and hdr.trigger_index == 5
    assert hdr.checkpoints is not None and len(hdr.checkpoints) == 1 and hdr.checkpoints[0].integral == 12.5
    print(f"[PASS] V1.0 + MCKP 可靠分包重组与 CRC16 校验通过（{len(v1_pkts)} 包）")

    # 2. V2.0 自描述格式真实分包流
    v2_pkts = _dedupe_by_seq(_read_dumped_packets(TEST_OUT_DIR / "export_v2_packets.bin"))
    rx2 = ReliableStreamReceiver()
    res2 = None
    for p in v2_pkts:
        res2 = rx2.feed_packet(p)
    assert res2 is not None and res2.completed and res2.mandom_bytes is not None
    vhdr, vfrms = decode_mandom(res2.mandom_bytes)
    assert vhdr.version == 0x0200 and vhdr.scene_name == "V2可靠导出" and len(vfrms) == 1
    print(f"[PASS] V2.0 可靠分包重组与 CRC16 校验通过（{len(v2_pkts)} 包）")

    # 3. 模拟中断重传 + 整包损坏 -> 必须发 ABORT 严禁回完成 ACK
    rx3 = ReliableStreamReceiver()
    rx3.feed_packet(v1_pkts[0])  # 旧会话残片
    bad_stream = bytearray(final_res.mandom_bytes)
    bad_stream[100] ^= 0xFF
    from reliable_rx import PKT_FOOTER_STRUCT
    from blackbox_codec import crc16_ccitt
    # 用新会话 ID 构造篡改整包 CRC 但单包 CRC 合法的分包
    bad_hdr = PKT_HDR_STRUCT.pack(b"MXPT", 1, 3, 99, 0, 1, len(bad_stream), 0)
    bad_pkt = bad_hdr + bytes(bad_stream) + PKT_FOOTER_STRUCT.pack(crc16_ccitt(bad_hdr + bytes(bad_stream)))
    res3 = rx3.feed_packet(bad_pkt)
    assert not res3.completed and res3.reply_packet[4] == MSG_ABORT
    print("[PASS] 整包校验失败时正确回传 ABORT，阻止清空车端冻结数据")
    # 4. 模拟 PC 在末包到达前重启（仅收到最后一个包）-> 绝不能回普通 ACK，必须回 NACK(0) 请求缺包！
    rx_restart = ReliableStreamReceiver()
    res_last_only = rx_restart.feed_packet(v1_pkts[-1])
    assert not res_last_only.completed and res_last_only.reply_packet is not None
    assert res_last_only.reply_packet[4] == MSG_NACK
    _, _, _, _, req_seq, _, _, _ = PKT_HDR_STRUCT.unpack_from(res_last_only.reply_packet, 0)
    assert req_seq == 0

    # 5. 模拟 USB CDC / UART 拆包与粘包字节流解析 + 最终 ACK 丢失后的幂等重传
    merged = b"GARBAGE" + b"".join(v1_pkts)
    deframer = StreamDeframer()
    recovered = []
    for i in range(0, len(merged), 17):
        recovered.extend(deframer.feed(merged[i:i + 17]))
    assert len(recovered) == len(v1_pkts)
    rx_idem = ReliableStreamReceiver()
    for p in recovered:
        r_tmp = rx_idem.feed_packet(p)
    assert r_tmp.completed
    # 重发末包 -> 幂等再次返回完成 ACK(0xFFFF)
    r_dup_last = rx_idem.feed_packet(recovered[-1])
    assert r_dup_last.completed and r_dup_last.reply_packet[4] == MSG_ACK
    _, _, _, _, dup_ack_seq, _, _, _ = PKT_HDR_STRUCT.unpack_from(r_dup_last.reply_packet, 0)
    assert dup_ack_seq == 0xFFFF
    print("[PASS] PC 重启末包防护 / 字节流拆包粘包 / 末包完成 ACK 幂等重传全部通过")

    print("=== 可靠导出 PC 端重组互通测试全部通过 ===")


if __name__ == "__main__":
    main()
