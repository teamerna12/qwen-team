param(
    [string]$BindHost = "0.0.0.0",
    [int]$Port = 8080,
    [int]$CtxSize = 262144,
    [string]$KvCacheType = "q8_0",
    [string]$ReasoningEffort = "high",
    [string]$ApiKey = "",
    [switch]$NoMtp,
    [switch]$NoVision,
    [switch]$NoMultilingualFix
)

$Root = $PSScriptRoot
$Bin = Join-Path $Root "bin\llama-server.exe"
$ModelDir = Join-Path $Root "models\Qwen4-35B-A3B-GGUF"
$Model = Join-Path $ModelDir "Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf"
$Mmproj = Join-Path $ModelDir "mmproj-Qwen4-35B-A3B-Q8_0.gguf"
$Mtp = Join-Path $ModelDir "mtp-Qwen4-35B-A3B-Q8_0.gguf"
$Lora = Join-Path $ModelDir "qwen4-35b-a3b-multilingual-fix.gguf"

# Official Qwen4 sampling recommendations (Thinking vs Non-Thinking)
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
    "--alias", "Qwen4-35B-A3B",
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

if (-not $NoMultilingualFix -and (Test-Path $Lora)) {
    $ArgsList += @("--lora", $Lora)
}

if (-not $NoVision -and (Test-Path $Mmproj)) {
    $ArgsList += @("--mmproj", $Mmproj)
}

if (-not $NoMtp -and (Test-Path $Mtp)) {
    $ArgsList += @("--spec-type", "draft-mtp", "--spec-draft-model", $Mtp)
}

if ($ApiKey -ne "") {
    $ArgsList += @("--api-key", $ApiKey)
}

if ($BindHost -eq "0.0.0.0") {
    $LanIp = (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.InterfaceAlias -notlike '*Loopback*' -and $_.IPAddress -notlike '169.254.*' -and $_.PrefixOrigin -ne 'WellKnown' } |
        Select-Object -First 1 -ExpandProperty IPAddress)
    Write-Host "Starting Qwen4-35B-A3B server on http://0.0.0.0:$Port ..." -ForegroundColor Cyan
    Write-Host "  Local : http://127.0.0.1:$Port/v1" -ForegroundColor Gray
    if ($LanIp) {
        Write-Host "  LAN   : http://${LanIp}:$Port/v1  (Model ID: Qwen4-35B-A3B)" -ForegroundColor Green
    }
} else {
    Write-Host "Starting Qwen4-35B-A3B server on http://${BindHost}:$Port ..." -ForegroundColor Cyan
}
& $Bin @ArgsList
