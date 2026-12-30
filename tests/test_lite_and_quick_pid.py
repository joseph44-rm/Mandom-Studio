"""极简单头文件 mandom_lite.h、公式套壳与免编译快速 PID 回归测试（含 P0/P1 专项）。"""
from __future__ import annotations

import base64
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "studio"))

import algo_wrap  # noqa: E402
import csv_log  # noqa: E402
import quick_pid  # noqa: E402
from blackbox_codec import MandomFrame, decode_mandom  # noqa: E402
from compiler_sandbox import (  # noqa: E402
    MandomAlgoInput,
    MandomAlgoOutput,
    MandomAlgoParam,
    MandomAlgoState,
    compile_c_algo,
    find_c_compiler,
)
from test_evidence_separation import _FakeSocket, _post_json  # noqa: E402


def _get_json(path: str):
    import server

    req = f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:19660\r\nConnection: close\r\n\r\n".encode("utf-8")
    sock = _FakeSocket(req)
    server.MandomHandler(sock, ("127.0.0.1", 51000), object())
    head, body = sock.raw_response().split(b"\r\n\r\n", 1)
    status = int(head.split(b"\r\n", 1)[0].decode("ascii").split(" ")[1])
    return status, json.loads(body.decode("utf-8"))


class LiteAndQuickPidTests(unittest.TestCase):
    def test_mandom_lite_compile_and_interop(self):
        cc = find_c_compiler()
        self.assertTrue(cc, "需要 C99 编译器以验证 mandom_lite.h")
        sdk_dir = ROOT / "sdk" / "c"
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            test_c = tpath / "lite_test.c"
            test_c.write_text(
                r"""
#include "mandom_lite.h"
#include <assert.h>
#include <stdio.h>

MANDOM_LITE_DEF(bb, 4, 100, 1000);
MANDOM_LITE_DEF(bb_wrap, 2, 10, 1000);

#if MANDOM_ENABLE
static int write_fp(const uint8_t *buf, size_t len, void *ctx) {
    FILE *fp = (FILE *)ctx;
    return (fwrite(buf, 1, len, fp) == len) ? 0 : -1;
}
#endif

int main(int argc, char **argv) {
    (void)argc;
    const char *csv_p = argv[1];
    const char *bin_p = argv[2];
    const char *wrap_p = argv[3];
    for (uint32_t i = 0; i < 140; ++i) {
        float v[4] = { 10.0f, (float)i * 0.1f, 0.5f, 100.0f - (float)i };
        uint16_t flt = (i == 95) ? 0x01u : 0u; /* 过流 */
        bb_Push(i * 1000u, v, flt);
    }
    /* P0-5: 跨越 uint32_t 微秒计数器回绕边界 */
    uint32_t wrap_ts[5] = { 0xFFFFF830u, 0xFFFFFC18u, 0u, 1000u, 2000u };
    for (int i = 0; i < 5; ++i) {
        float vw[2] = { (float)i, (float)i * 2.0f };
        bb_wrap_Push(wrap_ts[i], vw, 0u);
    }
#if MANDOM_ENABLE
    assert(bb_IsFrozen() == 1);
    static const char *const names[4] = { "目标角度", "measure", "rate", "out" };
    static const char *const units[4] = { "deg", "deg", "deg/s", "raw" };
    static const uint8_t roles[4] = { 1, 2, 3, 4 };
    FILE *fc = fopen(csv_p, "wb");
    assert(fc != NULL);
    assert(bb_DumpCSV(write_fp, fc, names) == 0);
    fclose(fc);
    FILE *fb = fopen(bin_p, "wb");
    assert(fb != NULL);
    assert(bb_DumpV2(write_fp, fb, "极简测试", names, units, roles) == 0);
    fclose(fb);
    static const char *const wnames[2] = { "a", "b" };
    FILE *fw = fopen(wrap_p, "wb");
    assert(fw != NULL);
    assert(bb_wrap_DumpCSV(write_fp, fw, wnames) == 0);
    fclose(fw);
    bb_Reset();
    assert(bb_IsFrozen() == 0);
#else
    assert(bb_IsFrozen() == 0);
    (void)csv_p; (void)bin_p; (void)wrap_p;
#endif
    return 0;
}
""",
                encoding="utf-8",
            )
            csv_out = tpath / "out.csv"
            bin_out = tpath / "out.mandom"
            wrap_out = tpath / "wrap.csv"
            for enabled in (0, 1):
                exe = tpath / f"lite_{enabled}.exe"
                subprocess.run(
                    [
                        cc, "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror",
                        f"-I{sdk_dir}", f"-DMANDOM_ENABLE={enabled}",
                        str(test_c), "-o", str(exe),
                    ],
                    check=True,
                )
                subprocess.run([str(exe), str(csv_out), str(bin_out), str(wrap_out)], check=True, timeout=10)

            raw_csv = csv_out.read_bytes()
            prev = csv_log.preview(raw_csv)
            self.assertTrue(prev["header"])
            self.assertEqual(prev["time"], 0)
            self.assertEqual(prev["unit"], "us")
            chdr, cfrms = csv_log.decode(raw_csv, "out.csv", {"header": True, "time": 0, "unit": "us"})
            self.assertEqual(len(cfrms), 100)
            self.assertEqual(chdr.channels[0].name, "目标角度")
            # P1-4: Lite 默认列名 'out' 应被自动建议为输出角色 (4)
            self.assertEqual(chdr.channels[3].role, 4)
            self.assertAlmostEqual(cfrms[0].custom_values[1], 1.6, places=4)

            # P0-5: 回绕后导出的 CSV 必须能无报错重新导入，时间戳单调递增 1000us
            wraw = wrap_out.read_bytes()
            _, wfrms = csv_log.decode(wraw, "wrap.csv", {"header": True, "time": 0, "unit": "us"})
            self.assertEqual([f.timestamp_us for f in wfrms], [0, 1000, 2000, 3000, 4000])

            # 即使直接喂给 csv_log.decode 未展开的原始 uint32 回绕 CSV 也能自动展开
            raw_unwrapped = b"t_us,a\n4294965296,1\n4294966296,2\n0,3\n1000,4\n"
            _, ufrms = csv_log.decode(raw_unwrapped, "u.csv", {"header": True, "time": 0, "unit": "us"})
            self.assertEqual([f.timestamp_us for f in ufrms], [0, 1000, 2000, 3000])

            # P1-5: 过流故障必须记录 trigger_reason=2 (过流)，而不是 1 (手动)
            raw_bin = bin_out.read_bytes()
            bhdr, bfrms = decode_mandom(raw_bin)
            self.assertEqual(bhdr.version, 0x0200)
            self.assertEqual(bhdr.scene_name, "极简测试")
            self.assertEqual(len(bfrms), 100)
            self.assertEqual(bhdr.trigger_index, 79)
            self.assertEqual(bhdr.trigger_reason, 2)
            self.assertEqual(bfrms[bhdr.trigger_index].fault_flags, 1)

    def test_lite_snippet_multichannel_compile(self):
        """P0-3: 验证 1 到 16 通道生成的极简代码均可直接通过 C99 严格编译。"""
        cc = find_c_compiler()
        sdk_dir = ROOT / "sdk" / "c"
        stub = (
            "typedef int HAL_StatusTypeDef; #define HAL_OK 0\n"
            "static int huart1;\n"
            "static int HAL_UART_Transmit(int *u, unsigned char *b, unsigned short l, unsigned int t)"
            "{ (void)u; (void)b; (void)l; (void)t; return 0; }\n"
        ).replace("#define", "\n#define")
        with tempfile.TemporaryDirectory() as tmp:
            for ch in range(1, 17):
                st, data = _get_json(f"/api/snippet_lite?hz=500&sec=1&ch={ch}")
                self.assertEqual(st, 200)
                src = Path(tmp) / f"snip_{ch}.c"
                obj = Path(tmp) / f"snip_{ch}.o"
                src.write_text(stub + "\n" + data["code"], encoding="utf-8")
                subprocess.run(
                    [cc, "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror", f"-I{sdk_dir}", "-c", str(src), "-o", str(obj)],
                    check=True,
                )

    def test_quick_pid_math_gap_and_excitation(self):
        dt = 0.001
        kp_t, ki_t, kd_t = 12.0, 3.0, 0.5
        frames = []
        integ = 0.0
        for k in range(200):
            tgt = 10.0 if k >= 20 else 0.0
            meas = tgt * (1.0 - pow(0.95, max(0, k - 20))) if k >= 20 else 0.0
            rate = math.sin(k * 0.17) * 6.0
            err = tgt - meas
            integ += err * dt
            u = kp_t * err + ki_t * integ - kd_t * rate
            frames.append(MandomFrame(timestamp_us=k * 1000, target=tgt, measure=meas, rate=rate, cmd_out=u))

        mapping = {"target": "target", "measure": "measure", "rate": "rate", "cmd_out": "cmd_out"}
        res = quick_pid.run_quick_pid(
            frames, 1000, mapping, {"kp": kp_t, "ki": ki_t, "kd": kd_t, "max_out": 0, "max_i": 0}, "position"
        )
        self.assertLess(res["rmse_cmd"], 1e-4)
        self.assertEqual(res["compared_frames"], 200)

        est = quick_pid.estimate_pid_gains(frames, 1000, mapping, "position")
        self.assertAlmostEqual(est["kp"], kp_t, places=1)
        self.assertAlmostEqual(est["kd"], kd_t, places=1)

        # P1-2: 全零 / 无激励数据必须拒绝估算
        zero_frames = [MandomFrame(timestamp_us=k * 1000, target=0.0, measure=0.0, rate=0.0, cmd_out=0.0) for k in range(50)]
        with self.assertRaises(ValueError):
            quick_pid.estimate_pid_gains(zero_frames, 1000, mapping, "position")

        # P0-4: 300ms 数据断层不得产生虚假微分或前馈尖峰
        gap_frames = [
            MandomFrame(timestamp_us=0, target=0.0, measure=0.0, rate=0.0, cmd_out=0.0),
            MandomFrame(timestamp_us=1000, target=0.0, measure=0.0, rate=0.0, cmd_out=0.0),
            MandomFrame(timestamp_us=301000, target=10.0, measure=0.0, rate=0.0, cmd_out=0.0),
            MandomFrame(timestamp_us=302000, target=10.0, measure=0.0, rate=0.0, cmd_out=0.0),
        ]
        res_gap = quick_pid.run_quick_pid(
            gap_frames, 1000, {"target": "target", "measure": "measure"},
            {"kp": 0.0, "ki": 100.0, "kd": 1.0, "kf": 1.0, "max_out": 0.0, "max_i": 0.0},
            "position",
        )
        self.assertEqual(res_gap["gap_frames"], 1)
        self.assertEqual(res_gap["series"]["d_term"][2], 0.0)
        self.assertEqual(res_gap["series"]["i_term"][2], 0.0)
        self.assertEqual(res_gap["series"]["cmd_out"][2], 0.0)

        # 缺失值 / NaN 安全性
        frames[50].measure = float("nan")
        res_nan = quick_pid.run_quick_pid(frames, 1000, mapping, {"kp": 5.0}, "position")
        self.assertIsNone(res_nan["series"]["cmd_out"][50])

    def test_quick_pid_matches_wrapped_and_standard_c_exactly(self):
        """P0-1: 相同参数（含非零 Kf、max_i、max_out）下，快速 PID 与两种 C 模板输出必须完全一致。"""
        params = {"kp": 5.0, "ki": 12.0, "kd": 0.8, "kf": 2.5, "max_out": 40.0, "max_i": 6.0}
        frames = [
            MandomFrame(
                timestamp_us=k * 10000,
                target=0.0 if k < 3 else (2.0 + 0.1 * k),
                measure=0.05 * k,
                rate=math.sin(k * 0.2),
                cmd_out=0.0,
            )
            for k in range(40)
        ]
        py_res = quick_pid.run_quick_pid(
            frames, 100, {"target": "target", "measure": "measure", "rate": "rate"}, params, "position"
        )["series"]["cmd_out"]

        st, wrapped = _post_json("/api/wrap_formula", {"action": "wrap", "formula": algo_wrap.SIMPLE_PID_FORMULA})
        self.assertEqual(st, 200)
        for label, src in (("wrapped_formula", wrapped["code"]), ("standard_c", algo_wrap.STANDARD_C_TEMPLATE)):
            algo = compile_c_algo(src, force_fresh_instance=True)
            c_state = MandomAlgoState()
            c_param = MandomAlgoParam(**params)
            c_out = MandomAlgoOutput()
            for k, f in enumerate(frames):
                inp = MandomAlgoInput(dt=0.01, target=f.target, measure=f.measure, rate=f.rate)
                algo.step(inp, c_state, c_param, c_out)
                self.assertAlmostEqual(
                    c_out.cmd_out, py_res[k], places=4,
                    msg=f"{label} 第 {k} 帧与快速 PID 不一致: C={c_out.cmd_out}, PY={py_res[k]}",
                )

    def test_firewater_log_import(self):
        raw = b"pid: -1.5,2,3,4\r\npid:2e-1,3,4,5\r\n"
        preview = csv_log.preview(raw)
        self.assertFalse(preview["header"])
        self.assertEqual(preview["stream"], "pid")
        opts = dict(header=False, time=None, hz=200)
        _, frames = csv_log.decode(raw, "test.csv", opts)
        self.assertEqual(len(frames), 2)
        self.assertEqual(frames[0].custom_values[0], -1.5)
        self.assertEqual(frames[1].timestamp_us, 5000)
        with self.assertRaisesRegex(ValueError, "第一行是数据"):
            csv_log.decode(raw, "test.csv", dict(opts, header=True))
        for line in (b"other:1,2,3,4", b"1,2,3,4"):
            with self.assertRaisesRegex(ValueError, "第 3 行.*前缀"):
                csv_log.decode(raw + line, "mixed.csv", opts)
        self.assertTrue(csv_log.preview(b"motor:target,out\n1,2\n3,4")["header"])
        self.assertIsNone(csv_log.preview(b"12:00:00,2\n12:00:01,3")["stream"])

    def test_http_endpoints(self):
        status, info = _get_json("/api/info")
        self.assertEqual(status, 200)
        self.assertIn("quick_pid", info["features"])
        self.assertIn("lite_header", info["features"])

        status, hdr = _get_json("/api/lite_header")
        self.assertEqual(status, 200)
        self.assertIn("MANDOM_LITE_DEF", hdr["content"])

        csv_text = "\n".join(f"{10.0},{i * 0.2},{0.1},{100 - i * 2}" for i in range(40))
        st, up = _post_json("/api/upload", {
            "filename": "vofa.csv",
            "content_b64": base64.b64encode(csv_text.encode()).decode(),
            "csv_options": {"header": False, "time": None, "hz": 100},
        })
        self.assertEqual(st, 200, up.get("error"))
        st, qres = _post_json("/api/quick_pid", {
            "sample_id": up["sample_id"],
            "pid_mode": "position",
            "mapping": {"target": "ch:0", "measure": "ch:1", "rate": "ch:2", "cmd_out": "ch:3"},
            "params": {"kp": 10, "ki": 0, "kd": 1, "max_out": 200, "max_i": 0},
        })
        self.assertEqual(st, 200, qres.get("error"))
        self.assertEqual(qres["result"]["compared_frames"], 40)


if __name__ == "__main__":
    unittest.main()
