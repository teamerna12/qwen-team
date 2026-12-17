$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
$DestDir = Join-Path $Root "models\Qwen3.8-Flash-Next-GGUF"
New-Item -ItemType Directory -Force -Path $DestDir | Out-Null

$Files = @(
    @{
        Name = "Qwen3.8-Flash-Next-UD-IQ3_XXS-00001-of-00004.gguf"
        Url  = "https://huggingface.co/unsloth/Qwen3.8-Flash-Next-GGUF/resolve/main/UD-IQ3_XXS/Qwen3.8-Flash-Next-UD-IQ3_XXS-00001-of-00004.gguf"
        Size = 10946618
    },
    @{
        Name = "Qwen3.8-Flash-Next-UD-IQ3_XXS-00003-of-00004.gguf"
        Url  = "https://huggingface.co/unsloth/Qwen3.8-Flash-Next-GGUF/resolve/main/UD-IQ3_XXS/Qwen3.8-Flash-Next-UD-IQ3_XXS-00003-of-00004.gguf"
        Size = 4869325888
    },
    @{
        Name = "mtp-Qwen3.8-Flash-Next-shared-Q8_0.gguf"
        Url  = "https://huggingface.co/unsloth/Qwen3.8-Flash-Next-GGUF/resolve/main/MTP/mtp-Qwen3.8-Flash-Next-shared-Q8_0.gguf"
        Size = 2786568256
    },
    @{
        Name = "Qwen3.8-Flash-Next-UD-IQ3_XXS-00004-of-00004.gguf"
        Url  = "https://huggingface.co/unsloth/Qwen3.8-Flash-Next-GGUF/resolve/main/UD-IQ3_XXS/Qwen3.8-Flash-Next-UD-IQ3_XXS-00004-of-00004.gguf"
        Size = 28800138432
    },
    @{
        Name = "Qwen3.8-Flash-Next-UD-IQ3_XXS-00002-of-00004.gguf"
        Url  = "https://huggingface.co/unsloth/Qwen3.8-Flash-Next-GGUF/resolve/main/UD-IQ3_XXS/Qwen3.8-Flash-Next-UD-IQ3_XXS-00002-of-00004.gguf"
        Size = 49946027488
    }
)

foreach ($f in $Files) {
    $outPath = Join-Path $DestDir $f.Name
    if ((Test-Path $outPath) -and ((Get-Item $outPath).Length -eq $f.Size) -and -not (Test-Path "$outPath.aria2")) {
        Write-Output "Already complete: $($f.Name)"
        continue
    }

    $ok = $false
    for ($attempt = 1; $attempt -le 8; $attempt++) {
        Write-Output "Downloading $($f.Name) (attempt $attempt/8)..."
        & aria2c -x 16 -s 16 -k 8M --file-allocation=none --continue=true --check-certificate=false --summary-interval=30 --console-log-level=warn -d $DestDir -o $f.Name $f.Url
        if ($LASTEXITCODE -eq 0 -and (Test-Path $outPath) -and ((Get-Item $outPath).Length -eq $f.Size)) {
            $ok = $true
            break
        }
        Write-Warning "Attempt $attempt ended with code $LASTEXITCODE; retrying resume..."
        Start-Sleep -Seconds 3
    }
    if (-not $ok) {
        throw "Failed to download $($f.Name) completely after 8 attempts."
    }
    Write-Output "Completed: $($f.Name) ($($f.Size) bytes)"
}
Write-Output "ALL_DOWNLOADS_COMPLETE"
