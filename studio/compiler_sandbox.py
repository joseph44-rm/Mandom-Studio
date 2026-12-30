"""Mandom C 控制算法热编译沙盒（通过 GCC/Clang 编译为 DLL/SO 并用 ctypes 加载执行）。"""

from __future__ import annotations

import ctypes
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Optional, Dict, Any, List

ROOT_DIR = Path(__file__).resolve().parent.parent
SDK_C_DIR = ROOT_DIR / "sdk" / "c"
SANDBOX_DIR = Path(os.environ.get("MANDOM_SANDBOX_DIR") or (Path(__file__).resolve().parent / ".sandbox_build"))


class MandomAlgoInput(ctypes.Structure):
    _fields_ = [
        ("dt", ctypes.c_double),
        ("target", ctypes.c_double),
        ("measure", ctypes.c_double),
        ("rate", ctypes.c_double),
        ("prev_measure", ctypes.c_double),
        ("power_limit", ctypes.c_double),
        ("power_actual", ctypes.c_double),
        ("buffer_energy", ctypes.c_double),
        ("motor_rpm", ctypes.c_double),
        ("vision_valid", ctypes.c_double),
        ("vision_age_ms", ctypes.c_double),
        ("ctrl_mode", ctypes.c_double),
    ]


class MandomAlgoState(ctypes.Structure):
    _fields_ = [
        ("integral", ctypes.c_double),
        ("prev_err", ctypes.c_double),
        ("prev_target", ctypes.c_double),
        ("filtered_target", ctypes.c_double),
        ("prev_d", ctypes.c_double),
        ("last_out", ctypes.c_double),
        ("tick", ctypes.c_uint32),
        ("user_mem", ctypes.c_double * 8),
    ]


class MandomAlgoParam(ctypes.Structure):
    _fields_ = [
        ("kp", ctypes.c_double),
        ("ki", ctypes.c_double),
        ("kd", ctypes.c_double),
        ("kf", ctypes.c_double),
        ("max_out", ctypes.c_double),
        ("max_i", ctypes.c_double),
        ("aux", ctypes.c_double * 8),
    ]


class MandomAlgoOutput(ctypes.Structure):
    _fields_ = [
        ("cmd_out", ctypes.c_double),
        ("p_term", ctypes.c_double),
        ("i_term", ctypes.c_double),
        ("d_term", ctypes.c_double),
        ("aux_out", ctypes.c_double * 4),
    ]


BUNDLED_CC = ROOT_DIR / "runtime/gcc/bin/gcc.exe"


def _compiler_env(path: str):
    """仅在包内 GCC 子进程中隔离电脑上其他交叉编译工具链的搜索路径。"""
    if Path(path) != BUNDLED_CC:
        return None
    env = os.environ.copy()
    for key in ("GCC_EXEC_PREFIX", "COMPILER_PATH", "LIBRARY_PATH", "CPATH",
                "C_INCLUDE_PATH", "CPLUS_INCLUDE_PATH", "OBJC_INCLUDE_PATH"):
        env.pop(key, None)
    windows = Path(os.environ["SystemRoot"])
    env["PATH"] = os.pathsep.join(map(str, (BUNDLED_CC.parent, windows / "System32", windows)))
    return env


