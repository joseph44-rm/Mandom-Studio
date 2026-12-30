"""在完整解压目录用 runtime/python.exe 运行，避免误测源码树或系统依赖。"""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
from threading import Thread

import serial
import server


def check(port):
    def request(path, payload=None):
        client = HTTPConnection("127.0.0.1", port, timeout=90)
        try:
            if payload is None:
                client.request("GET", path)
            else:
                client.request("POST", path, json.dumps(payload), {"Content-Type": "application/json"})
            response = client.getresponse()
            data = json.loads(response.read())
            assert response.status == 200 and data["ok"], (path, data.get("error"))
            return data
        finally:
            client.close()

    compiler = request("/api/info")["compiler"]
    assert compiler["bundled"] and Path(compiler["path"]) == Path.cwd() / "runtime/gcc/bin/gcc.exe", compiler
    sample = request("/api/sample?id=gimbal_crash")
    meta = sample["meta"]
    base = dict(sample_id="gimbal_crash", code=sample["code"])
    replay = request("/api/verify_replay", dict(
        **base, start_index=2025, end_index=3500, params=meta["buggy_params"],
        use_checkpoint=True, scope="select_in_log",
    ))["report"]
    assert replay["level"] == "pass" and replay["state_info"]["warmup_steps"] == 25
    base.update(fork_index=meta["recommended_fork"], params=meta["fixed_params"])
    for mode in ("shadow", "closed_loop", "independent_rollout"):
        result = request("/api/simulate", dict(**base, mode=mode))["result"]
        assert result["mode"] == mode and result["metrics"]
        if mode == "closed_loop":
            assert result["metrics"]["improved"]
    ranking = request("/api/sweep", dict(**base, mode="closed_loop"))["ranking"]
    assert ranking and ranking[0]["score"] <= ranking[-1]["score"]
    print(f"PASS {compiler['version']} | replay, 3 modes, {len(ranking)} sweep candidates")


if __name__ == "__main__":
    root = Path.cwd()
    assert Path(sys.executable) == root / "runtime/python.exe"
    assert Path(server.__file__) == root / "studio/server.py"
    assert server.HAS_PYSERIAL and Path(serial.__file__).is_relative_to(root / "runtime")
    with server.create_server(port=0) as srv:
        Thread(target=srv.serve_forever, daemon=True).start()
        try:
            check(srv.server_port)
        finally:
            srv.shutdown()
