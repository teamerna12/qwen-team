$ErrorActionPreference = 'Stop'
if (-not (Get-Command aria2c -ErrorAction SilentlyContinue)) {
    throw "aria2c not found on PATH. Install aria2c before running this script."
}
$Root = $PSScriptRoot
$DestDir = Join-Path $Root "models\Qwen3.8-27B-GGUF"
New-Item -ItemType Directory -Force -Path $DestDir | Out-Null

$Files = @(
    @{
        Name = "Qwen3.8-27B-UD-Q4_K_M.gguf"
        Url  = "https://huggingface.co/unsloth/Qwen3.8-27B-GGUF/resolve/main/Qwen3.8-27B-UD-Q4_K_M.gguf"
        Size = 16564259744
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
        if ($LASTEXITCODE -eq 0 -and (Test-Path $outPath) -and -not (Test-Path "$outPath.aria2") -and ((Get-Item $outPath).Length -eq $f.Size)) {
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
