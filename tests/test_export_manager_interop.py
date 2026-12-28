"""真实 C 导出状态机 (mandom_export.c) + Python SerialCaptureManager + 模拟串口全链路可靠性与互通测试。

覆盖核心场景：
一、整包确认必须晚于可恢复文件落盘：
  1. 807 包真实样本落盘抛出磁盘已满 (ENOSPC) / 权限不足 (EACCES) / 原子改名失败 -> 完成 ACK 数为 0，车端禁止清空，事件顺序严格可观测；
  2. 取消自动保存 (auto_save=False) -> 不发完成 ACK，发送 ABORT 避免车端死等，内存暂存可通过 save_pending() 恢复落盘；
  3. 串口写超时与短写 (< 18B) -> 绝不伪报成功日志，不累加完成次数，待重传末包恢复后补发确认且不重复写盘；
  4. 正常成功时事件顺序为 reassembled -> verified -> persisted -> final_ack_sent -> completed，落盘内容与原文件字节完全一致。

二、末包重传、会话恢复与真实 C 状态机互通：
  5. 完成 ACK 在链路丢失 + 重复末包 -> 仅幂等重发 ACK(0xFFFF)，不重复落盘、不增加完成次数、不再次推进跳转序号；
  6. PC 中途重启 -> 新接收管理器收到中间包立即回 NACK(0)，真实 C 状态机退回 seq=0 完整重传并校验落盘；
  7. 错误会话控制帧 -> C 状态机严格忽略非当前 session_id 的 ACK(0xFFFF)/NACK/ABORT；
  8. 相同末包但前文不同（含 v1.1 整包摘要冲突 & 旧版 v1.0 无摘要孤立末包） -> 拒绝完成确认并回 ABORT，保留车端原件；
  9. 有界已保存会话记录淘汰机制（防内存无限增长）。
"""

from __future__ import annotations

import ctypes
import errno
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, List, Optional

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "studio"))

from blackbox_codec import (
    MandomCheckpoint,
    MandomFrame,
    MandomHeader,
    encode_mandom,
)
from compiler_sandbox import find_c_compiler
from reliable_rx import (
    MSG_ABORT,
    MSG_ACK,
    MSG_NACK,
    PKT_HDR_STRUCT,
    build_control_packet,
    compute_stream_digest21,
    pack_stream_packets,
)
from serial_receiver import SerialCaptureManager


def _parse_ctrl_frames(raw_tx: bytes) -> List[tuple[int, int, int]]:
    """解析 PC 写回串口的 18 字节控制帧列表 -> [(msg_type, session_id, seq), ...]。"""
    assert len(raw_tx) % 18 == 0, f"控制帧字节数不是 18 的整数倍: {len(raw_tx)}"
    out: List[tuple[int, int, int]] = []
    for off in range(0, len(raw_tx), 18):
        _, mtype, _, sid, seq, _, _, _ = PKT_HDR_STRUCT.unpack_from(raw_tx, off)
        out.append((mtype, sid, seq))
    return out


class _ScriptedSerial:
    """支持注入写超时、短写以及双向队列通信的模拟串口。"""

    def __init__(
        self,
        initial_rx: Optional[List[bytes]] = None,
        on_write: Optional[Callable[[bytes, int], Optional[int]]] = None,
    ) -> None:
        self.rx_queue: "queue.Queue[bytes]" = queue.Queue()
        for ch in (initial_rx or []):
            self.rx_queue.put(ch)
        self._on_write = on_write
        self._write_calls = 0
        self._closed = False
        self.tx_bytes = bytearray()
        self._lock = threading.Lock()

    @property
    def in_waiting(self) -> int:
        return 256 if not self.rx_queue.empty() else 0

    def push_rx(self, data: bytes) -> None:
        self.rx_queue.put(data)

    def read(self, size: int = 256) -> bytes:
        if self._closed:
            return b""
        try:
            return self.rx_queue.get(timeout=0.02)
        except queue.Empty:
            return b""

    def write(self, data: bytes) -> int:
        with self._lock:
            self._write_calls += 1
            call_no = self._write_calls
        if self._on_write is not None:
            override = self._on_write(bytes(data), call_no)
            if override is not None:
                # 模拟短写：只写入前 override 个字节
                with self._lock:
                    self.tx_bytes.extend(data[:override])
                return override
        with self._lock:
            self.tx_bytes.extend(data)
        return len(data)

    def wait_for_reply(self) -> None:
        # 真实接收线程完成一轮处理后才推进模拟时钟。故障注入仍由调用方丢弃指定回包。
        assert _wait_until(lambda: len(self.all_tx_copy()) >= 18), "接收线程未回传完整控制帧"

    def pop_tx_packets(self) -> List[bytes]:
        with self._lock:
            out: List[bytes] = []
            while len(self.tx_bytes) >= 18:
                out.append(bytes(self.tx_bytes[:18]))
                del self.tx_bytes[:18]
            return out

    def all_tx_copy(self) -> bytes:
        with self._lock:
            return bytes(self.tx_bytes)

    def close(self) -> None:
        self._closed = True


