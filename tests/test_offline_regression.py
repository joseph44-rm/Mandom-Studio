"""复查 36e7786 的离线回归。不需要串口或硬件。"""
import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "studio"))
import server
import sim_engine as sim
from blackbox_codec import MandomChannelDesc, MandomHeader, encode_mandom_v2
from compiler_sandbox import compile_c_algo
from reliable_rx import MSG_ABORT, StreamDeframer, pack_stream_packets
from serial_receiver import SerialCaptureManager
from test_evidence_separation import _post_json
from test_export_manager_interop import _ScriptedSerial, _parse_ctrl_frames, _wait_until


class OfflineTests(unittest.TestCase):
    def test_resync(self):
        packets = pack_stream_packets(b"MXPT" * 96, 3)
        d = StreamDeframer()
        bad = bytearray(packets[0])
        bad[13] ^= 128
        self.assertEqual(d.feed(bad + b"".join(packets)), packets)
        self.assertEqual(d.feed(packets[0][:80]), [])
        self.assertIn(packets[1], d.feed(packets[1]))
        self.assertEqual(d.feed(packets[2][:37]), [])
        self.assertEqual(d.feed(packets[2][37:]), [packets[2]])

    def test_recheck_disk(self):
        raw = (ROOT / "samples/robocon_catapult_v2.mandom").read_bytes()
        packets = pack_stream_packets(raw, 101)
        ser = _ScriptedSerial(packets)
        with tempfile.TemporaryDirectory() as tmp:
            mgr = SerialCaptureManager(captures_dir=Path(tmp), serial_factory=lambda p, b: ser)
            mgr.start("virtual", 921600, True)
            try:
                self.assertTrue(_wait_until(lambda: mgr.get_status()["completed_count"] == 1))
                file = next(Path(tmp).glob("*.mandom"))
                changed = bytearray(raw)
                changed[200] ^= 1
                file.write_bytes(changed)
                ser.push_rx(packets[-1])
                self.assertTrue(_wait_until(lambda: len(ser.all_tx_copy()) > len(packets)*18))
                self.assertEqual(_parse_ctrl_frames(ser.all_tx_copy())[-1][0], MSG_ABORT)
                self.assertEqual(mgr.get_status()["final_ack_sent_count"], 1)
            finally:
                mgr.stop()


if __name__ == "__main__":
    unittest.main()
