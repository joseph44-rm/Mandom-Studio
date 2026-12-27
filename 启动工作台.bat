@echo off
chcp 65001 >nul
title Mandom-Studio 独立桌面应用
cd /d "%~dp0"

set "PY_CMD="
where python >nul 2>nul && (
    python --version >nul 2>nul && set "PY_CMD=python"
)
if not defined PY_CMD (
    if exist "C:\Program Files\Lenovo\VisionCore\python.exe" (
        set "PY_CMD=C:\Program Files\Lenovo\VisionCore\python.exe"
    )
)
if not defined PY_CMD (
    echo [错误] 未找到可用的 Python 3.10+ 环境，请先安装 Python。
    pause
    exit /b 1
)

echo [Mandom-Studio] 正在以独立桌面应用窗口启动（专属端口 19660）...
"%PY_CMD%" studio\server.py
pause
