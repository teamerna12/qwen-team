param(
    [string]$BindHost = "0.0.0.0",
    [int]$Port = 8080,
    [int]$CtxSize = 65536,
    [string]$KvCacheType = "q8_0",
    [string]$ReasoningEffort = "high",
    [string]$ApiKey = "",
    [switch]$EnableMtp,
    [switch]$NoMtp
)

$Root = $PSScriptRoot
$Bin = Join-Path $Root "bin\llama-server.exe"
$ModelDir = Join-Path $Root "models\Qwen3.8-Flash-Next-GGUF"
$Model = Join-Path $ModelDir "Qwen3.8-Flash-Next-UD-IQ3_XXS-00001-of-00004.gguf"
$Mtp = Join-Path $ModelDir "mtp-Qwen3.8-Flash-Next-shared-Q8_0.gguf"

$RequiredShards = @(
    @{ Name = "Qwen3.8-Flash-Next-UD-IQ3_XXS-00001-of-00004.gguf"; Size = 10946618 },
    @{ Name = "Qwen3.8-Flash-Next-UD-IQ3_XXS-00002-of-00004.gguf"; Size = 49946027488 },
    @{ Name = "Qwen3.8-Flash-Next-UD-IQ3_XXS-00003-of-00004.gguf"; Size = 4869325888 },
    @{ Name = "Qwen3.8-Flash-Next-UD-IQ3_XXS-00004-of-00004.gguf"; Size = 28800138432 }
)
foreach ($s in $RequiredShards) {
    $sp = Join-Path $ModelDir $s.Name
    if (-not (Test-Path $sp) -or (Test-Path "$sp.aria2") -or ((Get-Item $sp).Length -ne $s.Size)) {
        throw "Model shard incomplete or missing: $sp (run download-qwen38-flash-next.ps1 first)"
    }
}

# Official Qwen3.8-Flash-Next sampling recommendations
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
    "--alias", "Qwen3.8-Flash-Next",
    "--host", $BindHost,
    "--port", "$Port",
    "-c", "$CtxSize",
    "-ngl", "auto",
    "--lazy-mode", "auto",
    "--fit", "on",
    "--fit-target", "3072",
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

# Note: mtp-Qwen3.8-Flash-Next-shared-Q8_0.gguf requires unslothai/llama.cpp (borrow_shared_tensor).
# Upstream llama.cpp b13002 fails loading shared-* drafts ("tensor 'token_embd.weight' not found"),
# so MTP is disabled by default unless -EnableMtp is explicitly passed (or a non-shared MTP head is used).
$NonSharedMtp = Join-Path $ModelDir "mtp-Qwen3.8-Flash-Next-Q4_K_M.gguf"
if (-not $NoMtp -and $EnableMtp) {
    if (Test-Path $NonSharedMtp) {
        $ArgsList += @("-md", $NonSharedMtp, "--spec-type", "draft-mtp", "--spec-draft-n-max", "2")
    } elseif ((Test-Path $Mtp) -and -not (Test-Path "$Mtp.aria2") -and ((Get-Item $Mtp).Length -eq 2786568256)) {
        $ArgsList += @("-md", $Mtp, "--spec-type", "draft-mtp", "--spec-draft-n-max", "2")
    }
}

if ($ApiKey -ne "") {
    $ArgsList += @("--api-key", $ApiKey)
}

if ($BindHost -eq "0.0.0.0") {
    $LanIp = (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.InterfaceAlias -notlike '*Loopback*' -and $_.IPAddress -notlike '169.254.*' -and $_.PrefixOrigin -ne 'WellKnown' } |
        Select-Object -First 1 -ExpandProperty IPAddress)
    Write-Host "Starting Qwen3.8-Flash-Next (UD-IQ3_XXS) server on http://0.0.0.0:$Port ..." -ForegroundColor Cyan
    Write-Host "  Local : http://127.0.0.1:$Port/v1" -ForegroundColor Gray
    if ($LanIp) {
        Write-Host "  LAN   : http://${LanIp}:$Port/v1  (Model ID: Qwen3.8-Flash-Next)" -ForegroundColor Green
    }
} else {
    Write-Host "Starting Qwen3.8-Flash-Next (UD-IQ3_XXS) server on http://${BindHost}:$Port ..." -ForegroundColor Cyan
}
& $Bin @ArgsList
