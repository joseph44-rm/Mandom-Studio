"""可移植工程、第三方日志和简化接入的离线验证。"""
import base64
import unittest

from test_evidence_separation import _post_json
import server


class WorkbenchTests(unittest.TestCase):
    def test_csv(self):
        def csv_body(text):
            return dict(filename="测试.csv", content_b64=base64.b64encode(text.encode("gb18030")).decode())
        body = csv_body("时间(ms);目标;反馈;速度;输出\n500;1;2;3;4\n502;1;2;3;4\n504;1;2;3;4")
        status, info = _post_json("/api/csv/preview", body)
        self.assertEqual((status, info["time"], info["unit"]), (200, 0, "ms"))
        body["csv_options"] = dict(header=True, time=0, unit="ms")
        status, data = _post_json("/api/upload", body)
        self.assertEqual(status, 200, data.get("error"))
        self.assertEqual(data["frames"][1]["timestamp_us"], 2000)
        self.assertFalse(data["meta"]["binding_verified"])
        self.assertEqual(data["frames"][0]["ch"], [1,2,3,4])
        self.assertFalse(data["events"])
        _, _, m, code = server._load_dataset("gimbal_crash")
        config = dict(name="电机", code=code, model=1, params=m["buggy_params"],
                      mapping=dict(target=0, measure=1, rate=2, cmd_out=3))
        payload = dict(config=config, source=data["source"])
        status, bound = _post_json("/api/project", payload)
        self.assertEqual(status, 200, bound.get("error"))
        self.assertEqual(bound["frames"][0]["cmd_out"], 4)
        payload["project_hash"] = bound["meta"]["project_hash"]
        payload["source"]["csv_options"]["unit"] = "s"
        self.assertEqual(_post_json("/api/project", payload)[0], 400)
        fixed = dict(header=False, time=None, hz=250)
        st, bare = _post_json("/api/upload", dict(csv_body("1,2\n3,4"), csv_options=fixed))
        self.assertEqual(bare["frames"][1]["timestamp_us"], 4000)
        for text in ("1,2\n3,", "1,2\n3,NaN", "1,2\n3"):
            st, failed = _post_json("/api/upload", dict(csv_body(text), csv_options=fixed))
            self.assertEqual(st, 400)
            self.assertIn("第 2 行", failed["error"])

    def test_project(self):
        sid = "robocon_catapult"
        h, _, meta, code = server._load_dataset(sid)
        raw = (server.SAMPLES_DIR/meta["filename"]).read_bytes()
        upload = server._build_upload_payload("renamed.mandom", raw)
        cfg = dict(name="测试", model=1, code=code, params=meta["buggy_params"],
                   mapping=dict(target=0, measure=1, rate=2, cmd_out=3))
        payload = dict(config=cfg, source=upload["source"])
        def bind():
            return _post_json("/api/project", payload)
        status, data = bind()
        self.assertEqual(status, 200, data.get("error"))
        opts = dict(sample_id=data["sample_id"], start_index=0, fork_index=1800)
        self.assertEqual(_post_json("/api/simulate", opts)[0], 422)
        report = _post_json("/api/verify_replay", opts)[1]["report"]
        self.assertTrue(report["baseline_passed"], report["verdict"])
        self.assertFalse(report["baseline_identity_verified"])
        self.assertEqual(_post_json("/api/simulate", opts)[0], 200)
        payload["project_hash"] = data["meta"]["project_hash"]
        self.assertFalse(bind()[1]["meta"].get("baseline_passed"))
        cfg["code"] += " "
        self.assertEqual(bind()[0], 400)
        payload.pop("project_hash")
        cfg["mapping"]["measure"] = 0
        self.assertEqual(bind()[0], 400)
        cfg["mapping"]["measure"] = 1
        payload["source"]["sha256"] = "invalid"
        self.assertEqual(bind()[0], 400)


if __name__ == "__main__":
    unittest.main()
