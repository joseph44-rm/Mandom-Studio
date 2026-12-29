@echo off
setlocal
chcp 65001 >nul
rem Keep redirected Python output UTF-8 even on non-Chinese Windows.
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
title Mandom-Studio 离线调试工作台
cd /d "%~dp0" || exit /b 1

set "PY_CMD="
set "PY_ARGS="
if exist "runtime\python.exe" call :probe "runtime\python.exe"
if not defined PY_CMD if exist ".venv\Scripts\python.exe" call :probe ".venv\Scripts\python.exe"
if not defined PY_CMD for /f "delims=" %%I in ('where.exe python.exe 2^>nul') do (
    if not defined PY_CMD if /i not "%%I"=="%LOCALAPPDATA%\Microsoft\WindowsApps\python.exe" call :probe "%%I"
)
if not defined PY_CMD call :probe "py" -3
if not defined PY_CMD if exist "%ProgramFiles%\Lenovo\VisionCore\python.exe" call :probe "%ProgramFiles%\Lenovo\VisionCore\python.exe"
if not defined PY_CMD if exist "%LOCALAPPDATA%\Microsoft\WindowsApps\python.exe" call :probe "%LOCALAPPDATA%\Microsoft\WindowsApps\python.exe"
if not defined PY_CMD (
    echo [错误] 需要可用的 Python 3.10 或更高版本，请安装后重新启动。
    if /i not "%~1"=="--check" pause
    exit /b 1
)

"%PY_CMD%" %PY_ARGS% studio\doctor.py "%~1"
if errorlevel 1 (
    echo [错误] 请确认已完整解压工程，并检查上面的启动错误。
    if /i not "%~1"=="--check" pause
    exit /b 1
)
if /i "%~1"=="--check" exit /b 0
echo [Mandom-Studio] 正在启动。请保留此窗口，若浏览器未打开，请复制下方服务地址。
"%PY_CMD%" %PY_ARGS% studio\server.py
pause
exit /b

:probe
"%~1" %2 -c "import sys;sys.exit(sys.version_info[:2] < (3,10))" >nul 2>nul
if errorlevel 1 exit /b
set "PY_CMD=%~1"
set "PY_ARGS=%2"
exit /b 0
