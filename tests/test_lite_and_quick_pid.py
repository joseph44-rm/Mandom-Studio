"""极简单头文件 mandom_lite.h 与免编译快速 PID 回归测试。"""
from __future__ import annotations

import base64
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "studio"))

import csv_log  # noqa: E402
import quick_pid  # noqa: E402
from blackbox_codec import MandomFrame, decode_mandom  # noqa: E402
from compiler_sandbox import find_c_compiler  # noqa: E402
import json
import math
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
    for (uint32_t i = 0; i < 140; ++i) {
        float v[4] = { 10.0f, (float)i * 0.1f, 0.5f, 100.0f - (float)i };
        uint16_t flt = (i == 95) ? 0x01u : 0u;
        bb_Push(i * 1000u, v, flt);
    }
#if MANDOM_ENABLE
    /* 触发于 i=95，post=20，最终应在 i=115 冻结，环形缓冲区保留 100 帧 (i=16..115) */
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
    bb_Reset();
    assert(bb_IsFrozen() == 0);
#else
    assert(bb_IsFrozen() == 0);
    (void)csv_p; (void)bin_p;
#endif
    return 0;
}
""",
                encoding="utf-8",
            )
            csv_out = tpath / "out.csv"
            bin_out = tpath / "out.mandom"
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
                subprocess.run([str(exe), str(csv_out), str(bin_out)], check=True, timeout=10)

            # 校验导出的 CSV 可被 csv_log.decode 直接解析
            raw_csv = csv_out.read_bytes()
            prev = csv_log.preview(raw_csv)
            self.assertTrue(prev["header"])
            self.assertEqual(prev["time"], 0)
            self.assertEqual(prev["unit"], "us")
            chdr, cfrms = csv_log.decode(raw_csv, "out.csv", {"header": True, "time": 0, "unit": "us"})
            self.assertEqual(len(cfrms), 100)
            self.assertEqual(chdr.channels[0].name, "目标角度")
            self.assertAlmostEqual(cfrms[0].custom_values[1], 1.6, places=4)

            # 校验导出的 V2 .mandom 可被 decode_mandom 字节级校验通过
            raw_bin = bin_out.read_bytes()
            bhdr, bfrms = decode_mandom(raw_bin)
            self.assertEqual(bhdr.version, 0x0200)
            self.assertEqual(bhdr.scene_name, "极简测试")
            self.assertEqual(len(bfrms), 100)
            self.assertEqual(len(bhdr.channels), 4)
            self.assertEqual(bhdr.channels[0].name, "目标角度")
            self.assertAlmostEqual(bfrms[-1].custom_values[1], 11.5, places=4)
            self.assertEqual(bhdr.trigger_index, 79)
            self.assertEqual(bfrms[bhdr.trigger_index].fault_flags, 1)
            self.assertTrue(any(f.fault_flags & 1 for f in bfrms))

    def test_quick_pid_math_and_estimate(self):
        # 构造真实 PID 输出：kp=12, ki=3, kd=0.5，无 GCC 纯 Python 验证
        dt = 0.001
        kp_t, ki_t, kd_t = 12.0, 3.0, 0.5
        frames = []
        integ = 0.0
        for k in range(200):
            tgt = 10.0 if k >= 20 else 0.0
            meas = tgt * (1.0 - pow(0.95, max(0, k - 20))) if k >= 20 else 0.0
            rate = math.sin(k * 0.17) * 6.0  # 与 error 线性无关，确保可唯一辨识 Kp/Ki/Kd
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

        # 缺失值 / NaN 安全性
        frames[50].measure = float("nan")
        res_nan = quick_pid.run_quick_pid(frames, 1000, mapping, {"kp": 5.0}, "position")
        self.assertIsNone(res_nan["series"]["cmd_out"][50])

    def test_http_endpoints(self):
        status, info = _get_json("/api/info")
        self.assertEqual(status, 200)
        self.assertIn("quick_pid", info["features"])
        self.assertIn("lite_header", info["features"])

        status, hdr = _get_json("/api/lite_header")
        self.assertEqual(status, 200)
        self.assertIn("MANDOM_LITE_DEF", hdr["content"])

        status, snip = _get_json("/api/snippet_lite?hz=500&sec=2&ch=4")
        self.assertEqual(status, 200)
        self.assertIn("MANDOM_LITE_DEF(g_bb, 4, 1000, 500)", snip["code"])

        # 直接上传无表头 VOFA+ CSV 并运行 /api/quick_pid（无需 GCC、无需绑定工程）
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
        self.assertEqual(len(qres["result"]["series"]["cmd_out"]), 40)

    def test_formula_wrap_compiles_with_gcc(self):
        import algo_wrap
        from compiler_sandbox import MandomAlgoInput, MandomAlgoOutput, MandomAlgoParam, MandomAlgoState, compile_c_algo

        st, resp = _post_json("/api/wrap_formula", {"action": "simple_template"})
        self.assertEqual(st, 200)
        st, wrapped = _post_json("/api/wrap_formula", {"action": "wrap", "formula": resp["code"]})
        self.assertEqual(st, 200)
        self.assertIn("Mandom_AlgoStep", wrapped["code"])

        # 实编译并调用两拍验证状态（integral）跨拍持久化且无隐藏 static 状态
        algo = compile_c_algo(wrapped["code"], force_fresh_instance=True)
        inp = MandomAlgoInput(dt=0.01, target=10.0, measure=6.0, rate=2.0)
        state = MandomAlgoState()
        param = MandomAlgoParam(kp=5.0, ki=10.0, kd=1.0, kf=0.0, max_out=100.0, max_i=50.0)
        out = MandomAlgoOutput()
        algo.step(inp, state, param, out)
        # err=4, p=20, integral=0.04, i=0.4, d=-2 -> 18.4
        self.assertAlmostEqual(out.cmd_out, 18.4, places=5)
        self.assertAlmostEqual(state.integral, 0.04, places=5)
        algo.step(inp, state, param, out)
        # integral=0.08, i=0.8 -> 18.8
        self.assertAlmostEqual(out.cmd_out, 18.8, places=5)
        self.assertAlmostEqual(state.tick, 2)

        # 标准模板也必须可实编译
        algo_std = compile_c_algo(algo_wrap.STANDARD_C_TEMPLATE, force_fresh_instance=True)
        self.assertIsNotNone(algo_std)


if __name__ == "__main__":
    unittest.main()
