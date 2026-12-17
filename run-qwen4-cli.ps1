param(
    [string]$Prompt = "",
    [int]$CtxSize = 262144,
    [string]$KvCacheType = "q8_0",
    [string]$ReasoningEffort = "high",
    [switch]$NoVision,
    [switch]$NoMultilingualFix
)

$Root = $PSScriptRoot
$Bin = Join-Path $Root "bin\llama-cli.exe"
$ModelDir = Join-Path $Root "models\Qwen4-35B-A3B-GGUF"
$Model = Join-Path $ModelDir "Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf"
$Mmproj = Join-Path $ModelDir "mmproj-Qwen4-35B-A3B-Q8_0.gguf"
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

if ($Prompt -ne "") {
    $ArgsList += @("-p", $Prompt, "--single-turn")
}

& $Bin @ArgsList