def _wait_until(pred: Callable[[], bool], timeout_s: float = 4.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


# =====================================================================
# 一、807 包样本：持久化早于完成确认、失败保护、取消自动保存、短写/超时
# =====================================================================
def test_persistence_before_final_ack_and_failures() -> None:
    src_bytes = (ROOT_DIR / "samples" / "robocon_catapult_v2.mandom").read_bytes()
    pkts_807 = pack_stream_packets(src_bytes, session_id=11, max_payload=128, include_digest=True)
    assert len(pkts_807) == 807, f"期望 807 包，实际 {len(pkts_807)}"

    # 1A. 模拟磁盘已满 (ENOSPC)
    with tempfile.TemporaryDirectory() as tmp:
        ser = _ScriptedSerial(pkts_807)
        mgr = SerialCaptureManager(captures_dir=Path(tmp), serial_factory=lambda p, b: ser)

        def raise_disk_full(data: bytes, sid: int) -> Path:
            raise OSError(errno.ENOSPC, "No space left on device")

        mgr._save_mandom = raise_disk_full  # type: ignore[method-assign]
        mgr.start("COM_ENOSPC", 921600, auto_save=True)
        assert _wait_until(lambda: "persist_failed" in mgr.get_status()["events"])
        st = mgr.stop()

        ctrls = _parse_ctrl_frames(ser.all_tx_copy())
        final_acks = [c for c in ctrls if c[0] == MSG_ACK and c[2] == 0xFFFF]
        aborts = [c for c in ctrls if c[0] == MSG_ABORT]
        assert len(final_acks) == 0, f"磁盘已满时完成 ACK 必须为 0，实际: {final_acks}"
        assert len(aborts) == 1, "保存失败时应发送 ABORT 通知车端停止等待并保留原件"
        assert st["completed_count"] == 0 and st["final_ack_sent_count"] == 0 and st["persisted_count"] == 0
        assert st["events"][-4:] == ["reassembled", "verified", "persist_failed", "abort_sent"]
        assert len(list(Path(tmp).glob("*"))) == 0
        assert not any("已回传 ACK(0xFFFF)" in lg for lg in st["logs"]), "禁止记录虚假的完成确认日志"

    # 1B. 模拟权限不足 (EACCES / PermissionError) 与原子改名失败（且不得遗留 .part 半成品）
    for err_label, fail_mode in [("permission", "open"), ("rename", "replace")]:
        with tempfile.TemporaryDirectory() as tmp:
            ser = _ScriptedSerial(pkts_807)
            mgr = SerialCaptureManager(captures_dir=Path(tmp), serial_factory=lambda p, b: ser)
            if fail_mode == "replace":
                def bad_replace(src_p: Path, dst_p: Path) -> None:
                    raise PermissionError(errno.EACCES, "拒绝访问：原子改名失败")
                mgr._replace_file = bad_replace  # type: ignore[method-assign]
            else:
                def bad_perm(data: bytes, sid: int) -> Path:
                    raise PermissionError(errno.EACCES, "目录无写入权限")
                mgr._save_mandom = bad_perm  # type: ignore[method-assign]

            mgr.start(f"COM_{err_label}", 921600, auto_save=True)
            assert _wait_until(lambda: "persist_failed" in mgr.get_status()["events"])
            st = mgr.stop()

            ctrls = _parse_ctrl_frames(ser.all_tx_copy())
            assert not any(c[0] == MSG_ACK and c[2] == 0xFFFF for c in ctrls)
            assert st["completed_count"] == 0
            # 确保临时 .part 文件已被彻底清理，没有任何半成品残留
            assert list(Path(tmp).glob("*")) == [], f"不应遗留任何半成品文件: {list(Path(tmp).glob('*'))}"

    # 1C. 取消自动保存 (auto_save=False) -> 不发完成 ACK、发 ABORT 防止车端无限等待、支持手动 save_pending()
    with tempfile.TemporaryDirectory() as tmp:
        ser = _ScriptedSerial(pkts_807)
        mgr = SerialCaptureManager(captures_dir=Path(tmp), serial_factory=lambda p, b: ser)
        mgr.start("COM_NO_AUTOSAVE", 921600, auto_save=False)
        assert _wait_until(lambda: "unpersisted_hold" in mgr.get_status()["events"])
        st = mgr.stop()

        ctrls = _parse_ctrl_frames(ser.all_tx_copy())
        assert not any(c[0] == MSG_ACK and c[2] == 0xFFFF for c in ctrls), "无可恢复磁盘副本时严禁发送完成 ACK"
        assert any(c[0] == MSG_ABORT for c in ctrls), "应立即回传 ABORT 让车端退出等待并保留冻结数据"
        assert st["completed_count"] == 0 and st["has_unsaved_buffer"] is True
        assert st["events"][-4:] == ["reassembled", "verified", "unpersisted_hold", "abort_sent"]

        # 用户随后手动将内存暂存落盘
        st_saved = mgr.save_pending()
        assert st_saved["persisted_count"] == 1 and st_saved["has_unsaved_buffer"] is False
        saved_path = Path(tmp) / st_saved["latest_file"]
        assert saved_path.read_bytes() == src_bytes

    # 1D. 正常成功 + 严格事件顺序 + 重复第 807 包幂等重传确认
    with tempfile.TemporaryDirectory() as tmp:
        write_order: List[str] = []

        def track_write(data: bytes, _n: int) -> Optional[int]:
            _, mt, _, _, seq, _, _, _ = PKT_HDR_STRUCT.unpack_from(data, 0)
            if mt == MSG_ACK and seq == 0xFFFF:
                # 断言写出 ACK(0xFFFF) 的这一刻，最终 .mandom 文件已经完整存在于磁盘上！
                files_now = list(Path(tmp).glob("*.mandom"))
                assert len(files_now) == 1 and files_now[0].read_bytes() == src_bytes, "发送完成 ACK 时文件尚未完整落盘！"
                write_order.append("wire_final_ack")
            return None

        ser = _ScriptedSerial(pkts_807, on_write=track_write)
        mgr = SerialCaptureManager(captures_dir=Path(tmp), serial_factory=lambda p, b: ser, max_saved_sessions=3)
        orig_save = mgr._save_mandom

        def tracked_save(data: bytes, sid: int) -> Path:
            p = orig_save(data, sid)
            write_order.append("disk_persisted")
            return p

        mgr._save_mandom = tracked_save  # type: ignore[method-assign]
        mgr.start("COM_OK", 921600, auto_save=True)
        assert _wait_until(lambda: mgr.get_status()["completed_count"] == 1)

        st1 = mgr.get_status()
        assert write_order == ["disk_persisted", "wire_final_ack"]
        assert st1["events"][-5:] == ["reassembled", "verified", "persisted", "final_ack_sent", "completed"]
        assert len(st1["files"]) == 1

        # 再喂入一次相同末包（模拟完成 ACK 丢失后车端重传第 807 包）
        ser.push_rx(pkts_807[-1])
        assert _wait_until(lambda: mgr.get_status()["final_ack_sent_count"] == 2)
        st2 = mgr.stop()

        assert st2["persisted_count"] == 1, "重复末包不得重复落盘"
        assert st2["completed_count"] == 1, "重复末包不得增加完成次数"
        assert st2["latest_seq_id"] == 1, "重复末包不得再次触发前端跳转序号"
        assert len(list(Path(tmp).glob("*.mandom"))) == 1
        ctrls = _parse_ctrl_frames(ser.all_tx_copy())
        final_acks = [c for c in ctrls if c == (MSG_ACK, 11, 0xFFFF)]
        assert len(final_acks) == 2, f"应共发出 2 次 ACK(0xFFFF)，实际 {len(final_acks)}"

    print("[PASS] 一、807 包落盘早于完成确认 / 磁盘满 / 权限与改名失败 / 取消自动保存 / 重复末包幂等 测试全部通过")


# =====================================================================
# 二、编译真实 C 导出状态机 (mandom_export.c) 与 Python 管理器全场景互通
# =====================================================================
_C_HARNESS_SRC = r"""
#include "mandom_export.h"
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#define HARNESS_API __declspec(dllexport)
#else
#define HARNESS_API __attribute__((visibility("default")))
#endif

typedef struct {
    MandomBlackbox_t   bb;
    MandomFrame_t      frames[64];
    MandomCheckpoint_t ckpts[6];
    uint32_t           ckpt_count;
    MandomExporter_t   exp;
    uint8_t            tx_buf[MANDOM_PKT_OVERHEAD + 128];
    uint8_t            out_wire[256];
    uint32_t           out_len;
    int                has_out;
} HarnessNode_t;

static MandomTxStatus_t harness_send_cb(const uint8_t *buf, size_t len, void *ctx)
{
    HarnessNode_t *n = (HarnessNode_t *)ctx;
    if (len > sizeof(n->out_wire)) return MANDOM_TX_ERROR;
    memcpy(n->out_wire, buf, len);
    n->out_len = (uint32_t)len;
    n->has_out = 1;
    return MANDOM_TX_OK;
}

HARNESS_API HarnessNode_t *Harness_Create(float first_target, uint32_t frame_count, uint32_t ckpt_count)
{
    HarnessNode_t *n = (HarnessNode_t *)calloc(1, sizeof(HarnessNode_t));
    if (!n) return NULL;
    if (frame_count > 64u) frame_count = 64u;
    if (ckpt_count > 6u) ckpt_count = 6u;

    Mandom_Init(&n->bb, n->frames, 64u, 0u, 1000u, MANDOM_ROBOT_GIMBAL_1AXIS, "C状态机互通");
    for (uint32_t i = 0; i < frame_count; ++i) {
        MandomFrame_t f;
        memset(&f, 0, sizeof(f));
        f.timestamp_us = i * 1000u;
        f.target  = (i == 0u) ? first_target : 20.0f;
        f.measure = (float)i * 0.5f;
        f.cmd_out = 500.0f + (float)i * 10.0f;
        Mandom_PushAndTrigger(
            &n->bb, &f,
            (i + 1u == frame_count) ? MANDOM_FAULT_OVERCURRENT : 0u,
            (i + 1u == frame_count) ? MANDOM_TRIG_OVERCURRENT : MANDOM_TRIG_NONE
        );
    }

    n->ckpt_count = ckpt_count;
    for (uint32_t c = 0; c < ckpt_count; ++c) {
        memset(&n->ckpts[c], 0, sizeof(MandomCheckpoint_t));
        n->ckpts[c].magic[0] = 'M';
        n->ckpts[c].magic[1] = 'C';
        n->ckpts[c].magic[2] = 'K';
        n->ckpts[c].magic[3] = 'P';
        n->ckpts[c].timestamp_us = c * 10000u;
        n->ckpts[c].integral = 3.25 + (double)c;
    }

    MandomExportConfig_t cfg = MandomExport_DefaultConfig();
    cfg.max_payload    = 128u;
    cfg.max_retries    = 4u;
    cfg.ack_timeout_ms = 50u;
    cfg.tx_timeout_ms  = 50u;
    cfg.busy_retry_ms  = 2u;
    MandomExport_Init(&n->exp, n->tx_buf, sizeof(n->tx_buf), harness_send_cb, n, &cfg);
    return n;
}

HARNESS_API void Harness_Destroy(HarnessNode_t *n) { free(n); }
HARNESS_API int Harness_Start(HarnessNode_t *n, uint32_t now_ms)
{
    return MandomExport_StartV1(&n->exp, &n->bb, n->ckpt_count ? n->ckpts : NULL, n->ckpt_count, now_ms);
}
HARNESS_API int Harness_PollAndPopTx(HarnessNode_t *n, uint32_t now_ms, uint8_t *dst, uint32_t *out_len)
{
    n->has_out = 0;
    int st = (int)MandomExport_Poll(&n->exp, now_ms);
    if (n->has_out) {
        memcpy(dst, n->out_wire, n->out_len);
        *out_len = n->out_len;
        MandomExport_OnTxComplete(&n->exp, now_ms + 1u);
    } else {
        *out_len = 0u;
    }
    return st;
}
HARNESS_API int Harness_FeedRx(HarnessNode_t *n, const uint8_t *buf, uint32_t len, uint32_t now_ms)
{
    return MandomExport_OnRxPacket(&n->exp, buf, (size_t)len, now_ms);
}
HARNESS_API int Harness_GetState(HarnessNode_t *n) { return (int)n->exp.state; }
HARNESS_API uint16_t Harness_GetSessionId(HarnessNode_t *n) { return n->exp.session_id; }
HARNESS_API uint16_t Harness_GetCurSeq(HarnessNode_t *n) { return n->exp.cur_seq; }
HARNESS_API uint16_t Harness_GetTotalPkts(HarnessNode_t *n) { return n->exp.total_packets; }
HARNESS_API int Harness_CanReset(HarnessNode_t *n) { return MandomExport_CanReset(&n->exp); }
HARNESS_API int Harness_TryReset(HarnessNode_t *n) { return MandomExport_ResetV1IfConfirmed(&n->exp, &n->bb); }
HARNESS_API int Harness_IsFrozen(HarnessNode_t *n) { return Mandom_IsFrozen(&n->bb); }
"""

MANDOM_EXP_DONE = 4
MANDOM_EXP_FAILED = 5


def _compile_c_harness(tmp_dir: Path) -> ctypes.CDLL:
    cc = find_c_compiler()
    assert cc is not None, "未找到可用的 C 编译器"
    src_file = tmp_dir / "c_export_harness.c"
    ext = ".dll" if sys.platform == "win32" else ".so"
    lib_file = tmp_dir / f"c_export_harness{ext}"
    src_file.write_text(_C_HARNESS_SRC, encoding="utf-8")

    sdk_dir = ROOT_DIR / "sdk" / "c"
    cmd = [
        cc, "-std=c99", "-O2", "-shared", "-Wall", "-Wextra", "-Werror",
        f"-I{sdk_dir}",
        str(sdk_dir / "mandom_blackbox.c"),
        str(sdk_dir / "mandom_schema.c"),
        str(sdk_dir / "mandom_export.c"),
        str(src_file),
        "-o", str(lib_file),
    ]
    if sys.platform != "win32":
        cmd.insert(4, "-fPIC")
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"编译 C 导出状态机失败:\n{res.stderr or res.stdout}"

    lib = ctypes.CDLL(str(lib_file))
    lib.Harness_Create.argtypes = [ctypes.c_float, ctypes.c_uint32, ctypes.c_uint32]
    lib.Harness_Create.restype = ctypes.c_void_p
    lib.Harness_Destroy.argtypes = [ctypes.c_void_p]
    lib.Harness_Start.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    lib.Harness_Start.restype = ctypes.c_int
    lib.Harness_PollAndPopTx.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint8), ctypes.POINTER(ctypes.c_uint32)
    ]
    lib.Harness_PollAndPopTx.restype = ctypes.c_int
    lib.Harness_FeedRx.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint8), ctypes.c_uint32, ctypes.c_uint32]
    lib.Harness_FeedRx.restype = ctypes.c_int
    lib.Harness_GetState.argtypes = [ctypes.c_void_p]
    lib.Harness_GetState.restype = ctypes.c_int
    lib.Harness_GetSessionId.argtypes = [ctypes.c_void_p]
    lib.Harness_GetSessionId.restype = ctypes.c_uint16
    lib.Harness_GetCurSeq.argtypes = [ctypes.c_void_p]
    lib.Harness_GetCurSeq.restype = ctypes.c_uint16
    lib.Harness_GetTotalPkts.argtypes = [ctypes.c_void_p]
    lib.Harness_GetTotalPkts.restype = ctypes.c_uint16
    lib.Harness_CanReset.argtypes = [ctypes.c_void_p]
    lib.Harness_CanReset.restype = ctypes.c_int
    lib.Harness_TryReset.argtypes = [ctypes.c_void_p]
    lib.Harness_TryReset.restype = ctypes.c_int
    lib.Harness_IsFrozen.argtypes = [ctypes.c_void_p]
    lib.Harness_IsFrozen.restype = ctypes.c_int
    return lib


