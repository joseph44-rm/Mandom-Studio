"""从当前已跟踪文件生成 Windows x64 便携版。只在打包时下载依赖。"""
from __future__ import annotations

import argparse
import hashlib
from io import BytesIO
from pathlib import Path
import subprocess
import tarfile
from urllib.request import urlopen
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ("https://www.python.org/ftp/python/3.13.12/python-3.13.12-embed-amd64.zip",
          "76f238f606250c87c6beac75dccd35ee99070a13490555936abb6cb64ecce3d0")
SERIAL = ("https://files.pythonhosted.org/packages/1e/7d/ae3f0a63f41e4d2f6cb66a5b57197850f919f59e558159a4dd3a818f5082/pyserial-3.5.tar.gz",
          "3c77e014170dfffbd816e6ffc205e9842efb10be9f58ec16d3e8675b4925cddb")


def dependency(cache: Path, url: str, digest: str) -> BytesIO:
    file = cache / url.rsplit("/", 1)[-1]
    if file.exists():
        data = file.read_bytes()
    else:
        with urlopen(url, timeout=120) as response:
            data = response.read()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"依赖校验失败，请检查 {file}")
    if not file.exists():
        file.write_bytes(data)
    return BytesIO(data)


def build(output: Path, cache: Path) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    python = dependency(cache, *PYTHON)
    serial = dependency(cache, *SERIAL)
    # 仅复制发行文件。排除用户录制、沙盒产物、临时文件以及本机虚拟环境。
    files = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "README.md", "启动工作台.bat",
         "studio", "samples", "sdk/c"], cwd=ROOT).decode("utf8").split("\0")
    prefix = "Mandom-Studio/"
    runtime = prefix + "runtime/"
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as out:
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
        out.writestr(prefix + "先读我.txt", (
            "请先完整解压到可写的文件夹，再双击「启动工作台.bat」。请保留命令行窗口。\r\n"
            "首次体验可点「打开 200 Hz 练习日志」。看波形、快速 PID、串口录制无需安装依赖。\r\n"
            "C 自检和推演另需电脑上的 GCC 或 Clang。仅运行可信代码。\r\n"
            "录制请先关闭其他串口工具，结束点「停止并保存」。换版本前备份 samples/captures 文件夹。\r\n"
            "附带 Windows x64 Python 3.13.12 和 pyserial 3.5，许可证位于 runtime 文件夹。\r\n"
        ).encode("utf-8-sig"))
    print(output.resolve())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=ROOT / "dist/cache")
    parser.add_argument("--output", type=Path, default=ROOT / "dist/Mandom-Studio-win-x64.zip")
    args = parser.parse_args()
    build(args.output, args.cache)
