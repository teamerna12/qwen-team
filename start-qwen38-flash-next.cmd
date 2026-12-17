@echo off
REM Start Qwen3.8-Flash-Next server (LAN + Local, port 8080, 64K ctx, Heavy Coding)
REM Stops any existing llama-server.exe first to free GPU VRAM.
REM Usage: start-qwen38-flash-next.cmd [optional PowerShell args, e.g. -ApiKey "my-lan-key" -Port 8080]
setlocal EnableExtensions
title Qwen3.8-Flash-Next Server (C:\Qwen)

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

call "%ROOT%\stop-qwen.cmd" --quiet

echo.
echo === Starting Qwen3.8-Flash-Next Server ===
if defined QWEN_API_KEY (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\run-qwen38-flash-next-server.ps1" -ApiKey "%QWEN_API_KEY%" %*
) else (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\run-qwen38-flash-next-server.ps1" %*
)

set "EC=%errorlevel%"
if not "%EC%"=="0" (
    echo.
    echo [ERROR] Server exited with code %EC%.
    if not defined QWEN_NOPAUSE pause
)
exit /b %EC%
