"""从当前已跟踪文件生成 Windows x64 便携版。只在打包时下载依赖。"""
from __future__ import annotations

import argparse
import hashlib
from io import BytesIO
from pathlib import Path
import shutil
import subprocess
import tempfile
import tarfile
from urllib.request import urlopen
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ("https://www.python.org/ftp/python/3.13.12/python-3.13.12-embed-amd64.zip",
          "76f238f606250c87c6beac75dccd35ee99070a13490555936abb6cb64ecce3d0")
SERIAL = ("https://files.pythonhosted.org/packages/1e/7d/ae3f0a63f41e4d2f6cb66a5b57197850f919f59e558159a4dd3a818f5082/pyserial-3.5.tar.gz",
          "3c77e014170dfffbd816e6ffc205e9842efb10be9f58ec16d3e8675b4925cddb")


KIT_URL = "https://github.com/skeeto/w64devkit/releases/download/v2.12.1/"
GCC = (KIT_URL + "w64devkit-x64-2.12.1.7z.exe",
       "4b83a2d99084cd47a63d7845cfcf6cb21423a2b941ef59f7b17d152d82e3333a")
SOURCE_SHA = "6ac566a3322bb38fa738fbc7b49b383bb4f8527af70ce1f2fc7c71ff86951ff1"


def dependency(cache: Path, url: str, digest: str) -> BytesIO:
    file = cache / url.rsplit("/", 1)[-1]
    if file.exists():
        data = file.read_bytes()
    else:
        with urlopen(url, timeout=300) as response:
            data = response.read()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"依赖校验失败，请检查 {file}")
    if not file.exists():
        file.write_bytes(data)
    return BytesIO(data)


def add_gcc(out: ZipFile, runtime: str, archive: BytesIO) -> None:
    """仅提取工作台编译 x64 C 代码所需的文件，不运行自解压程序。"""
    target = "gcc/x86_64-w64-mingw32/16.2.0"
    members = [
        "VERSION.txt", "README.md", "COPYING.MinGW-w64-runtime.txt", "Dockerfile", "src",
        "bin/gcc.exe", "bin/as.exe", "bin/ld.exe",
        f"libexec/{target}/cc1.exe", f"libexec/{target}/collect2.exe",
        "include", f"lib/{target}/include", f"lib/{target}/include-fixed",
        *(f"lib/{target}/{name}" for name in (
            "crtbegin.o", "crtend.o", "crtfastmath.o", "libgcc.a", "libatomic.a", "libssp.a",
            "libssp_nonshared.a")),
        "lib/crt2.o", "lib/dllcrt2.o",
        *("lib/lib" + name + ".a" for name in (
            "mingw32", "mingwex", "mingwthrd", "moldname", "msvcrt", "kernel32", "pthread",
            "winpthread", "advapi32", "shell32", "user32", "m", "chkstk", "memory")),
    ]
    with tempfile.TemporaryDirectory(prefix="mandom-pack-") as tmp:
        base = Path(tmp)
        data = archive.getvalue()
        (base / "kit.7z").write_bytes(data[data.index(b"7z\xbc\xaf\x27\x1c"):])
        # Windows 自带的 bsdtar、或打包机上的 7-Zip。使用者只需解压最终的 ZIP。
        paths = ["w64devkit/" + name for name in members]
        seven = shutil.which("7z") or shutil.which("7zz")
        if seven:
            cmd = [seven, "x", "-y", "-bd", "kit.7z", "-xr!c++", *paths]
        else:
            tar = shutil.which("bsdtar") or shutil.which("tar.exe")
            if not tar:
                raise RuntimeError("生成完整版需要 bsdtar 或 7-Zip，亦可用 --lite 生成轻量版")
            cmd = [tar, "-xf", "kit.7z", "--exclude", "*/include/c++", *paths]
        subprocess.run(cmd, cwd=base, check=True)
        kit = base / "w64devkit"
        for name in [*members, "include/math.h", "include/stdint.h", f"lib/{target}/include/stddef.h"]:
            if not (kit / name).exists():
                raise RuntimeError(f"GCC 组件缺失 {name}")
        for path in sorted(kit.rglob("*")):
            if path.is_file():
                out.write(path, runtime + "gcc/" + path.relative_to(kit).as_posix())
    for title in ("GPL-3.0", "LGPL-3.0", "LGPL-2.1", "GCC-Runtime-Exception", "MinGW-w64", "xxHash", "Zstandard"):
        path = ROOT / "tools/gcc-licenses" / (title + ".txt")
        out.write(path, runtime + "gcc/licenses/" + path.name)
    out.writestr(runtime + "gcc/SOURCES.txt", (
        "w64devkit 2.12.1 (Windows x64 C subset, GCC 16.2.0, GNU binutils 2.47, MinGW-w64 14.0.0)\n"
        "Unmodified binaries selected for building Mandom-Studio C99 controller DLLs.\n"
        "Sources for this build (free download, no installation required):\n"
        + KIT_URL + "source.tar\nSHA256 " + SOURCE_SHA + "\n"
        "Build scripts and patches: Dockerfile and src/ in this directory, also available at\n"
        "https://github.com/skeeto/w64devkit/tree/v2.12.1\n"
        "GCC and binutils: GNU GPL v3 or later. See licenses/ and COPYING.MinGW-w64-runtime.txt.\n"
        "The GCC Runtime Library Exception applies to the covered runtime components.\n"
        "Original binary distribution:\n" + GCC[0] + "\nSHA256 " + GCC[1] + "\n"
    ))


