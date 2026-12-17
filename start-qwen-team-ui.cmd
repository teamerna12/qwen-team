@echo off
REM start-qwen-team-ui.cmd - Launch hardened local Web GUI for qwen-team (127.0.0.1:8088)
REM Usage: start-qwen-team-ui.cmd [--open] [--port 8088] [--token <token>]
setlocal EnableExtensions
title qwen-team Web UI (127.0.0.1:8088)

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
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
    exit /b 1
)

set "PYTHONUTF8=1"
"%PY%" "%ROOT%\agents\qwen_team_ui.py" --host 127.0.0.1 --port 8088 %*
exit /b %errorlevel%
