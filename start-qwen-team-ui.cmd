@echo off
REM start-qwen-team-ui.cmd - Launch hardened local Web GUI for qwen-team (127.0.0.1:8088).
REM By default launches in the background so closing this window does NOT stop it,
REM waits until http://127.0.0.1:8088/api/status is ready, and opens the dashboard.
REM
REM Usage:
REM   start-qwen-team-ui.cmd                  (background + open browser)
REM   start-qwen-team-ui.cmd --no-open        (background, do not open browser)
REM   start-qwen-team-ui.cmd --foreground     (run in foreground in this terminal)
REM   start-qwen-team-ui.cmd --port 8088
REM   start-qwen-team-ui.cmd --token <token>
setlocal EnableExtensions EnableDelayedExpansion
title qwen-team Web UI (127.0.0.1:8088)

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "LOG=%ROOT%\qwen-team-ui.log"
set "ERRLOG=%ROOT%\qwen-team-ui.err.log"
set "PORT=8088"
set "TOKEN_ARG="
set "FOREGROUND=0"
set "OPEN_UI=1"

:parse_args
if "%~1"=="" goto args_done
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
if /i "%~1"=="--open" (
    set "OPEN_UI=1"
    shift
    goto parse_args
)
if /i "%~1"=="--port" (
    set "PORT=%~2"
    shift
    shift
    goto parse_args
)
if /i "%~1"=="--token" (
    set "TOKEN_ARG=--token %~2"
    shift
    shift
    goto parse_args
)
shift
goto parse_args

:args_done
set "PY="
if defined QWEN_PYTHON (
    if exist "%QWEN_PYTHON%" set "PY=%QWEN_PYTHON%"
)
if not defined PY (
    if exist "C:\actions-runner\python\python.exe" set "PY=C:\actions-runner\python\python.exe"
)
if not defined PY (
    if exist "%USERPROFILE%\.local\bin\python3.14.exe" set "PY=%USERPROFILE%\.local\bin\python3.14.exe"
)
if not defined PY (
    for /f "delims=" %%I in ('where python 2^>nul') do (
        echo %%I | findstr /i "WindowsApps" >nul
        if errorlevel 1 (
            if not defined PY set "PY=%%I"
        )
    )
)

if not defined PY (
    echo [ERROR] Could not find a non-WindowsApps Python executable. Set QWEN_PYTHON.
    if not defined QWEN_NOPAUSE pause
    exit /b 1
)

set "PYTHONUTF8=1"
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -match 'qwen_team_ui\.py' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1

if "%FOREGROUND%"=="1" (
    echo.
    echo === Starting qwen-team Web UI on http://127.0.0.1:%PORT%/ [foreground] ===
    "%PY%" "%ROOT%\agents\qwen_team_ui.py" --host 127.0.0.1 --port %PORT% %TOKEN_ARG%
    exit /b !errorlevel!
)

echo.
echo === Starting qwen-team Web UI on http://127.0.0.1:%PORT%/ ===
echo Log: %LOG%

set "EXTRA_ARGS="
if defined TOKEN_ARG set "EXTRA_ARGS=,'%TOKEN_ARG: =','%'"
powershell -NoProfile -Command "$argList = @('%ROOT%\agents\qwen_team_ui.py','--host','127.0.0.1','--port','%PORT%'); if ('%TOKEN_ARG%' -ne '') { $argList += ('%TOKEN_ARG%' -split ' ') }; Start-Process -FilePath '%PY%' -ArgumentList $argList -WindowStyle Hidden -RedirectStandardOutput '%LOG%' -RedirectStandardError '%ERRLOG%'"

set "READY=0"
for /L %%I in (1,1,20) do (
    if "!READY!"=="0" (
        curl.exe -sf --noproxy "*" -m 1 "http://127.0.0.1:%PORT%/api/status" >nul 2>&1
        if not errorlevel 1 set "READY=1"
    )
    if "!READY!"=="0" ping -n 2 127.0.0.1 >nul
)

curl.exe -sf --noproxy "*" -m 2 "http://127.0.0.1:%PORT%/api/status" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] qwen-team Web UI did not respond on http://127.0.0.1:%PORT%/api/status. Check %ERRLOG%
    if not defined QWEN_NOPAUSE pause
    exit /b 1
)

echo READY
echo   Dashboard: http://127.0.0.1:%PORT%/
if "%OPEN_UI%"=="1" start "" "http://127.0.0.1:%PORT%/"
exit /b 0
