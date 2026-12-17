@echo off
REM Start llama-swap unified proxy for C:\Qwen models (Qwen4-35B-A3B, Qwen3.8-Flash-Next, Qwen3.8-27B).
REM Binds 127.0.0.1:8080 by default (Windows Firewall is disabled on this host).
REM Usage:
REM   start-llama-swap.cmd             (binds 127.0.0.1:8080)
REM   start-llama-swap.cmd --lan       (binds 0.0.0.0:8080; requires QWEN_API_KEY)
REM   start-llama-swap.cmd --port 8080
setlocal EnableExtensions
title llama-swap Unified Server (C:\Qwen)

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "BIN=%ROOT%\bin\llama-swap.exe"
set "CFG=%ROOT%\llama-swap.yaml"
set "BIND_HOST=127.0.0.1"
set "PORT=8080"
set "LAN_MODE=0"

:parse_args
if "%~1"=="" goto args_done
if /i "%~1"=="--lan" (
    set "LAN_MODE=1"
    shift
    goto parse_args
)
if /i "%~1"=="--port" (
    set "PORT=%~2"
    shift
    shift
    goto parse_args
)
shift
goto parse_args

:args_done
if not exist "%BIN%" (
    echo [ERROR] Missing llama-swap binary: %BIN%
    exit /b 1
)
if not exist "%CFG%" (
    echo [ERROR] Missing llama-swap config: %CFG%
    exit /b 1
)

if "%LAN_MODE%"=="1" (
    if not defined QWEN_API_KEY (
        echo [ERROR] --lan requires QWEN_API_KEY to be set because Windows Firewall is disabled.
        exit /b 2
    )
    set "BIND_HOST=0.0.0.0"
)

call "%ROOT%\stop-qwen.cmd" --quiet

echo.
echo === Starting llama-swap on http://%BIND_HOST%:%PORT% ===
echo Config: %CFG%
"%BIN%" -config "%CFG%" -listen "%BIND_HOST%:%PORT%"
set "EC=%errorlevel%"
if not "%EC%"=="0" (
    echo.
    echo [ERROR] llama-swap exited with code %EC%.
    if not defined QWEN_NOPAUSE pause
)
exit /b %EC%
