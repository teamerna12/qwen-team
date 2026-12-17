$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
$Bin = Join-Path $Root "bin\llama-server.exe"
$ModelDir = Join-Path $Root "models\Qwen4-35B-A3B-GGUF"
$Model = Join-Path $ModelDir "Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf"
$Mmproj = Join-Path $ModelDir "mmproj-Qwen4-35B-A3B-Q8_0.gguf"
$Mtp = Join-Path $ModelDir "mtp-Qwen4-35B-A3B-Q8_0.gguf"
$Lora = Join-Path $ModelDir "qwen4-35b-a3b-multilingual-fix.gguf"
$Port = 18080
$LogOut = Join-Path $Root "test-server.out.log"
$LogErr = Join-Path $Root "test-server.err.log"

# Create a simple test image for Vision test
Add-Type -AssemblyName System.Drawing
$ImgPath = Join-Path $Root "test-vision.png"
$bmp = New-Object System.Drawing.Bitmap(400, 140)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.Clear([System.Drawing.Color]::White)
$brushBg = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::RoyalBlue)
$g.FillRectangle($brushBg, 20, 20, 360, 100)
$font = New-Object System.Drawing.Font("Arial", 28, [System.Drawing.FontStyle]::Bold)
$brushTxt = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::Yellow)
$g.DrawString("QWEN4 OK 2026", $font, $brushTxt, 45, 48)
$bmp.Save($ImgPath, [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose(); $bmp.Dispose()
$ImgB64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($ImgPath))

$ArgsList = @(
    "-m", $Model,
    "--mmproj", $Mmproj,
    "--spec-type", "draft-mtp",
    "--spec-draft-model", $Mtp,
    "--alias", "Qwen4-35B-A3B",
    "--host", "127.0.0.1",
    "--port", "$Port",
    "-c", "16384",
    "-ngl", "999",
    "--lazy-mode", "auto",
    "--fit", "on",
    "--flash-attn", "on",
    "--jinja",
    "--reasoning-effort", "low",
    "--temp", "1.0",
    "--top-p", "0.95",
    "--top-k", "20",
    "--min-p", "0.0",
    "--presence-penalty", "0.0",
    "--repeat-penalty", "1.0"
)
if (Test-Path $Lora) {
    $ArgsList += @("--lora", $Lora)
}

$proc = Start-Process -FilePath $Bin -ArgumentList $ArgsList -RedirectStandardOutput $LogOut -RedirectStandardError $LogErr -PassThru -NoNewWindow
try {
    # Wait for /health == ok
    $ready = $false
    for ($i = 0; $i -lt 90; $i++) {
        if ($proc.HasExited) { throw "llama-server exited early with code $($proc.ExitCode)" }
        try {
            $h = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2
            if ($h.status -eq "ok") { $ready = $true; break }
        } catch {}
        Start-Sleep -Seconds 1
    }
    if (-not $ready) { throw "Timed out waiting for llama-server /health" }

    Write-Output "=== VRAM Usage (Model + mmproj + MTP + 16K ctx loaded) ==="
    nvidia-smi --query-gpu=name,memory.used,memory.total,utilization.gpu --format=csv,noheader

    function Invoke-Chat($Name, $Messages, $MaxTokens = 512) {
        $payload = @{
            model = "Qwen4-35B-A3B"
            messages = $Messages
            max_tokens = $MaxTokens
            temperature = 1.0
            top_p = 0.95
            top_k = 20
            min_p = 0.0
            presence_penalty = 0.0
            repeat_penalty = 1.0
        } | ConvertTo-Json -Depth 10 -Compress
        $bytes = [Text.Encoding]::UTF8.GetBytes($payload)
        $res = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/v1/chat/completions" -Method Post -ContentType "application/json; charset=utf-8" -Body $bytes -TimeoutSec 120
        $msg = $res.choices[0].message
        $t = $res.timings
        Write-Output "`n=== $Name ==="
        if ($t) {
            $pp = [math]::Round($t.prompt_per_second, 1)
            $tg = [math]::Round($t.predicted_per_second, 1)
            Write-Output "Timings: prompt=$($t.prompt_n) tok ($pp t/s) | gen=$($t.predicted_n) tok ($tg t/s)"
            if ($null -ne $t.draft_n) {
                $acc = if ($t.draft_n -gt 0) { [math]::Round(100.0 * $t.draft_n_accepted / $t.draft_n, 1) } else { 0 }
                Write-Output "MTP Speculative: drafted=$($t.draft_n), accepted=$($t.draft_n_accepted) ($acc%)"
            }
        }
        if ($msg.reasoning_content) {
            $rc = $msg.reasoning_content.Trim()
            if ($rc.Length -gt 240) { $rc = $rc.Substring(0, 240) + "..." }
            Write-Output "[Thinking]: $rc"
        }
        Write-Output "[Answer]: $($msg.content.Trim())"
    }

    # Test 1: Coding + Thai
    Invoke-Chat "Test 1: Thai + Python Sieve" @(
        @{ role = "user"; content = "เขียนฟังก์ชัน Python ชื่อ sieve(n) หาจำนวนเฉพาะไม่เกิน n พร้อมอธิบายความซับซ้อนเชิงเวลา (Time Complexity) เป็นภาษาไทยสั้นๆ 2 บรรทัด" }
    ) 512

    # Test 2: Math / Reasoning
    Invoke-Chat "Test 2: Logic & Math Reasoning" @(
        @{ role = "user"; content = "ร้านค้าขายปากกา 3 ด้ามกับสมุด 2 เล่ม ราคารวม 145 บาท ถ้าปากกา 1 ด้ามกับสมุด 1 เล่ม ราคารวม 60 บาท อยากทราบว่าราคาปากกา 1 ด้ามและสมุด 1 เล่มเท่ากับกี่บาท? ตอบสั้นๆ พร้อมวิธีคิด" }
    ) 512

    # Test 3: Vision (Multimodal)
    Invoke-Chat "Test 3: Multimodal Vision (mmproj)" @(
        @{
            role = "user"
            content = @(
                @{ type = "text"; text = "ในภาพนี้มีข้อความอะไร สีตัวอักษรอะไร และสีพื้นหลังของกรอบสี่เหลี่ยมคือสีอะไร? ตอบเป็นภาษาไทยสั้นๆ" },
                @{ type = "image_url"; image_url = @{ url = "data:image/png;base64,$ImgB64" } }
            )
        }
    ) 384

    # Test 4: Thai Anti-Hanzi Leak Check
    Invoke-Chat "Test 4: Thai Chat (Anti-Hanzi Leak)" @(
        @{ role = "user"; content = "เขียน code ได้ไหม ช่วยยกตัวอย่างสิ่งที่ทำได้เป็นข้อๆ ภาษาไทย" }
    ) 512

} finally {
    if ($proc -and -not $proc.HasExited) {
        Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
    }
}
