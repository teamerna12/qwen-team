param(
    [string]$BindHost = "127.0.0.1",
    [int]$Port = 8080,
    [int]$CtxSize = 131072,
    [string]$KvCacheType = "q8_0",
    [string]$ReasoningEffort = "high",
    [string]$ApiKey = ""
)

$Root = $PSScriptRoot
$Bin = Join-Path $Root "bin\llama-server.exe"
if (-not (Test-Path $Bin)) {
    throw "Missing llama-server binary: $Bin"
}
if ($BindHost -notin @("127.0.0.1", "localhost", "::1") -and $ApiKey -eq "") {
    throw "Non-loopback -BindHost '$BindHost' requires -ApiKey because Windows Firewall is disabled."
}
$ModelDir = Join-Path $Root "models\Qwen3.8-27B-GGUF"
$Model = Join-Path $ModelDir "Qwen3.8-27B-UD-Q4_K_M.gguf"
$ExpectedSize = 16564259744

if (-not (Test-Path $Model) -or (Test-Path "$Model.aria2") -or ((Get-Item $Model).Length -ne $ExpectedSize)) {
    throw "Model file incomplete or missing: $Model (run download-qwen38-27b.ps1 first)"
}

if ($ReasoningEffort -eq "off") {
    $Temp = "0.7"
    $TopP = "0.80"
    $PresencePenalty = "1.5"
} else {
    $Temp = "1.0"
    $TopP = "0.95"
    $PresencePenalty = "0.0"
}

$ArgsList = @(
    "-m", $Model,
    "--alias", "Qwen3.8-27B",
    "--host", $BindHost,
    "--port", "$Port",
    "-c", "$CtxSize",
    "-ngl", "999",
    "--lazy-mode", "auto",
    "--fit", "on",
    "--flash-attn", "on",
    "--jinja",
    "--reasoning-effort", $ReasoningEffort,
    "--temp", $Temp,
    "--top-p", $TopP,
    "--top-k", "20",
    "--min-p", "0.0",
    "--presence-penalty", $PresencePenalty,
    "--repeat-penalty", "1.0"
)

if ($KvCacheType -ne "") {
    $ArgsList += @("-ctk", $KvCacheType, "-ctv", $KvCacheType)
}

if ($ApiKey -ne "") {
    $ArgsList += @("--api-key", $ApiKey)
}

Write-Host "Starting Qwen3.8-27B server on http://${BindHost}:$Port ..." -ForegroundColor Cyan
& $Bin @ArgsList
exit $LASTEXITCODE
