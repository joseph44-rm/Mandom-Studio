"""跨平台一键全量回归测试入口（支持全新 git clone 检出零前置产物直接运行）。

用法：
    python tests/run_all_tests.py

流程：
1. 检查 Python 版本（>= 3.10）与可用 C99 编译器（GCC / Clang / MANDOM_CC）；
2. 创建独立临时输出目录（MANDOM_TEST_OUT_DIR 与 MANDOM_SANDBOX_DIR），绝不污染工作区；
3. 编译并运行全部 C99 SDK 单元测试（含 MANDOM_ENABLE=1 与 MANDOM_ENABLE=0 编译期零开销校验），生成互通夹具；
4. 依次运行全部 Python 端到端、协议互通、状态快照一致性、串口持久化与证据分离回归测试；
5. 任一步骤失败立即以非零状态码退出，全部通过返回 0。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import List, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "studio"))

from compiler_sandbox import find_c_compiler, get_compiler_info  # noqa: E402


def _run_step(title: str, cmd: List[str], env: dict) -> Tuple[bool, float]:
    print(f"\n>>> [RUN] {title}")
    t0 = time.perf_counter()
    res = subprocess.run(cmd, cwd=str(ROOT_DIR), env=env, check=False)
    dt = time.perf_counter() - t0
    if res.returncode != 0:
        print(f"<<< [FAIL] {title} (exit={res.returncode}, {dt:.2f}s)")
        return False, dt
    print(f"<<< [OK]   {title} ({dt:.2f}s)")
    return True, dt


def main() -> int:
    if sys.version_info < (3, 10):
        print(f"[ERROR] 需要 Python 3.10+，当前版本: {sys.version}", file=sys.stderr)
        return 1

    cc = find_c_compiler()
    cc_info = get_compiler_info()
    if not cc:
        print(
            "[ERROR] 未检测到可用的 C99 编译器（gcc / clang）。请安装编译器或设置环境变量 MANDOM_CC。",
            file=sys.stderr,
        )
        return 1

    print("=" * 72)
    print("  Mandom-Studio 跨平台全链路自动化回归测试套件")
    print(f"  Python  : {sys.executable} ({sys.version.split()[0]})")
    print(f"  Compiler: {cc_info['version']} ({cc})")
    print("=" * 72)

    exe_ext = ".exe" if sys.platform == "win32" else ""
    math_flags = [] if sys.platform == "win32" else ["-lm"]
    sdk_dir = ROOT_DIR / "sdk" / "c"
    tests_dir = ROOT_DIR / "tests"

    t_start = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="mandom_test_", ignore_cleanup_errors=True) as tmp_root:
        tmp_path = Path(tmp_root)
        out_dir = tmp_path / "fixtures"
        sbx_dir = tmp_path / "sandbox"
        bin_dir = tmp_path / "bin"
        out_dir.mkdir(parents=True, exist_ok=True)
        sbx_dir.mkdir(parents=True, exist_ok=True)
        bin_dir.mkdir(parents=True, exist_ok=True)

        env = dict(os.environ)
        env["MANDOM_CC"] = cc
        env["MANDOM_TEST_OUT_DIR"] = str(out_dir)
        env["MANDOM_SANDBOX_DIR"] = str(sbx_dir)
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

        c_targets = [
            (
                "C99 V1.0 SDK 单元测试 (test_c_sdk.c)",
                bin_dir / f"test_c_sdk{exe_ext}",
                [
                    str(tests_dir / "test_c_sdk.c"),
                    str(sdk_dir / "mandom_blackbox.c"),
                ],
                [],
                True,
            ),
            (
                "C99 SDK MANDOM_ENABLE=0 编译期零开销构建校验",
                bin_dir / f"test_c_sdk_disabled{exe_ext}",
                [
                    str(sdk_dir / "mandom_blackbox.c"),
                    str(sdk_dir / "mandom_schema.c"),
                    str(sdk_dir / "mandom_export.c"),
                ],
                ["-DMANDOM_ENABLE=0", "-c"],
                False,
            ),
            (
                "C99 V2.0 自定义通道 SDK 单元测试 (test_schema_sdk.c)",
                bin_dir / f"test_schema_sdk{exe_ext}",
                [
                    str(tests_dir / "test_schema_sdk.c"),
                    str(sdk_dir / "mandom_blackbox.c"),
                    str(sdk_dir / "mandom_schema.c"),
                ],
                math_flags,
                True,
            ),
            (
                "C99 MXPT 可靠非阻塞导出单元测试 (test_reliable_export.c)",
                bin_dir / f"test_reliable_export{exe_ext}",
                [
                    str(tests_dir / "test_reliable_export.c"),
                    str(sdk_dir / "mandom_blackbox.c"),
                    str(sdk_dir / "mandom_schema.c"),
                    str(sdk_dir / "mandom_export.c"),
                ],
                [],
                True,
            ),
        ]

        steps_run = 0
        for title, out_bin, srcs, extra_flags, should_exec in c_targets:
            if "-c" in extra_flags:
                # 仅编译对象文件到临时目录验证 MANDOM_ENABLE=0 无警告无错误
                for s in srcs:
                    obj_out = bin_dir / (Path(s).stem + "_off.o")
                    compile_cmd = [
                        cc, "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror",
                        f"-I{sdk_dir}", *extra_flags, s, "-o", str(obj_out),
                    ]
                    ok, _ = _run_step(f"{title}: {Path(s).name}", compile_cmd, env)
                    steps_run += 1
                    if not ok:
                        return 1
                continue

            compile_cmd = [
                cc, "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror",
                f"-I{sdk_dir}", *srcs, "-o", str(out_bin), *extra_flags,
            ]
            ok, _ = _run_step(f"编译 {title}", compile_cmd, env)
            steps_run += 1
            if not ok:
                return 1
            if should_exec:
                ok, _ = _run_step(f"执行 {title}", [str(out_bin)], env)
                steps_run += 1
                if not ok:
                    return 1

        # 直接运行前端测试，单独记录 Node 启动和执行结果，避免嵌套在 Python 测试进程中。
        node = shutil.which("node")
        if node:
            for title, args in (
                ("工作台 JavaScript 语法", ["--check", str(ROOT_DIR / "studio/web/app.js")]),
                ("波形采样与回绕时间轴", [str(tests_dir / "test_time_axis.js")]),
            ):
                ok, _ = _run_step(title, [node, *args], env)
                steps_run += 1
                if not ok:
                    return 1
        elif env.get("GITHUB_ACTIONS") == "true":
            print("[ERROR] CI 需要 Node.js 执行前端回归")
            return 1
        else:
            print("[SKIP] 未安装 Node.js，跳过 JavaScript 语法和时间轴测试")

        py_suites = [
            "test_studio_e2e.py",
            "test_reliable_export_e2e.py",
            "test_checkpoint_consistency.py",
            "test_audit_fixes.py",
            "test_round2_audit.py",
            "test_capture_ui.py",
            "test_export_manager_interop.py",
            "test_evidence_separation.py",
            "test_offline_regression.py",
            "test_workbench.py",
            "test_lite_and_quick_pid.py",
            "test_vofa.py",
        ]
        for script_name in py_suites:
            script_path = tests_dir / script_name
            ok, _ = _run_step(f"Python 回归套件 ({script_name})", [sys.executable, str(script_path)], env)
            steps_run += 1
            if not ok:
                return 1

    total_s = time.perf_counter() - t_start
    print("\n" + "=" * 72)
    print(f"  [ALL PASS] 全部 {steps_run} 项构建与回归测试通过（总耗时 {total_s:.2f}s，临时目录已清理）")
    print("=" * 72)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
