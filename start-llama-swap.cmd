@echo off
REM Start llama-swap unified proxy for C:\Qwen models (Qwen4-35B-A3B, Qwen3.8-Flash-Next, Qwen3.8-27B).
REM Binds 127.0.0.1:8080 by default (Windows Firewall is disabled on this host).
REM By default launches llama-swap in the background so closing this window does NOT stop it,
REM waits until http://127.0.0.1:8080/running is ready, and opens http://127.0.0.1:8080/ui/.
REM
REM Usage:
REM   start-llama-swap.cmd                  (background + open UI)
REM   start-llama-swap.cmd --no-open        (background, do not open browser)
REM   start-llama-swap.cmd --foreground     (run in foreground in this terminal)
REM   start-llama-swap.cmd --port 8080
setlocal EnableExtensions EnableDelayedExpansion
title llama-swap Unified Server (C:\Qwen)

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "BIN=%ROOT%\bin\llama-swap.exe"
set "CFG=%ROOT%\llama-swap.yaml"
set "LOG=%ROOT%\llama-swap.log"
set "ERRLOG=%ROOT%\llama-swap.err.log"
set "BIND_HOST=127.0.0.1"
set "PORT=8080"
set "LAN_MODE=0"
set "FOREGROUND=0"
set "OPEN_UI=1"

:parse_args
if "%~1"=="" goto args_done
if /i "%~1"=="--lan" (
    set "LAN_MODE=1"
    shift
    goto parse_args
)
if /i "%~1"=="--foreground" (
    set "FOREGROUND=1"
    set "OPEN_UI=0"
    shift
    goto parse_args
)
if /i "%~1"=="--no-open" (
    set "OPEN_UI=0"
    shift
    goto parse_args
)
if /i "%~1"=="--port" (
    if "%~2"=="" (
        echo [ERROR] --port requires a numeric port value.
        exit /b 2
    )
    set "PORT=%~2"
    shift
    shift
    goto parse_args
)
shift
goto parse_args

:args_done
powershell -NoProfile -Command "$p=0; if (-not [int]::TryParse($env:PORT,[ref]$p) -or $p -lt 1 -or $p -gt 65535) { exit 1 }"
if errorlevel 1 (
    echo [ERROR] Invalid port: !PORT!
    if not defined QWEN_NOPAUSE pause
    exit /b 2
)
if not exist "%BIN%" (
    echo [ERROR] Missing llama-swap binary: %BIN%
    if not defined QWEN_NOPAUSE pause
    exit /b 1
)
if not exist "%CFG%" (
    echo [ERROR] Missing llama-swap config: %CFG%
    if not defined QWEN_NOPAUSE pause
    exit /b 1
)

if "%LAN_MODE%"=="1" (
    powershell -NoProfile -Command "if ((Get-Content -LiteralPath $env:CFG -Raw) -notmatch '(?m)^apiKeys\s*:\s*(\[\s*[^\s\]#]+|\r?\n[ \t]+-[ \t]+[^\s#]+)') { exit 1 }"
    if errorlevel 1 (
        echo [ERROR] --lan requires non-empty top-level apiKeys configured in %CFG% because Windows Firewall is disabled.
        if not defined QWEN_NOPAUSE pause
        exit /b 2
    )
    set "BIND_HOST=0.0.0.0"
)

call "%ROOT%\stop-qwen.cmd" --quiet

if "%FOREGROUND%"=="1" (
    echo.
    echo === Starting llama-swap on http://%BIND_HOST%:%PORT% [foreground] ===
    echo Config: %CFG%
    "%BIN%" -config "%CFG%" -listen "%BIND_HOST%:%PORT%"
    set "EC=!errorlevel!"
    if not "!EC!"=="0" (
        echo.
        echo [ERROR] llama-swap exited with code !EC!.
        if not defined QWEN_NOPAUSE pause
    )
    exit /b !EC!
)

echo.
echo === Starting llama-swap on http://%BIND_HOST%:%PORT% ===
echo Config: %CFG%
echo Log   : %LOG%

powershell -NoProfile -Command "$q=[char]34; $argList = @('-config', ($q + $env:CFG + $q), '-listen', ($env:BIND_HOST + ':' + $env:PORT)); Start-Process -FilePath $env:BIN -ArgumentList $argList -WindowStyle Hidden -RedirectStandardOutput $env:LOG -RedirectStandardError $env:ERRLOG"

set "READY=0"
for /L %%I in (1,1,20) do (
    if "!READY!"=="0" (
        curl.exe -sf --noproxy "*" -m 1 "http://127.0.0.1:%PORT%/running" >nul 2>&1
        if not errorlevel 1 set "READY=1"
    )
    if "!READY!"=="0" ping -n 2 127.0.0.1 >nul
)

curl.exe -sf --noproxy "*" -m 2 "http://127.0.0.1:%PORT%/running" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] llama-swap did not respond on http://127.0.0.1:%PORT%/running. Check %ERRLOG%
    if not defined QWEN_NOPAUSE pause
    exit /b 1
)

echo READY
echo   UI  : http://127.0.0.1:%PORT%/ui/
echo   API : http://127.0.0.1:%PORT%/v1
if "%OPEN_UI%"=="1" start "" "http://127.0.0.1:%PORT%/ui/"
exit /b 0
