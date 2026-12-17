param(
    [string]$Prompt = "",
    [int]$CtxSize = 65536,
    [string]$KvCacheType = "q8_0",
    [string]$ReasoningEffort = "high"
)

$Root = $PSScriptRoot
$Bin = Join-Path $Root "bin\llama-cli.exe"
$ModelDir = Join-Path $Root "models\Qwen3.8-Flash-Next-GGUF"
$Model = Join-Path $ModelDir "Qwen3.8-Flash-Next-UD-IQ3_XXS-00001-of-00004.gguf"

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

if ($Prompt -ne "") {
    $ArgsList += @("-p", $Prompt, "--single-turn")
}

& $Bin @ArgsList
