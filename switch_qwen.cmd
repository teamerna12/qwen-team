@echo off
REM Switches the single GPU's Qwen3.8 27B between its two users. Only one runs
REM at a time (each holds 20+ GB of VRAM), so the other side is stopped first.
REM   plim   = PLIM GPU stack: Ollama + gateway + no-think proxy, started by
REM            dev_scripts\run_plim_gpu.ps1 (what PLIM and LAN clients use).
REM   vscode = llama.cpp llama-server on 127.0.0.1:8080, started by
REM            C:\llamacpp\start-qwen.ps1 (VS Code "Local llama.cpp" endpoint).
REM
REM Usage: switch_qwen.cmd [plim, vscode or status]   (no argument = toggle)
REM Neither side running + no argument starts PLIM.
REM Switching away from PLIM ends its Ollama: a running machine-photo job stops.
REM Lives outside the repo (C:\Qwen); PLIM's .venv and tools\ollama come from
REM C:\Users\Public\PLIM unless PLIM_ROOT names another checkout.
REM Optional: PLIM_ROOT, QWEN_VSCODE_SCRIPT (llama.cpp launcher path),
REM PLIM_NOPAUSE=1 skips the "Press any key" prompt.
REM Keep this file pure ASCII.

setlocal EnableExtensions

if not defined PLIM_ROOT set "PLIM_ROOT=C:\Users\Public\PLIM"
set "PLIM_SUPERVISOR=%PLIM_ROOT%\dev_scripts\run_plim_gpu.ps1"
set "PLIM_GPU_RUNTIME=%LOCALAPPDATA%\PLIM-GPU"
if not defined QWEN_VSCODE_SCRIPT set "QWEN_VSCODE_SCRIPT=C:\llamacpp\start-qwen.ps1"
set "LLAMA_PORT=8080"
set "OLLAMA_API_PORT=11434"
set "EXIT_CODE=0"

set "ACTION=%~1"
if /i "%ACTION%"=="status" goto status
if /i "%ACTION%"=="plim" goto to_plim
if /i "%ACTION%"=="vscode" goto to_vscode
if not "%ACTION%"=="" goto usage

call :llama_running
if not errorlevel 1 goto to_plim
call :plim_running
if not errorlevel 1 goto to_vscode
goto to_plim

:usage
echo Usage: %~nx0 [plim, vscode or status]
set "EXIT_CODE=2"
goto done

:to_plim
echo === Switching Qwen to PLIM ===
call :stop_vscode
call :start_plim
goto status

:to_vscode
echo === Switching Qwen to VS Code ===
call :stop_plim
call :start_vscode
goto status

:status
echo.
call :llama_running
if errorlevel 1 (
  echo   VS Code  llama.cpp  port %LLAMA_PORT%  : stopped
) else (
  curl.exe -sf --noproxy "*" -m 3 "http://127.0.0.1:%LLAMA_PORT%/health" >nul 2>&1
  if errorlevel 1 (
    echo   VS Code  llama.cpp  port %LLAMA_PORT%  : starting, model still loading
  ) else (
    echo   VS Code  llama.cpp  port %LLAMA_PORT%  : READY
  )
)
call :plim_running
if errorlevel 1 (
  echo   PLIM     Ollama     port %OLLAMA_API_PORT% : stopped
) else (
  curl.exe -sf --noproxy "*" -m 3 "http://127.0.0.1:%OLLAMA_API_PORT%/api/version" >nul 2>&1
  if errorlevel 1 (
    echo   PLIM     Ollama     port %OLLAMA_API_PORT% : starting
  ) else (
    echo   PLIM     Ollama     port %OLLAMA_API_PORT% : READY
  )
)
nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader 2>nul
goto done

:done
if not defined PLIM_NOPAUSE pause
exit /b %EXIT_CODE%

REM ---------------------------------------------------------------- helpers

:llama_running
powershell -NoProfile -Command "if (Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'llama-server.exe' -and $_.CommandLine -match '--port %LLAMA_PORT%\b' }) { exit 0 } else { exit 1 }"
exit /b %errorlevel%

:plim_running
powershell -NoProfile -Command "$r=$env:PLIM_ROOT; if (Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and ( $_.CommandLine -match '-File\s+\S*run_plim_gpu\.ps1' -or ($_.ExecutablePath -like '*\python.exe' -and $_.CommandLine -match 'ollama_(gateway|nothink_proxy)\.py') -or $_.ExecutablePath -like ($r + '\tools\ollama\*') ) }) { exit 0 } else { exit 1 }"
exit /b %errorlevel%

:stop_vscode
call :llama_running
if errorlevel 1 (
  echo llama-server is not running.
  exit /b 0
)
echo Stopping llama-server ...
powershell -NoProfile -Command "$x=@(Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'llama-server.exe' -and $_.CommandLine -match '--port %LLAMA_PORT%\b' }); foreach ($p in $x) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }; foreach ($p in $x) { Wait-Process -Id $p.ProcessId -Timeout 30 -ErrorAction SilentlyContinue }"
ping -n 4 127.0.0.1 >nul
exit /b 0

