@echo off
REM Stop running Qwen llama-swap.exe and llama-server.exe and wait for GPU VRAM to be released.
REM Usage: stop-qwen.cmd [--quiet]
setlocal EnableExtensions

set "QUIET=0"
if /i "%~1"=="--quiet" set "QUIET=1"
if /i "%~1"=="-q" set "QUIET=1"

powershell -NoProfile -Command "$procs = @(Get-Process -Name 'llama-swap','llama-server' -ErrorAction SilentlyContinue); if ($procs.Count -eq 0) { if ('%QUIET%' -ne '1') { Write-Host 'Qwen llama-swap / llama-server is not running.' -ForegroundColor Yellow }; exit 0 }; Write-Host ('Stopping Qwen server processes (' + (($procs | ForEach-Object { $_.ProcessName + ':' + $_.Id }) -join ', ') + ') ...') -ForegroundColor Cyan; foreach ($p in ($procs | Where-Object { $_.ProcessName -eq 'llama-swap' })) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }; foreach ($p in ($procs | Where-Object { $_.ProcessName -eq 'llama-server' })) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }; foreach ($p in $procs) { Wait-Process -Id $p.Id -Timeout 30 -ErrorAction SilentlyContinue }; Start-Sleep -Milliseconds 2500; if ('%QUIET%' -ne '1') { Write-Host 'Stopped successfully.' -ForegroundColor Green }"

if "%QUIET%"=="0" (
    echo.
    echo GPU VRAM:
    nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader 2>nul
    echo.
    if not defined QWEN_NOPAUSE pause
)
exit /b 0