def test_real_c_exporter_and_python_manager_interop() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as build_tmp:
        lib = _compile_c_harness(Path(build_tmp))
        pkt_buf = (ctypes.c_uint8 * 256)()
        out_len = ctypes.c_uint32(0)

        def feed_ctrl(node: int, pkt: bytes, now_ms: int) -> None:
            arr = (ctypes.c_uint8 * len(pkt)).from_buffer_copy(pkt)
            lib.Harness_FeedRx(node, arr, len(pkt), now_ms)

        # -----------------------------------------------------------------
        # 场景 1 & 4：错误会话过滤 + 完成 ACK 在链路中丢失 -> 车端超时重传末包 -> 幂等补回 ACK(0xFFFF)
        # -----------------------------------------------------------------
        with tempfile.TemporaryDirectory() as cap_dir:
            ser = _ScriptedSerial()
            mgr = SerialCaptureManager(captures_dir=Path(cap_dir), serial_factory=lambda p, b: ser)
            # 模拟 Windows 忙碌时 fsync 超过旧测试中的固定等待时间。
            save = mgr._save_mandom

            def slow_save(*args, **kwargs):
                time.sleep(0.1)
                return save(*args, **kwargs)

            mgr._save_mandom = slow_save
            mgr.start("COM_C_LOST_ACK", 921600, auto_save=True)

            node = lib.Harness_Create(15.0, 20, 4)
            assert lib.Harness_Start(node, 0) == 0
            sid = lib.Harness_GetSessionId(node)
            now_ms = 0

            # 注入错误会话号 (sid + 99) 的伪造完成 ACK / ABORT，C 状态机必须忽略
            wrong_ack = build_control_packet(MSG_ACK, sid + 99, 0xFFFF, 10)
            wrong_abort = build_control_packet(MSG_ABORT, sid + 99, 0, 10)
            feed_ctrl(node, wrong_ack, now_ms)
            feed_ctrl(node, wrong_abort, now_ms)
            assert lib.Harness_CanReset(node) == 0 and lib.Harness_IsFrozen(node) == 1

            dropped_first_final_ack = False
            while lib.Harness_GetState(node) not in (MANDOM_EXP_DONE, MANDOM_EXP_FAILED) and now_ms < 4000:
                lib.Harness_PollAndPopTx(node, now_ms, pkt_buf, ctypes.byref(out_len))
                if out_len.value > 0:
                    raw_pkt = bytes(pkt_buf[:out_len.value])
                    # 切成碎片推入串口以同时覆盖拆包
                    ser.push_rx(raw_pkt[:9])
                    ser.push_rx(raw_pkt[9:])
                    ser.wait_for_reply()
                for reply in ser.pop_tx_packets():
                    _, mt, _, _, rseq, _, _, _ = PKT_HDR_STRUCT.unpack_from(reply, 0)
                    if mt == MSG_ACK and rseq == 0xFFFF and not dropped_first_final_ack:
                        # 模拟第一次整包完成 ACK 在串口链路丢失！
                        dropped_first_final_ack = True
                        continue
                    feed_ctrl(node, reply, now_ms + 2)
                now_ms += 20

            st = mgr.stop()
            assert dropped_first_final_ack, "未能模拟丢弃首次完成 ACK"
            assert lib.Harness_GetState(node) == MANDOM_EXP_DONE
            assert lib.Harness_CanReset(node) == 1
            assert lib.Harness_TryReset(node) == 0
            assert lib.Harness_IsFrozen(node) == 0
            assert st["persisted_count"] == 1 and st["completed_count"] == 1 and st["final_ack_sent_count"] == 2
            assert len(list(Path(cap_dir).glob("*.mandom"))) == 1
            lib.Harness_Destroy(node)

        # -----------------------------------------------------------------
        # 场景 2：PC 中途重启 -> 新管理器收到中间包回 NACK(0) -> C 状态机退回 seq=0 完整重传并成功落盘
        # -----------------------------------------------------------------
        with tempfile.TemporaryDirectory() as cap_dir1, tempfile.TemporaryDirectory() as cap_dir2:
            ser1 = _ScriptedSerial()
            mgr1 = SerialCaptureManager(captures_dir=Path(cap_dir1), serial_factory=lambda p, b: ser1)
            mgr1.start("COM_PC_BOOT1", 921600, auto_save=True)

            node = lib.Harness_Create(33.0, 24, 2)
            assert lib.Harness_Start(node, 0) == 0
            total_pkts = lib.Harness_GetTotalPkts(node)
            assert total_pkts >= 10
            now_ms = 0

            # 先向 PC #1 发送前 4 包
            while lib.Harness_GetCurSeq(node) < 4 and now_ms < 1000:
                lib.Harness_PollAndPopTx(node, now_ms, pkt_buf, ctypes.byref(out_len))
                if out_len.value > 0:
                    ser1.push_rx(bytes(pkt_buf[:out_len.value]))
                    ser1.wait_for_reply()
                for reply in ser1.pop_tx_packets():
                    feed_ctrl(node, reply, now_ms + 1)
                now_ms += 10
            mgr1.stop()
            assert list(Path(cap_dir1).glob("*.mandom")) == [], "中途重启前不应存在完成文件"
            assert lib.Harness_CanReset(node) == 0

            # PC 重启：全新 SerialCaptureManager #2 接管串口，此时 C 端正发送 seq=4
            ser2 = _ScriptedSerial()
            mgr2 = SerialCaptureManager(captures_dir=Path(cap_dir2), serial_factory=lambda p, b: ser2)
            mgr2.start("COM_PC_BOOT2", 921600, auto_save=True)

            saw_rewind_to_zero = False
            while lib.Harness_GetState(node) not in (MANDOM_EXP_DONE, MANDOM_EXP_FAILED) and now_ms < 5000:
                lib.Harness_PollAndPopTx(node, now_ms, pkt_buf, ctypes.byref(out_len))
                if out_len.value > 0:
                    ser2.push_rx(bytes(pkt_buf[:out_len.value]))
                    ser2.wait_for_reply()
                for reply in ser2.pop_tx_packets():
                    feed_ctrl(node, reply, now_ms + 1)
                    if lib.Harness_GetCurSeq(node) == 0:
                        saw_rewind_to_zero = True
                now_ms += 15

            st2 = mgr2.stop()
            assert saw_rewind_to_zero, "C 发送端收到 NACK(0) 后应退回 seq=0 重传"
            assert lib.Harness_GetState(node) == MANDOM_EXP_DONE
            assert st2["completed_count"] == 1 and len(st2["files"]) == 1
            lib.Harness_Destroy(node)

        # -----------------------------------------------------------------
        # 场景 3：相同末包但前文不同（设备重启复用 session_id=1 + 末尾 4 条 MCKP 快照使末包载荷完全相同！）
        # -----------------------------------------------------------------
        with tempfile.TemporaryDirectory() as cap_dir:
            ser = _ScriptedSerial()
            mgr = SerialCaptureManager(captures_dir=Path(cap_dir), serial_factory=lambda p, b: ser)
            mgr.start("COM_CONFLICT", 921600, auto_save=True)

            # C 节点 A (first_target=10.0) 与 C 节点 B (first_target=99.0)，两者末尾各有 5 条完全相同的 128B MCKP 快照（652B > 128B）
            node_a = lib.Harness_Create(10.0, 20, 5)
            node_b = lib.Harness_Create(99.0, 20, 5)
            assert lib.Harness_Start(node_a, 0) == 0
            assert lib.Harness_Start(node_b, 0) == 0
            assert lib.Harness_GetSessionId(node_a) == lib.Harness_GetSessionId(node_b) == 1
            assert lib.Harness_GetTotalPkts(node_a) == lib.Harness_GetTotalPkts(node_b)

            # 先完整导出节点 A 并确认落盘
            now_ms = 0
            a_last_payload = b""
            delayed_final = None
            while lib.Harness_GetState(node_a) != MANDOM_EXP_DONE and now_ms < 3000:
                lib.Harness_PollAndPopTx(node_a, now_ms, pkt_buf, ctypes.byref(out_len))
                if out_len.value > 0:
                    raw_a = bytes(pkt_buf[:out_len.value])
                    a_last_payload = raw_a[16:-2]
                    ser.push_rx(raw_a)
                    ser.wait_for_reply()
                for reply in ser.pop_tx_packets():
                    if PKT_HDR_STRUCT.unpack_from(reply)[4] == 0xFFFF:
                        delayed_final = reply
                    feed_ctrl(node_a, reply, now_ms + 1)
                now_ms += 10
            assert delayed_final and lib.Harness_CanReset(node_a) == 1
            assert _wait_until(lambda: mgr.get_status()["completed_count"] == 1)

            # 推进节点 B 到最后一包（模拟 B 的前置包在断线期间丢失，PC 只收到了 B 的末包！）
            b_last_pkt = b""
            now_b = 0
            total_b = lib.Harness_GetTotalPkts(node_b)
            while now_b < 3000:
                lib.Harness_PollAndPopTx(node_b, now_b, pkt_buf, ctypes.byref(out_len))
                if out_len.value > 0:
                    cur = lib.Harness_GetCurSeq(node_b)
                    raw_b = bytes(pkt_buf[:out_len.value])
                    if cur + 1 >= total_b:
                        b_last_pkt = raw_b
                        break
                    # 模拟内部推进到末包（不发给 PC）
                    fake_ack = build_control_packet(MSG_ACK, 1, cur, total_b)
                    feed_ctrl(node_b, fake_ack, now_b + 1)
                now_b += 10

            assert b_last_pkt, "未能获取节点 B 的末包"
            b_last_payload = b_last_pkt[16:-2]
            assert b_last_payload == a_last_payload, "测试前置条件：A 与 B 末包有效载荷必须字节级完全一致！"

            # 直接投递 A 在真实互通中收到的完成确认。同会话号、同包数、同末包，只有前文不同。
            state_b = lib.Harness_GetState(node_b)
            feed_ctrl(node_b, delayed_final, now_b + 2)
            assert lib.Harness_GetState(node_b) == state_b
            assert lib.Harness_CanReset(node_b) == 0 and lib.Harness_TryReset(node_b) == -1
            assert lib.Harness_IsFrozen(node_b) == 1

            # 将 B 的孤立末包发给已保存过会话 #1(A) 的 PC 管理器
            ser.push_rx(b_last_pkt)
            assert _wait_until(lambda: "session_conflict_aborted" in mgr.get_status()["events"])
            for reply in ser.pop_tx_packets():
                _, mt, _, _, rseq, _, _, _ = PKT_HDR_STRUCT.unpack_from(reply, 0)
                assert not (mt == MSG_ACK and rseq == 0xFFFF), "前文不同时严禁发送 ACK(0xFFFF)！"
                feed_ctrl(node_b, reply, now_b + 5)

            assert lib.Harness_GetState(node_b) == MANDOM_EXP_FAILED
            assert lib.Harness_CanReset(node_b) == 0
            assert lib.Harness_TryReset(node_b) == -1
            assert lib.Harness_IsFrozen(node_b) == 1, "冲突时车端必须保留节点 B 的冻结原件！"
            mgr.stop()
            lib.Harness_Destroy(node_a)
            lib.Harness_Destroy(node_b)

        # -----------------------------------------------------------------
        # 场景 4：旧版 v1.0 无摘要孤立重复末包兼容策略验证（无法证明前文一致 -> 回 ABORT 保原件）
        # -----------------------------------------------------------------
        with tempfile.TemporaryDirectory() as cap_dir:
            legacy_stream = (ROOT_DIR / "samples" / "robocon_catapult_v2.mandom").read_bytes()
            legacy_pkts = pack_stream_packets(legacy_stream, session_id=5, max_payload=128, include_digest=False)

            ser = _ScriptedSerial(legacy_pkts)
            mgr = SerialCaptureManager(captures_dir=Path(cap_dir), serial_factory=lambda p, b: ser)
            mgr.start("COM_LEGACY", 921600, auto_save=True)
            assert _wait_until(lambda: mgr.get_status()["completed_count"] == 1)
            ser.pop_tx_packets()

            # 再次发来无摘要的旧版末包 -> 管理器拒绝盲目回 ACK(0xFFFF)，回传 ABORT
            ser.push_rx(legacy_pkts[-1])
            assert _wait_until(lambda: "session_conflict_aborted" in mgr.get_status()["events"])
            replies = ser.pop_tx_packets()
            assert len(replies) == 1 and _parse_ctrl_frames(replies[0])[0][0] == MSG_ABORT
            mgr.stop()

        # -----------------------------------------------------------------
        # 场景 5：保存成功后回传 ACK(0xFFFF) 发生短写/写超时 -> 不伪报成功 -> 车端重传末包后补发确认且不重复写盘
        # -----------------------------------------------------------------
        with tempfile.TemporaryDirectory() as cap_dir:
            fail_final_ack_once = {"armed": True}

            def short_write_on_final_ack(data: bytes, _call_no: int) -> Optional[int]:
                _, mt, _, _, seq, _, _, _ = PKT_HDR_STRUCT.unpack_from(data, 0)
                if mt == MSG_ACK and seq == 0xFFFF and fail_final_ack_once["armed"]:
                    fail_final_ack_once["armed"] = False
                    return 7  # 模拟 18B 控制帧仅写出 7B 短写故障！
                return None

            ser = _ScriptedSerial(on_write=short_write_on_final_ack)
            mgr = SerialCaptureManager(captures_dir=Path(cap_dir), serial_factory=lambda p, b: ser)
            mgr.start("COM_SHORT_WRITE", 921600, auto_save=True)

            node = lib.Harness_Create(22.0, 12, 1)
            assert lib.Harness_Start(node, 0) == 0
            now_ms = 0
            saw_ack_fail_state = False

            while lib.Harness_GetState(node) not in (MANDOM_EXP_DONE, MANDOM_EXP_FAILED) and now_ms < 4000:
                lib.Harness_PollAndPopTx(node, now_ms, pkt_buf, ctypes.byref(out_len))
                if out_len.value > 0:
                    ser.push_rx(bytes(pkt_buf[:out_len.value]))
                    assert _wait_until(lambda: len(ser.all_tx_copy()) >= 18 or (
                        not saw_ack_fail_state and "final_ack_send_failed" in mgr.get_status()["events"]
                    )), "未收到控制帧或预期的短写错误"
                st_mid = mgr.get_status()
                if "final_ack_send_failed" in st_mid["events"] and not saw_ack_fail_state:
                    saw_ack_fail_state = True
                    assert st_mid["persisted_count"] == 1
                    assert st_mid["final_ack_sent_count"] == 0
                    assert st_mid["completed_count"] == 0
                    assert lib.Harness_CanReset(node) == 0
                    # 清除模拟串口缓冲区中残留的 7B 残片
                    with ser._lock:
                        ser.tx_bytes.clear()
                for reply in ser.pop_tx_packets():
                    feed_ctrl(node, reply, now_ms + 1)
                now_ms += 25

            st_end = mgr.stop()
            assert saw_ack_fail_state, "应精确捕获保存成功但回传短写失败的中间状态"
            assert lib.Harness_GetState(node) == MANDOM_EXP_DONE
            assert st_end["persisted_count"] == 1, "补发确认时不得重复落盘"
            assert st_end["final_ack_sent_count"] == 1 and st_end["completed_count"] == 1
            assert len(list(Path(cap_dir).glob("*.mandom"))) == 1
            lib.Harness_Destroy(node)

    print("[PASS] 二、真实 C 导出状态机 + Python 管理器全场景互通（ACK丢失/PC重启退回首包/错误会话/同末包异前文冲突/旧版兼容/短写恢复）全部通过")


if __name__ == "__main__":
    test_persistence_before_final_ack_and_failures()
    test_real_c_exporter_and_python_manager_interop()
    print("=== 导出与接收持久化全链路可靠性测试全部通过 ===")
