@echo off
REM Switch between local Qwen models in C:\Qwen (Qwen4-35B-A3B <-> Qwen3.8-Flash-Next)
REM Usage:
REM   switch-model.cmd                  (interactive menu)
REM   switch-model.cmd qwen4            (switch to Qwen4-35B-A3B)
REM   switch-model.cmd qwen38           (switch to Qwen3.8-Flash-Next)
REM   switch-model.cmd status           (show current model, LAN URL, and VRAM)
REM   switch-model.cmd stop             (stop llama-server)
REM Optional: set QWEN_API_KEY=your-key before running, or QWEN_NOPAUSE=1 to skip pause.
setlocal EnableExtensions
title Qwen Model Switcher (C:\Qwen)

set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "PORT=8080"

set "ARG=%~1"
if /i "%ARG%"=="qwen4"  goto do_qwen4
if /i "%ARG%"=="4"      goto do_qwen4
if /i "%ARG%"=="qwen38" goto do_qwen38
if /i "%ARG%"=="38"     goto do_qwen38
if /i "%ARG%"=="flash"  goto do_qwen38
if /i "%ARG%"=="status" goto do_status
if /i "%ARG%"=="stop"   goto do_stop
if not "%ARG%"==""      goto usage

:menu
cls
echo ============================================================
echo   Qwen Model Switcher (C:\Qwen)
echo ============================================================
call :show_status
echo.
echo   [1] Qwen4-35B-A3B       (Fast / Daily / Vision / 256K ctx)
echo   [2] Qwen3.8-Flash-Next  (Heavy Coding / 125B MoE / 64K ctx)
echo   [3] Refresh Status
echo   [4] Stop Qwen Server    (Free GPU VRAM)
echo   [0] Exit
echo ============================================================
set "CHOICE="
set /p "CHOICE=Select option [0-4]: "

if "%CHOICE%"=="1" goto do_qwen4
if "%CHOICE%"=="2" goto do_qwen38
if "%CHOICE%"=="3" goto menu
if "%CHOICE%"=="4" goto do_stop
if "%CHOICE%"=="0" exit /b 0
goto menu

:do_qwen4
echo.
echo === Switching to Qwen4-35B-A3B ===
call "%ROOT%\stop-qwen.cmd" --quiet
start "Qwen4-35B-A3B Server" cmd /k ""%ROOT%\start-qwen4.cmd""
call :wait_ready "Qwen4-35B-A3B" 90
goto end_action

:do_qwen38
echo.
echo === Switching to Qwen3.8-Flash-Next ===
call "%ROOT%\stop-qwen.cmd" --quiet
start "Qwen3.8-Flash-Next Server" cmd /k ""%ROOT%\start-qwen38-flash-next.cmd""
call :wait_ready "Qwen3.8-Flash-Next" 180
goto end_action

:do_stop
echo.
set "QWEN_NOPAUSE_SAVED=%QWEN_NOPAUSE%"
set "QWEN_NOPAUSE=1"
call "%ROOT%\stop-qwen.cmd"
set "QWEN_NOPAUSE=%QWEN_NOPAUSE_SAVED%"
goto end_action

:do_status
echo.
call :show_status
goto end_action

:usage
echo Usage: %~nx0 [qwen4 ^| qwen38 ^| status ^| stop]
exit /b 2

:end_action
echo.
if "%ARG%"=="" (
    pause
    goto menu
)
if not defined QWEN_NOPAUSE pause
exit /b 0

REM ------------------------------------------------------------ helpers

:show_status
powershell -NoProfile -Command "$p = @(Get-Process -Name 'llama-server' -ErrorAction SilentlyContinue); $lan = (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.InterfaceAlias -notlike '*Loopback*' -and $_.IPAddress -notlike '169.254.*' -and $_.PrefixOrigin -ne 'WellKnown' } | Select-Object -First 1 -ExpandProperty IPAddress); if ($p.Count -eq 0) { Write-Host '  Server : STOPPED' -ForegroundColor Yellow } else { $ready = $false; try { $r = Invoke-WebRequest -Uri 'http://127.0.0.1:%PORT%/health' -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop; if ($r.StatusCode -eq 200) { $ready = $true } } catch {}; $id = 'unknown'; try { $hdr = @{}; if ($env:QWEN_API_KEY) { $hdr['Authorization'] = 'Bearer ' + $env:QWEN_API_KEY }; $m = Invoke-RestMethod -Uri 'http://127.0.0.1:%PORT%/v1/models' -Headers $hdr -TimeoutSec 2 -ErrorAction Stop; if ($m.data[0].id) { $id = $m.data[0].id } } catch { $cmd = (Get-CimInstance Win32_Process -Filter ('ProcessId=' + $p[0].Id) -ErrorAction SilentlyContinue).CommandLine; if ($cmd -match '--alias\s+(\S+)') { $id = $Matches[1] } }; if ($ready) { Write-Host ('  Server : READY  (Model: ' + $id + ', PID: ' + ($p.Id -join ',') + ')') -ForegroundColor Green } else { Write-Host ('  Server : STARTING / LOADING (Model: ' + $id + ', PID: ' + ($p.Id -join ',') + ')') -ForegroundColor Cyan }; Write-Host ('  Local  : http://127.0.0.1:%PORT%/v1') -ForegroundColor Gray; if ($lan) { Write-Host ('  LAN    : http://' + $lan + ':%PORT%/v1') -ForegroundColor Gray } }; $v = (& nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader 2>$null); if ($v) { Write-Host ('  VRAM   : ' + $v.Trim()) -ForegroundColor DarkCyan }"
exit /b 0

:wait_ready
set "TARGET_MODEL=%~1"
set "MAX_SEC=%~2"
echo Waiting for %TARGET_MODEL% to finish loading (up to %MAX_SEC%s) ...
powershell -NoProfile -Command "$max = [int]%MAX_SEC%; $sw = [Diagnostics.Stopwatch]::StartNew(); while ($sw.Elapsed.TotalSeconds -lt $max) { try { $r = Invoke-WebRequest -Uri 'http://127.0.0.1:%PORT%/health' -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop; if ($r.StatusCode -eq 200) { Write-Host ('READY in ' + [int]$sw.Elapsed.TotalSeconds + 's!') -ForegroundColor Green; exit 0 } } catch {}; Start-Sleep -Seconds 2 }; Write-Host 'Still loading in server window (check the server terminal).' -ForegroundColor Yellow; exit 0"
call :show_status
exit /b 0
