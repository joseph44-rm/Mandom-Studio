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


    def test_observation_only(self):
        channels = [MandomChannelDesc("temp", "C", 0, 0), MandomChannelDesc("temp2", "C", 0, 1),
                    MandomChannelDesc("air", "MPa", 6, 2)]
        raw = encode_mandom_v2(MandomHeader(1, 0, 1000, 100, 0, "temp"), channels,
                               list(range(0, 100000, 1000)), [[23, 23, .6]] * 100, [0]*100)
        data = server._build_upload_payload("temp.mandom", raw)
        self.assertFalse(data["events"])
        self.assertIsNone(data["frames"][0]["buf_j"])
        self.assertIsNone(data["frames"][0]["cmd_out"])
        self.assertIsNone(data["frames"][0]["target"])
        self.assertIsNone(data["frames"][0]["p"])
        for action in ("verify_replay", "simulate", "sweep"):
            status, obj = _post_json("/api/" + action, {"sample_id": data["sample_id"]})
            self.assertEqual(status, 422)
            self.assertFalse(obj["ok"])

    def test_missing_vs_zero(self):
        channels = [MandomChannelDesc(str(i), "", i, i) for i in (1, 2, 2, 4)]
        channels += [MandomChannelDesc("air", "MPa", 6, 4), MandomChannelDesc("buf", "J", 6, 5)]
        raw = encode_mandom_v2(MandomHeader(1, 0, 1000, 1, 0, "mix"), channels,
                               [10], [[0, 11, 22, 0, .6, 25]], [0])
        frame = server._build_upload_payload("mix.mandom", raw)["frames"][0]
        self.assertEqual(frame["cmd_out"], 0)
        self.assertIsNone(frame["measure"])
        self.assertEqual(frame["buf_j"], 25)
        self.assertEqual(frame["ch"][4], .6)


    def test_modes(self):
        for sid in ("gimbal_crash", "chassis_power", "dm4310_mit", "robocon_catapult"):
            h, f, meta, code = server._load_dataset(sid)
            p = meta["fixed_params"]
            for mode in ("independent_rollout", "closed_loop"):
                body = dict(sample_id=sid, params=p, mode=mode, fork_index=meta["recommended_fork"],
                            kp_values=[p["kp"]], kd_values=[p["kd"]])
                _, once = _post_json("/api/simulate", body)
                _, scan = _post_json("/api/sweep", body)
                self.assertEqual(scan["ranking"][0]["rmse"], once["result"]["metrics"]["sim_rmse"], sid)
        for mode in ("shadow", "unknown"):
            status, _ = _post_json("/api/sweep", dict(body, mode=mode))
            self.assertEqual(status, 422)

if __name__ == "__main__":
    unittest.main()
