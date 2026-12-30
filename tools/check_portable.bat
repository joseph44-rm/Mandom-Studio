@echo off
setlocal
chcp 65001 >nul
title Mandom-Studio 便携版环境自检
cd /d "%~dp0" || exit /b 1
echo 正在检查内置 Python、串口库和 GCC，并执行离线回放。无需连接硬件。
if not exist "runtime\python.exe" goto failed
if not exist "studio\doctor.py" goto failed
"runtime\python.exe" -X utf8 "studio\doctor.py" --check --portable
if errorlevel 1 goto failed
echo [通过] 可以双击「启动工作台.bat」开始调试。
if /i not "%~1"=="--no-pause" pause
exit /b 0

:failed
echo [未通过] 请将完整版 ZIP 全部解压到可写文件夹，保留 runtime、studio、sdk 和 samples。
echo 如仍有问题，请将此窗口的报错发给维护者。分享前请遮盖个人路径。
if /i not "%~1"=="--no-pause" pause
exit /b 1
