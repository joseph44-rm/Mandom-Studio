"""可移植工程、第三方日志和简化接入的离线验证。"""
import unittest

from test_evidence_separation import _post_json
import server


class WorkbenchTests(unittest.TestCase):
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
