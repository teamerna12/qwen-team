@echo off
REM Stop running Qwen llama-swap.exe and llama-server.exe and wait for GPU VRAM to be released.
REM Usage: stop-qwen.cmd [--quiet]
setlocal EnableExtensions

set "QUIET=0"
if /i "%~1"=="--quiet" set "QUIET=1"
if /i "%~1"=="-q" set "QUIET=1"

powershell -NoProfile -Command "$swaps = @(Get-Process -Name 'llama-swap' -ErrorAction SilentlyContinue); $stopped = $false; if ($swaps.Count -gt 0) { $stopped = $true; if ($env:QUIET -ne '1') { Write-Host ('Stopping llama-swap (PID: ' + (($swaps.Id) -join ', ') + ') ...') -ForegroundColor Cyan }; foreach ($p in $swaps) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }; foreach ($p in $swaps) { Wait-Process -Id $p.Id -Timeout 15 -ErrorAction SilentlyContinue } }; $srvs = @(Get-Process -Name 'llama-server' -ErrorAction SilentlyContinue); if ($srvs.Count -gt 0) { $stopped = $true; if ($env:QUIET -ne '1') { Write-Host ('Stopping llama-server (PID: ' + (($srvs.Id) -join ', ') + ') ...') -ForegroundColor Cyan }; foreach ($p in $srvs) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }; foreach ($p in $srvs) { Wait-Process -Id $p.Id -Timeout 30 -ErrorAction SilentlyContinue } }; if (-not $stopped) { if ($env:QUIET -ne '1') { Write-Host 'Qwen llama-swap / llama-server is not running.' -ForegroundColor Yellow }; exit 0 }; Start-Sleep -Milliseconds 2500; if ($env:QUIET -ne '1') { Write-Host 'Stopped successfully.' -ForegroundColor Green }"

if "%QUIET%"=="0" (
    echo.
    echo GPU VRAM:
    nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader 2>nul
    echo.
    if not defined QWEN_NOPAUSE pause
)
exit /b 0
