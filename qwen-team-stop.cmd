@echo off
REM qwen-team-stop.cmd - Stop all qwen-team services (pipeline, Web UI, llama-swap, llama-server)
REM and release GPU VRAM cleanly.
REM Usage: qwen-team-stop.cmd [--quiet]
setlocal EnableExtensions
title Stop qwen-team ^& Release GPU (C:\Qwen)

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "QUIET=0"
if /i "%~1"=="--quiet" set "QUIET=1"
if /i "%~1"=="-q" set "QUIET=1"

if "%QUIET%"=="0" (
    echo === Stopping qwen-team stack and releasing GPU VRAM ===
)

REM 1. Stop qwen_team.py and qwen_team_ui.py processes (anchored regex avoids test_qwen_team.py) and wait for exit
powershell -NoProfile -Command "$procs = @(Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -match '(?<![A-Za-z0-9_])qwen_team(?:_ui)?\.py\b' }); if ($procs.Count -gt 0) { if ($env:QUIET -ne '1') { Write-Host ('Stopping qwen-team Python processes (PID: ' + (($procs.ProcessId) -join ', ') + ') ...') -ForegroundColor Cyan }; foreach ($p in $procs) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }; foreach ($p in $procs) { Wait-Process -Id $p.ProcessId -Timeout 10 -ErrorAction SilentlyContinue } }"

REM 2. Stop llama-swap and llama-server + wait 2.5s for WDDM VRAM reclamation
call "%ROOT%\stop-qwen.cmd" --quiet

REM 3. Clean up .gpu.lock if present
if exist "%ROOT%\.gpu.lock" del /f /q "%ROOT%\.gpu.lock" >nul 2>&1

if "%QUIET%"=="0" (
    echo.
    echo All qwen-team services stopped.
    echo GPU VRAM [used / free / total]:
    nvidia-smi --query-gpu=memory.used,memory.free,memory.total --format=csv,noheader 2>nul
    echo.
    if not defined QWEN_NOPAUSE pause
)
exit /b 0
