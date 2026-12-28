"""Studio 的一次性计算进程。隔离意外崩溃与静态变量，仍仅运行受信任的本地代码。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import uuid

TIMEOUT_S = 90
_active = {}
_lock = threading.Lock()


def cancel(job_id):
    with _lock:
        item = _active.get(job_id)
        if not item or item[0].poll() is not None:
            return False
        item[1].set()
        item[0].kill()
        return True


def run_job(job_id, action, source, options, timeout=None):
    job_id = job_id or uuid.uuid4().hex
    cancelled = threading.Event()
    with tempfile.TemporaryDirectory(prefix="mandom-job-", ignore_cleanup_errors=True) as tmp:
        result = Path(tmp) / "result.json"
        # 输入由父进程构造，只接收 JSON 返回值。用户 C 的 printf 不参与通信。
        request = dict(action=action, source=source, options=options)
        with (Path(tmp) / "input.json").open("w", encoding="utf8") as fp:
            json.dump(request, fp, default=lambda x: list(x) if isinstance(x, frozenset) else vars(x))
        with _lock:
            if job_id in _active:
                raise ValueError("计算任务编号重复")
            proc = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve())], cwd=tmp,
                env=dict(os.environ, MANDOM_SANDBOX_DIR=tmp, PYTHONUTF8="1"),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            _active[job_id] = proc, cancelled
        try:
            try:
                rc = proc.wait(timeout=TIMEOUT_S if timeout is None else timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise ValueError("计算超时，已结束本次任务，可修改控制器后重试") from None
            if cancelled.is_set():
                raise ValueError("计算已取消")
            if rc or not result.is_file():
                raise ValueError(f"计算进程异常退出（{rc}），请检查控制器代码")
            response = json.loads(result.read_text("utf8"))
            if not response["ok"]:
                raise ValueError(response["error"])
            return response
        finally:
            with _lock:
                _active.pop(job_id, None)


def _execute(action, source, options):
    from blackbox_codec import MandomCheckpoint, MandomFrame
    from compiler_sandbox import compile_c_algo
    from sim_engine import check_replay_consistency, simulate_counterfactual, sweep_parameters

    options["frames"] = [MandomFrame(**f) for f in options["frames"]]
    options["checkpoints"] = [MandomCheckpoint(**ck) for ck in options["checkpoints"] or []]
    options["algo"] = compile_c_algo(source)
    if action == "verify_replay":
        return dict(ok=True, report=check_replay_consistency(**options))
    if action == "simulate":
        return dict(ok=True, result=simulate_counterfactual(**options))
    if action == "sweep":
        return dict(ok=True, mode=options["mode"], ranking=sweep_parameters(**options))
    raise ValueError("未知计算任务")


if __name__ == "__main__":
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.kernel32.SetErrorMode(0x0002)  # 避免错误弹窗阻塞退出
    result = Path.cwd() / "result.json"
    try:
        request = json.loads(Path("input.json").read_text("utf8"))
        text = json.dumps(_execute(**request), allow_nan=False)
    except Exception as exc:
        text = json.dumps(dict(ok=False, error=str(exc)))
    result.write_text(text, encoding="utf8")
