# Start the local recovery stack without stopping or replacing existing processes.
param([string]$PythonExe = $env:QWEN_PYTHON)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
if (-not $PythonExe) {
    $candidates = @('C:\actions-runner\python\python.exe')
    $candidates += @(Get-Command python.exe -All -ErrorAction SilentlyContinue | ForEach-Object Source)
    $PythonExe = $candidates | Where-Object { $_ -notmatch '\\WindowsApps\\' -and (Test-Path -LiteralPath $_ -PathType Leaf) } | Select-Object -First 1
}
if (-not $PythonExe -or -not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) {
    throw 'Set QWEN_PYTHON to an installed Python executable.'
}
function Test-LoopbackPort([int]$Port) {
    $client = [System.Net.Sockets.TcpClient]::new()
    try { $client.Connect('127.0.0.1', $Port); return $true }
    catch [System.Net.Sockets.SocketException] { return $false }
    finally { $client.Dispose() }
}
function Quote-Arg([string]$Value) { return '"' + $Value + '"' }
if (-not (Test-LoopbackPort 8080)) {
    $bin = Join-Path $root 'bin\llama-swap.exe'
    $cfg = Join-Path $root 'llama-swap.yaml'
    if ((Test-Path -LiteralPath $bin -PathType Leaf) -and (Test-Path -LiteralPath $cfg -PathType Leaf)) {
        Start-Process -FilePath $bin -ArgumentList @('-config', (Quote-Arg $cfg), '-listen', '127.0.0.1:8080') -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput (Join-Path $root 'recovery-llama-swap.log') -RedirectStandardError (Join-Path $root 'recovery-llama-swap.err.log')
    } else { Write-Warning 'llama-swap is missing; project recovery will wait.' }
}
if (-not (Test-LoopbackPort 8088)) {
    $script = Join-Path $root 'agents\qwen_team_ui.py'
    Start-Process -FilePath $PythonExe -ArgumentList @('-B', (Quote-Arg $script), '--host', '127.0.0.1', '--port', '8088') -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput (Join-Path $root 'recovery-dashboard.log') -RedirectStandardError (Join-Path $root 'recovery-dashboard.err.log')
}
