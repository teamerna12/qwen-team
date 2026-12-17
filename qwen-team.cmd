@echo off
REM qwen-team.cmd - CLI wrapper for C:\Qwen\agents\qwen_team.py
REM Resolves non-WindowsApps Python in priority order:
REM   1. %QWEN_PYTHON%
REM   2. C:\actions-runner\python\python.exe
REM   3. %USERPROFILE%\.local\bin\python3.14.exe
REM   4. python on PATH (excluding WindowsApps)
setlocal EnableExtensions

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
"%PY%" "%ROOT%\agents\qwen_team.py" %*
exit /b %errorlevel%