REM The supervisor goes first, otherwise it restarts what is stopped.
:stop_plim
call :plim_running
if errorlevel 1 (
  echo PLIM GPU stack is not running.
  exit /b 0
)
echo Stopping PLIM GPU stack: supervisor, Ollama, gateway, proxy ...
powershell -NoProfile -Command "$r=$env:PLIM_ROOT; $all=@(Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID }); $sup=@($all | Where-Object { $_.CommandLine -match '-File\s+\S*run_plim_gpu\.ps1' }); $kids=@($all | Where-Object { ($_.ExecutablePath -like '*\python.exe' -and $_.CommandLine -match 'ollama_(gateway|nothink_proxy)\.py') -or $_.ExecutablePath -like ($r + '\tools\ollama\*') }); foreach ($x in $sup) { Stop-Process -Id $x.ProcessId -Force -ErrorAction SilentlyContinue }; foreach ($x in $kids) { Stop-Process -Id $x.ProcessId -Force -ErrorAction SilentlyContinue }; foreach ($x in ($sup + $kids)) { Wait-Process -Id $x.ProcessId -Timeout 30 -ErrorAction SilentlyContinue }"
ping -n 4 127.0.0.1 >nul
exit /b 0

:start_vscode
if not exist "%QWEN_VSCODE_SCRIPT%" (
  echo ERROR: missing %QWEN_VSCODE_SCRIPT%
  set "EXIT_CODE=1"
  exit /b 1
)
call :llama_running
if not errorlevel 1 (
  echo llama-server is already running.
  exit /b 0
)
if not exist "%PLIM_GPU_RUNTIME%" mkdir "%PLIM_GPU_RUNTIME%"
echo Starting llama-server, the model takes a minute to load ...
powershell -NoProfile -Command "$q=[char]34; Start-Process powershell.exe -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-File',($q+$env:QWEN_VSCODE_SCRIPT+$q) -WindowStyle Hidden -RedirectStandardOutput ($env:PLIM_GPU_RUNTIME+'\llama-server.out.log') -RedirectStandardError ($env:PLIM_GPU_RUNTIME+'\llama-server.err.log')"
set /a TRIES=0
:wait_llama
call :llama_running
if errorlevel 1 (
  echo ERROR: llama-server exited. See %PLIM_GPU_RUNTIME%\llama-server.err.log
  set "EXIT_CODE=1"
  exit /b 1
)
curl.exe -sf --noproxy "*" -m 3 "http://127.0.0.1:%LLAMA_PORT%/health" >nul 2>&1
if not errorlevel 1 exit /b 0
set /a TRIES+=1
if %TRIES% GEQ 90 (
  echo ERROR: llama-server not ready after 3 minutes. See %PLIM_GPU_RUNTIME%\llama-server.err.log
  set "EXIT_CODE=1"
  exit /b 1
)
ping -n 3 127.0.0.1 >nul
goto wait_llama

:start_plim
set "MISSING="
if not exist "%PLIM_ROOT%\.venv\Scripts\python.exe" set "MISSING=%PLIM_ROOT%\.venv\Scripts\python.exe"
if not exist "%PLIM_ROOT%\tools\ollama\ollama.exe" set "MISSING=%PLIM_ROOT%\tools\ollama\ollama.exe"
if not exist "%PLIM_SUPERVISOR%" set "MISSING=%PLIM_SUPERVISOR%"
if not exist "%PLIM_GPU_RUNTIME%\gateway.key" set "MISSING=%PLIM_GPU_RUNTIME%\gateway.key, run dev_scripts\setup_plim_gpu.ps1"
if defined MISSING (
  echo ERROR: missing %MISSING%
  set "EXIT_CODE=1"
  exit /b 1
)
call :plim_running
if not errorlevel 1 (
  echo PLIM GPU stack is already running.
  exit /b 0
)
echo Starting PLIM GPU stack ...
powershell -NoProfile -Command "$q=[char]34; Start-Process powershell.exe -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-WindowStyle','Hidden','-File',($q+$env:PLIM_SUPERVISOR+$q) -WorkingDirectory $env:PLIM_ROOT -WindowStyle Hidden"
set /a TRIES=0
:wait_ollama
curl.exe -sf --noproxy "*" -m 3 "http://127.0.0.1:%OLLAMA_API_PORT%/api/version" >nul 2>&1
if not errorlevel 1 exit /b 0
set /a TRIES+=1
if %TRIES% GEQ 30 (
  echo ERROR: Ollama did not answer on port %OLLAMA_API_PORT%. See %PLIM_GPU_RUNTIME%\supervisor.log and ollama.err.log
  set "EXIT_CODE=1"
  exit /b 1
)
ping -n 3 127.0.0.1 >nul
goto wait_ollama
