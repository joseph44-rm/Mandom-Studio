"""复查 36e7786 的离线回归。不需要串口或硬件。"""
import copy
import shutil
import subprocess
import threading
from unittest.mock import patch
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "studio"))
import server
import analysis_worker
import sim_engine as sim
from blackbox_codec import (MandomChannelDesc, MandomHeader, MandomFrame, MandomCheckpoint,
                            encode_mandom, encode_mandom_v2)
from compiler_sandbox import compile_c_algo, find_c_compiler
from reliable_rx import MSG_ABORT, StreamDeframer, pack_stream_packets
from serial_receiver import SerialCaptureManager
from test_evidence_separation import _post_json
from test_export_manager_interop import _ScriptedSerial, _parse_ctrl_frames, _wait_until


class OfflineTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "浏览器时间轴回归需安装 Node.js")
    def test_time_axis(self):
        subprocess.run(["node", str(ROOT/"tests/test_time_axis.js")], check=True, timeout=10)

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
        self.assertGreaterEqual(d.resyncs, 2)
        d = StreamDeframer(partial_timeout=.2)
        self.assertFalse(d.feed(packets[0][:28], now=1))
        self.assertFalse(d.feed(b"", now=1.3))
        self.assertEqual(d.feed(packets[1], now=1.4), [packets[1]])
        self.assertEqual(d.resyncs, 1)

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
                self.assertTrue(_wait_until(lambda: file.name in mgr.get_status()["last_error"]))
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


    def test_custom_numeric_comparison(self):
        # 切换模式后仍需读到起点之前累积的 user_mem，aux 槽是旧日志的自定义观测。
        rows = []
        memory = 0
        for i in range(80):
            if i == 30:
                ck = MandomCheckpoint(i * 1000, tick=i, state_mode=1, user_mem=[memory])
            mode = 1 if i < 40 else 3
            memory += mode
            rows.append(MandomFrame(i * 1000, ctrl_mode=mode, cmd_out=memory, aux1=72, aux4=422))
        raw = encode_mandom(MandomHeader(1, 0, 1000, 80, 0, "custom", checkpoints=[ck]), rows)
        data = server._build_upload_payload("custom.mandom", raw)
        self.assertIsNone(data["frames"][0]["actuator_cmd"])
        opt = dict(sample_id=data["sample_id"], start_index=39,
                   params=data["meta"]["buggy_params"], code="""
#include "mandom_algo_api.h"
void Mandom_AlgoStep(const MandomAlgoInput_t *i, MandomAlgoState_t *s,
                     const MandomAlgoParam_t *p, MandomAlgoOutput_t *o) {
    s->user_mem[0] += i->ctrl_mode;
    o->cmd_out = s->user_mem[0];
}
""")
        self.assertEqual(_post_json("/api/verify_replay", opt)[0], 422)
        opt["confirm_numeric_only"] = True
        st, response = _post_json("/api/verify_replay", opt)
        self.assertEqual(st, 200, response.get("error"))
        report = response["report"]
        self.assertEqual(report["state_info"]["warmup_steps"], 9)
        self.assertEqual(report["cmd_rmse"], 0)
        self.assertEqual(report["numeric_replay_level"], "pass")
        self.assertNotEqual(report["level"], "pass")
        self.assertFalse(report["baseline_identity_verified"])
        self.assertFalse(report["recommendation_eligible"])
        for action in ("sweep", "simulate"):
            self.assertEqual(_post_json("/api/" + action, opt)[0], 422)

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

    def test_time(self):
        h, f, m, code = server._load_dataset("gimbal_crash")
        a = compile_c_algo(code)
        altered = copy.deepcopy(f)
        for row in altered[2005:]:
            row.timestamp_us += 300000
        r = sim.check_replay_consistency(altered, 1000, 1, a, m["buggy_params"], 2025, 3000, h.checkpoints)
        self.assertNotEqual(r["level"], "pass")
        self.assertFalse(r["checkpoint_valid"])
        self.assertIn("2005", r["recovery_issue"])
        outside = copy.deepcopy(f)
        for row in outside[3800:]:
            row.timestamp_us += 300000
        r = sim.check_replay_consistency(outside, 1000, 1, a, m["buggy_params"], 2025, 3000, h.checkpoints)
        self.assertEqual(r["level"], "pass")
        off = copy.deepcopy(h.checkpoints[0])
        off.timestamp_us = f[2000].timestamp_us - 1
        self.assertEqual(sim._find_nearest_checkpoint(f, 2025, [off]), (None, None))
        altered = copy.deepcopy(f)
        for row in altered[2401:]:
            row.timestamp_us += 4000
        def position(rows):
            return sim.simulate_counterfactual(rows, 1000, 1, a, m["fixed_params"], 2400,
                "independent_rollout", checkpoints=h.checkpoints)["series"]["measure"][2401]
        self.assertNotEqual(position(f), position(altered))
        f[0].timestamp_us, f[1].timestamp_us = (1 << 32)-1800, 700
        self.assertAlmostEqual(sim._frame_dt(f, 1, .001), .0025)

    def test_protection(self):
        h, f, m, code = server._load_dataset("chassis_power")
        for k in (2056, 2130, 2300):
            r = sim.simulate_counterfactual(f, 1000, 2, compile_c_algo(code), m["fixed_params"], k,
                                           "independent_rollout", checkpoints=h.checkpoints)
            self.assertEqual(r["series"]["p24v"][k], 5)
            self.assertEqual(r["series"]["applied_cmd"][k], 0)

    def test_invalid(self):
        h, f, m, code = server._load_dataset("gimbal_crash")
        class Bad:
            def step(self, i, s, p, out):
                out.cmd_out = float("nan")
        with self.assertRaisesRegex(ValueError, "cmd_out"):
            sim.simulate_counterfactual(f, 1000, 1, Bad(), m["fixed_params"], 2400, "shadow",
                                        checkpoints=h.checkpoints)
        for mode in ("independent_rollout", "closed_loop"):
            r = sim.simulate_counterfactual(f, 1000, 1, compile_c_algo(code), m["fixed_params"], 0,
                                           mode, checkpoints=h.checkpoints)
            self.assertFalse(r["metrics"]["improved"])
            self.assertFalse(r["plant"]["identifiable"])


    def test_bad_candidate(self):
        h, f, m, code = server._load_dataset("gimbal_crash")
        a = compile_c_algo(code)
        ranked = sim.sweep_parameters(f, 1000, 1, a, m["fixed_params"], 2400,
                                      [float("nan"), 680], [26], checkpoints=h.checkpoints)
        self.assertEqual([r["kp"] for r in ranked], [680])
        for row in f:
            row.aux4 = row.cmd_out = 12
        self.assertFalse(sim.identify_plant(f, .001, 1, 2400)["identifiable"])


    def test_generated_capture(self):
        channels = [dict(name=f"通道{i}", role=i) for i in range(5)]
        harness = r"""
#include <assert.h>
static uint32_t now;
uint32_t MandomPort_GetMicros(void) { return now; }
uint32_t MandomPort_GetMillis(void) { return now / 1000; }
MandomTxStatus_t MandomPort_AsyncSend(const uint8_t *buf, size_t len, void *ctx) {
    (void)buf; (void)len; (void)ctx; return MANDOM_TX_BUSY;
}
int main(void) {
    MandomUserSignals_t sig = {0};
    Mandom_UserInit();
    for (unsigned i=0; i<1000; ++i) {
        now = i*2000;
        if (i==5) { sig.referee_status=1; sig.buffer_energy=60; sig.power_24v_mask=7; }
        sig.manual_trig = i==750;
        Mandom_UserTick(&sig);
    }
    assert(Mandom_IsFrozen(&g_blackbox));
    assert(g_blackbox.trigger_reason==MANDOM_TRIG_MANUAL && g_blackbox.trigger_abs_pos==750);
    Mandom_UserInit();
    for (unsigned i=0; i<2000; ++i) {
        now=i*1000;
        Mandom_UserTick(&sig);
    }
    assert(g_blackbox.count==1000 && g_mandom_buf[999].timestamp_us==1998000);
    Mandom_UserInit();
    sig.buffer_energy=0; sig.referee_status=2;
    Mandom_UserTick(&sig);
    assert(g_blackbox.trigger_reason==MANDOM_TRIG_NONE);
    sig.referee_status=1; now+=2000;
    Mandom_UserTick(&sig);
    assert(g_blackbox.trigger_reason==MANDOM_TRIG_POWER_BUFFER);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as temp:
            src, exe = Path(temp)/"test.c", Path(temp)/"test.exe"
            sdk = ROOT/"sdk/c"
            for v2, hz, sec, size in [(False, 500, 2, 106898), (True, 1000, 3, 94018), (True, 500, 5, 91258)]:
                code = (server.generate_v2_snippet(channels, hz, sec, "测试") if v2
                        else server.generate_stm32_snippet(2, hz, sec, "测试"))
                self.assertIn(f"{size} B", code)
                arrays = (["g_mandom_v2_buf", "g_v2_ckpts", "g_v2_ckpts_export", "g_v2_tx_buf"] if v2
                          else ["g_mandom_buf", "g_ckpts", "g_ckpts_export", "g_tx_buf"])
                expr = "+".join(f"sizeof({x})" for x in arrays)
                code += f"\ntypedef char check_size[({expr} == {size}) ? 1 : -1];\n"
                v2_main = harness.split("int main")[0] + r"""