def build(output: Path, cache: Path, *, lite: bool = False) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    python = dependency(cache, *PYTHON)
    serial = dependency(cache, *SERIAL)
    compiler = None if lite else dependency(cache, *GCC)
    # 仅复制发行文件。排除用户录制、沙盒产物、临时文件以及本机虚拟环境。
    files = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "README.md", "启动工作台.bat",
         "studio", "samples", "sdk/c"], cwd=ROOT).decode("utf8").split("\0")
    output.parent.mkdir(parents=True, exist_ok=True)
    # 成功关闭 ZIP 后才替换成品，解包或校验失败时保留上一次可用版本。
    with tempfile.TemporaryDirectory(dir=output.parent) as staging:
        pending = Path(staging) / output.name
        with ZipFile(pending, "w", compression=ZIP_DEFLATED) as out:
            write_bundle(out, files, python, serial, compiler)
        pending.replace(output)
    print(output.resolve())


def write_bundle(out, files, python, serial, compiler):
    prefix = "Mandom-Studio/"
    runtime = prefix + "runtime/"
    for name in files:
        if not name or name.startswith(("samples/captures/", "studio/.sandbox_build/")):
            continue
        data = (ROOT / name).read_bytes()
        if name.endswith(".bat"):
            data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        out.writestr(prefix + name, data)
    with ZipFile(python) as src:
        for name in src.namelist():
            data = src.read(name)
            if name == "python313._pth":
                # 子进程从临时目录执行 analysis_worker.py，也需要找到 studio 模块。
                data = b"python313.zip\r\n.\r\n../studio\r\n"
            out.writestr(runtime + name, data)
    with tarfile.open(fileobj=serial, mode="r:gz") as src:
        for item in src:
            name = item.name.removeprefix("pyserial-3.5/")
            if name == "LICENSE.txt":
                name = "pyserial-LICENSE.txt"
            elif not (item.isfile() and name.startswith("serial/") and name.endswith(".py")):
                continue
            out.writestr(runtime + name, src.extractfile(item).read())
    if compiler is not None:
        add_gcc(out, runtime, compiler)
        script = (ROOT / "tools/check_portable.bat").read_bytes()
        out.writestr(prefix + "检查运行环境.bat", script.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    compiler_note = ("轻量版的深度分析另需电脑上的 GCC 或 Clang。" if compiler is None else
                     "完整版内置 GCC 16.2.0。遇到启动或编译问题可双击「检查运行环境.bat」。源码与许可见 runtime/gcc/SOURCES.txt。")
    out.writestr(prefix + "先读我.txt", (
        "请先完整解压到可写的文件夹，再双击「启动工作台.bat」。请保留命令行窗口。\r\n"
        "首次体验可点「打开 200 Hz 练习日志」。看波形、快速 PID、串口录制无需安装依赖。\r\n"
        f"{compiler_note}仅运行可信代码。\r\n"
        "录制请先关闭其他串口工具，结束点「停止并保存」。换版本前备份 samples/captures 文件夹。\r\n"
        "附带 Windows x64 Python 3.13.12 和 pyserial 3.5，许可证位于 runtime 文件夹。\r\n"
    ).encode("utf-8-sig"))



if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=ROOT / "dist/cache")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--lite", action="store_true", help="不集成编译器，保留原轻量包")
    args = parser.parse_args()
    name = "Mandom-Studio-win-x64" + ("-lite" if args.lite else "") + ".zip"
    build(args.output or ROOT / "dist" / name, args.cache, lite=args.lite)
