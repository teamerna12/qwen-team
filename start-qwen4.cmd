@echo off
REM Start Qwen4-35B-A3B server (LAN + Local, port 8080, 256K ctx, Vision + MTP + LoRA)
REM Stops any existing llama-server.exe first to free GPU VRAM.
REM Usage: start-qwen4.cmd [optional PowerShell args, e.g. -ApiKey "my-lan-key" -Port 8080]
setlocal EnableExtensions
title Qwen4-35B-A3B Server (C:\Qwen)

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

call "%ROOT%\stop-qwen.cmd" --quiet

echo.
echo === Starting Qwen4-35B-A3B Server ===
if defined QWEN_API_KEY (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\run-qwen4-server.ps1" -ApiKey "%QWEN_API_KEY%" %*
) else (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\run-qwen4-server.ps1" %*
)

set "EC=%errorlevel%"
if not "%EC%"=="0" (
    echo.
    echo [ERROR] Server exited with code %EC%.
    if not defined QWEN_NOPAUSE pause
)
exit /b %EC%