int main(void) {
    MandomV2Signals_t sig = {0};
    Mandom_V2_UserInit();
    for (unsigned i=0; i<100; ++i) { now=i*1000; Mandom_V2_UserTick(&sig); }
    assert(g_schema_box.count == EXPECTED);
    return 0;
}
"""
                src.write_text(code + (v2_main.replace("EXPECTED", str(hz//10)) if v2 else harness),
                               encoding="utf8")
                subprocess.run([find_c_compiler(), "-std=c99", "-Wall", "-Wextra", "-Werror", f"-I{sdk}",
                                str(src), *map(str, sdk.glob("*.c")), "-o", str(exe), "-lm"], check=True)
                subprocess.run([str(exe)], check=True, timeout=10)


    def test_worker_recovery(self):
        body = dict(sample_id="gimbal_crash", mode="shadow", fork_index=2400)
        c = """
#include "mandom_algo_api.h"
#include <stdlib.h>
void Mandom_AlgoStep(const MandomAlgoInput_t *i, MandomAlgoState_t *s,
                     const MandomAlgoParam_t *p, MandomAlgoOutput_t *o) { ACTION }
"""
        status, error = _post_json("/api/simulate", dict(body, code=c.replace("ACTION", "exit(9);")))
        self.assertEqual(status, 400)
        self.assertIn("异常退出", error["error"])
        slow = dict(body, code=c.replace("ACTION", "for(;;){}"), job_id="slow")
        with patch.object(analysis_worker, "TIMEOUT_S", 1.5):
            status, error = _post_json("/api/simulate", slow)
        self.assertEqual(status, 400)
        self.assertIn("超时", error["error"])
        result = []
        thread = threading.Thread(target=lambda: result.append(_post_json("/api/simulate", slow)))
        thread.start()
        self.assertTrue(_wait_until(lambda: "slow" in analysis_worker._active, timeout_s=10))
        self.assertTrue(_post_json("/api/cancel", {"job_id": "slow"})[1]["cancelled"])
        thread.join(10)
        self.assertIn("取消", result[0][1]["error"])
        self.assertFalse(analysis_worker._active)
        self.assertEqual(_post_json("/api/simulate", body)[0], 200)
        # 隐式 static 状态必须在同一任务内的每个候选重新初始化。
        source = c.replace("ACTION", "static int n; o->cmd_out=++n;")
        status, data = _post_json("/api/sweep", dict(body, code=source, mode="independent_rollout",
                                                   kp_values=[4, 5], kd_values=[2]))
        self.assertEqual(status, 200, data.get("error"))
        self.assertEqual([row["peak_cmd"] for row in data["ranking"]], [2100, 2100])


if __name__ == "__main__":
    unittest.main()
