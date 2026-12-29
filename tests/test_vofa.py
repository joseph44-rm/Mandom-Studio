"""模拟只读串口、VOFA 分帧、异常和落盘重试。"""
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from test_export_manager_interop import _ScriptedSerial, _wait_until
from test_evidence_separation import _post_json
import server
from serial_receiver import SerialCaptureManager
from vofa_stream import VofaRecorder


class RecordingTests(unittest.TestCase):
    def test_roundtrip(self):
        binary = struct.pack("<fff", 1, -2.5, float("inf"))
        for mode, data in [
            ("firewater", b"test:1,-2.5\r\nbad\n1,-2.5\n\r"),
            ("justfloat", binary + b"bad" + binary[-4:] + binary),
        ]:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder:
                port = _ScriptedSerial([data[:2], data[2:9], data[9:]])
                manager = SerialCaptureManager(Path(folder), serial_factory=lambda *_: port)
                with patch.object(server, "CAPTURE_MANAGER", manager):
                    st, info = _post_json("/api/capture/start", dict(port="loop", mode=mode,
                                                                      hz=250, channels=2))
                    self.assertEqual(st, 200, info)
                    self.assertTrue(_wait_until(lambda: manager.get_status()["received_packets"] == 2))
                    result = _post_json("/api/capture/stop", {})[1]
                    self.assertEqual(result["rejected_frames"], 1)
                    self.assertEqual(result["latest_seq_id"], 1)
                    self.assertEqual(result["final_ack_sent_count"], 0)
                    self.assertEqual(port.tx_bytes, b"")
                    name = result["files"][0]["filename"]
                    self.assertTrue(name.endswith(".csv"))
                    status, log = _post_json("/api/capture/open", dict(filename=name))
                    self.assertEqual(status, 200, log.get("error"))
                    self.assertEqual(log["frames"][1]["ch"], [1, -2.5])
                    self.assertEqual(log["frames"][1]["timestamp_us"], 4000)
                    self.assertTrue(log["meta"]["is_csv"])
                    self.assertFalse(log["meta"]["binding_verified"])

    def test_named_preview(self):
        with tempfile.TemporaryDirectory() as folder:
            port = _ScriptedSerial([b"1,2,3,4\n5,6,7,8\nbad\n"])
            manager = SerialCaptureManager(Path(folder), serial_factory=lambda *_: port)
            names = ["目标", "反馈(rpm)", "gyro", "out"]
            with patch.object(server, "CAPTURE_MANAGER", manager):
                status, data = _post_json("/api/capture/start", dict(port="loop", mode="firewater",
                                                                      names=names, hz=200, channels=4))
                self.assertEqual(status, 200, data)
                self.assertTrue(_wait_until(lambda: manager.get_status()["received_packets"] == 2))
                live = manager.get_status()
                self.assertEqual(live["latest_values"], (5, 6, 7, 8))
                self.assertGreaterEqual(live["last_valid_age_ms"], 0)
                info = manager.stop()
                self.assertEqual(info["rejected_frames"], 1)
                status, log = _post_json("/api/capture/open", dict(filename=info["files"][0]["filename"]))
                self.assertEqual(status, 200)
                self.assertEqual([x["role"] for x in log["header"]["channels"]], [1,2,3,4])
                self.assertEqual(log["header"]["channels"][1]["unit"], "rpm")
                self.assertEqual(port.tx_bytes, b"")
        for names in [["X"], ["x","x"], ["t_us","a"], ["x","=1"], ["x","a,b"]]:
            with self.assertRaises(ValueError):
                VofaRecorder("firewater", 1000, 2, names)

    def test_disconnect_saves_complete_frames(self):
        class Disconnect(_ScriptedSerial):
            def read(self, size):
                if self.rx_queue.empty():
                    raise OSError("unplugged")
                return super().read(size)
        port = Disconnect([b"values:1,2\nvalues:3,4\n"])
        with tempfile.TemporaryDirectory() as folder:
            manager = SerialCaptureManager(Path(folder), serial_factory=lambda *_: port)
            manager.start("loop", mode="firewater", channels=2)
            self.assertTrue(_wait_until(lambda: not manager.get_status()["running"]))
            result = manager.stop()
            self.assertIn("unplugged", result["last_error"])
            self.assertEqual(result["persisted_count"], 1)
            self.assertEqual(port.tx_bytes, b"")

    def test_unaligned_tail_inside_data(self):
        # 两个有限的 float32，跨字交界恰好是 00 00 80 7f。
        data = bytes.fromhex("00 00 00 00 80 7f 80 3f 00 00 80 7f")
        rec = VofaRecorder("justfloat", 250, 2)
        for value in data:
            rec.feed(bytes([value]))
        self.assertEqual((rec.frames, rec.rejected), (1, 0))

    def test_failed_save(self):
        port = _ScriptedSerial([b"1,2\n3,4\n5,"])
        with tempfile.TemporaryDirectory() as folder:
            manager = SerialCaptureManager(Path(folder), serial_factory=lambda *_: port)
            with patch.object(manager, "_replace_file", side_effect=OSError("full")):
                manager.start("loop", mode="firewater", channels=2)
                self.assertTrue(_wait_until(lambda: manager.get_status()["received_packets"] == 2))
                result = manager.stop()
                self.assertEqual(result["rejected_frames"], 1)
                self.assertTrue(result["has_unsaved_buffer"])
                self.assertFalse(list(Path(folder).iterdir()))
                with self.assertRaises(ValueError):
                    manager.start("loop")
            result = manager.save_pending()
            self.assertFalse(result["has_unsaved_buffer"])
            self.assertEqual(result["latest_seq_id"], 1)
            self.assertEqual(port.tx_bytes, b"")

    def test_recovery_and_bounds(self):
        for mode, data in [
            ("firewater", b"NaN,0\n1\n123,4\n"),
            ("justfloat", struct.pack("<fff", float("nan"), 2, float("inf")) +
             struct.pack("<ff", 1, float("inf")) + struct.pack("<fff", 123, 4, float("inf"))),
        ]:
            rec = VofaRecorder(mode, 1000, 2)
            for value in data:
                rec.feed(bytes([value]))
            self.assertEqual((rec.frames, rec.rejected), (1, 2))
            rec.feed(b"x" * 20000)
            self.assertLess(len(rec.buf), 4)
            rec.feed(rec.tail + data)
            self.assertEqual((rec.frames, rec.rejected), (2, 5))
        for mode, hz, channels in [("other", 500, 1), ("firewater", 0, 4), ("justfloat", 1000, 33)]:
            with self.assertRaises(ValueError):
                VofaRecorder(mode, hz, channels)
        rec = VofaRecorder("firewater", 500, 2)
        rec.MAX_FRAMES = 2
        rec.feed(b"1,2\n1,2\n1,2\n")
        self.assertEqual(rec.frames, 2)
        self.assertTrue(rec.full)


if __name__ == "__main__":
    unittest.main()