def _can_run_compiler(path: str) -> bool:
    try:
        res = subprocess.run(
            [path, "--version"], env=_compiler_env(path), errors="replace",
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
        return res.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


_CACHED_COMPILER: Optional[str] = None
_COMPILER_SEARCHED = False


def find_c_compiler() -> Optional[str]:
    """自动探测系统中可用且真正能执行的 GCC / Clang 编译器。"""
    global _CACHED_COMPILER, _COMPILER_SEARCHED
    if _COMPILER_SEARCHED:
        return _CACHED_COMPILER

    # 完整包优先使用同目录工具链，主服务和每次新建的计算进程遵循同一规则。
    if sys.platform == "win32" and BUNDLED_CC.is_file() and _can_run_compiler(str(BUNDLED_CC)):
        _CACHED_COMPILER = str(BUNDLED_CC)
        _COMPILER_SEARCHED = True
        return _CACHED_COMPILER

    candidates: List[str] = []
    env_cc = os.environ.get("MANDOM_CC")
    if env_cc:
        candidates.append(env_cc)

    # 源码版或轻量包继续探测本机工具链。
    known_win_paths = [
        r"C:\Program Files\JetBrains\CLion\bin\mingw\bin\gcc.exe",
        r"C:\msys64\mingw64\bin\gcc.exe",
        r"C:\msys64\ucrt64\bin\gcc.exe",
        r"D:\mingw64\bin\gcc.exe",
        r"D:\Dev-Cpp\TDM-GCC-64\bin\gcc.exe",
    ]
    if sys.platform == "win32":
        clion_root = Path("D:/")
        if clion_root.exists():
            for p in sorted(clion_root.glob("CLion*/bin/mingw/bin/gcc.exe"), reverse=True):
                candidates.append(str(p))
        candidates.extend(known_win_paths)

    for name in ("gcc", "clang", "cc"):
        found = shutil.which(name)
        if found:
            candidates.append(found)

    seen = set()
    for c in candidates:
        norm = os.path.normcase(os.path.abspath(c)) if os.path.exists(c) else c
        if norm in seen:
            continue
        seen.add(norm)
        if os.path.exists(c) and _can_run_compiler(c):
            _CACHED_COMPILER = c
            break

    _COMPILER_SEARCHED = True
    return _CACHED_COMPILER


def get_compiler_info() -> Dict[str, Any]:
    cc = find_c_compiler()
    if not cc:
        return {"available": False, "path": None, "version": "未检测到可用 GCC/Clang"}
    try:
        res = subprocess.run([cc, "--version"], capture_output=True, text=True, timeout=4,
                             env=_compiler_env(cc), errors="replace")
        first_line = (res.stdout or res.stderr).splitlines()[0].strip() if (res.stdout or res.stderr) else "unknown"
    except Exception:
        first_line = "unknown"
    return {"available": True, "path": cc, "version": first_line, "bundled": Path(cc) == BUNDLED_CC}


def make_param_struct(params: Dict[str, Any]) -> MandomAlgoParam:
    p = MandomAlgoParam()
    p.kp = float(params.get("kp", 0.0))
    p.ki = float(params.get("ki", 0.0))
    p.kd = float(params.get("kd", 0.0))
    p.kf = float(params.get("kf", 0.0))
    p.max_out = float(params.get("max_out", 16384.0))
    p.max_i = float(params.get("max_i", 5000.0))
    aux_list = params.get("aux", [])
    for i in range(8):
        p.aux[i] = float(aux_list[i]) if i < len(aux_list) else 0.0
    return p


class CompiledAlgo:
    """封装已热编译加载的 C 控制算法动态库。"""

    def __init__(self, lib_path: Path, compile_ms: float, cache_hit: bool = False):
        self.lib_path = lib_path
        self.compile_ms = compile_ms
        self.cache_hit = cache_hit
        self._lib = ctypes.CDLL(str(lib_path))
        self._step_fn = self._lib.Mandom_AlgoStep
        self._step_fn.argtypes = [
            ctypes.POINTER(MandomAlgoInput),
            ctypes.POINTER(MandomAlgoState),
            ctypes.POINTER(MandomAlgoParam),
            ctypes.POINTER(MandomAlgoOutput),
        ]
        self._step_fn.restype = None

    def fresh_instance(self) -> "CompiledAlgo":
        """独立动态库映像，防止扫描候选之间共享函数 static 或全局状态。"""
        copy = self.lib_path.with_name(f"candidate_{uuid.uuid4().hex}{self.lib_path.suffix}")
        shutil.copyfile(self.lib_path, copy)
        return CompiledAlgo(copy, self.compile_ms, cache_hit=True)

    def step(
        self,
        algo_in: MandomAlgoInput,
        state: MandomAlgoState,
        param: MandomAlgoParam,
        out: MandomAlgoOutput,
    ) -> None:
        self._step_fn(
            ctypes.byref(algo_in),
            ctypes.byref(state),
            ctypes.byref(param),
            ctypes.byref(out),
        )


def _normalize_include_paths(source_code: str) -> str:
    """兼容用户直接粘贴 examples/ 目录源码时的相对路径 #include "../mandom_algo_api.h"。"""
    return source_code.replace('#include "../mandom_algo_api.h"', '#include "mandom_algo_api.h"')


def compile_c_algo(source_code: str, force_fresh_instance: bool = False) -> CompiledAlgo:
    """将用户提交的 C 控制代码编译为临时动态库（同源码默认命中缓存；force_fresh_instance=True 用于生成全新静态数据段实例）。"""
    cc = find_c_compiler()
    if not cc:
        raise RuntimeError("未检测到可用的 GCC/Clang 编译器，请安装 MinGW/GCC 或设置环境变量 MANDOM_CC")

    sandbox_dir = Path(os.environ.get("MANDOM_SANDBOX_DIR") or SANDBOX_DIR).resolve()
    sandbox_dir.mkdir(parents=True, exist_ok=True)
    normalized = _normalize_include_paths(source_code)
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    suffix = f"_{uuid.uuid4().hex[:8]}" if force_fresh_instance else ""
    ext = ".dll" if sys.platform == "win32" else ".so"
    src_path = sandbox_dir / f"algo_{digest}{suffix}.c"
    lib_path = sandbox_dir / f"algo_{digest}{suffix}{ext}"

    if not force_fresh_instance and lib_path.exists():
        return CompiledAlgo(lib_path=lib_path, compile_ms=0.5, cache_hit=True)

    src_path.write_text(normalized, encoding="utf-8")
    flags = ["-std=c99", "-O2", "-shared", "-Wall"]
    options = dict(capture_output=True, text=True, timeout=15, check=False, errors="replace")
    t0 = time.perf_counter()
    if Path(cc) == BUNDLED_CC:
        # 部分 Windows 区域设置下 collect2/ld 会把非本地编码的目录替换为问号。
        # 给工具、库、SDK 和中间文件都传相对路径，最终由 Python 跨目录复制 DLL。
        with tempfile.TemporaryDirectory(dir=ROOT_DIR, prefix="mandom-cc-") as stage:
            work = Path(stage).name
            env = _compiler_env(cc)
            env.update(TMPDIR=work, TEMP=work, TMP=work)
            shutil.copyfile(src_path, Path(stage) / src_path.name)
            # GCC 会把 TEMP 扩展成绝对路径。让汇编器按相对输出名生成 .o，
            # .i/.s/.o 随本次独立的 TemporaryDirectory 一并清理。
            cmd = [cc, *flags, "-save-temps=obj", "-Bruntime/gcc/bin/", "-Bruntime/gcc/libexec/gcc/",
                   "-Bruntime/gcc/lib/gcc/", "-Bruntime/gcc/lib/", "-Isdk/c",
                   f"{work}/{src_path.name}", "-o", f"{work}/{lib_path.name}"]
            res = subprocess.run(cmd, cwd=ROOT_DIR, env=env, **options)
            built = Path(stage) / lib_path.name
            if res.returncode == 0 and built.exists():
                shutil.copyfile(built, lib_path)
    else:
        cmd = [cc, *flags, f"-I{SDK_C_DIR}", str(src_path), "-o", str(lib_path)]
        if sys.platform != "win32":
            cmd.insert(4, "-fPIC")
            cmd.append("-lm")
        res = subprocess.run(cmd, **options)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if res.returncode != 0 or not lib_path.exists():
        err_text = (res.stderr or res.stdout or "未知编译错误").strip()
        raise RuntimeError(f"C 代码编译失败：\n{err_text}")

    return CompiledAlgo(lib_path=lib_path, compile_ms=round(elapsed_ms, 1), cache_hit=False)
