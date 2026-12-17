# 🚀 คู่มือการใช้งาน Local Qwen (`C:\Qwen`)

> [!NOTE]
> **ข้อมูลเครื่องโฮสต์ (Server Info)**
> - **Hostname:** `ATA-MA-WD2633` &nbsp;|&nbsp; **LAN IP:** `10.83.16.47` &nbsp;|&nbsp; **Port:** `8080`
> - **LAN API Base URL:** `http://10.83.16.47:8080/v1` &nbsp;|&nbsp; **Local URL:** `http://127.0.0.1:8080/v1`
> - **Hardware:** `NVIDIA RTX 5000 Ada (32 GB VRAM)` + `64 GB RAM` &nbsp;|&nbsp; **Runtime:** `llama.cpp` CUDA 12.4 (`b13002`)

---

## 📊 1. โมเดลที่ติดตั้งพร้อมใช้งาน

| รายการ | ⚡ `Qwen4-35B-A3B` *(แนะนำสำหรับงานทั่วไป)* | 🧠 `Qwen3.8-Flash-Next` *(เน้นเขียนโค้ดหนัก)* |
|---|---|---|
| **Model ID (สำหรับ Cline/API)** | `Qwen4-35B-A3B` | `Qwen3.8-Flash-Next` |
| **จุดเด่น** | เร็วมาก, ภาษาไทยลื่น (มี LoRA แก้จีนหลุด), **อ่านภาพได้ (Vision)** | เขียนโค้ด/แก้บั๊กซับซ้อนข้ามหลายไฟล์ระดับโปร (125B MoE) |
| **Context Window** | `262144` (`256K`) | `65536` (`64K`) |
| **ความเร็ว Gen จริง** | **83 – 125 tok/s** | **22 – 34 tok/s** |
| **VRAM / RAM ที่ใช้** | GPU **~28.4 GB** (100% GPU) | GPU **~28.4 GB** + RAM **~17 GB** |
| **รองรับรูปภาพ (Vision)** | ✅ รองรับ (`mmproj`) | ❌ Text / Code เท่านั้น |

> [!WARNING]
> **เปิดได้ทีละ 1 โมเดลเท่านั้น** (GPU 32 GB ไม่พอรัน 2 โมเดลพร้อมกัน) — สคริปต์ `.cmd` ด้านล่างจะปิดตัวเก่าให้อัตโนมัติก่อนเปิดตัวใหม่

---

## ⚡ 2. ใช้งานด่วนด้วยไฟล์ `.cmd` (ดับเบิลคลิก หรือ Copy รันได้เลย)

| ไฟล์ใน `C:\Qwen` | หน้าที่ |
|---|---|
| [start-qwen4.cmd](file:///C:/Qwen/start-qwen4.cmd) | เปิด **`Qwen4-35B-A3B`** (256K ctx + Vision + MTP + LAN) |
| [start-qwen38-flash-next.cmd](file:///C:/Qwen/start-qwen38-flash-next.cmd) | เปิด **`Qwen3.8-Flash-Next`** (64K ctx + Heavy Coding + LAN) |
| [switch-model.cmd](file:///C:/Qwen/switch-model.cmd) | **ตัวสลับโมเดล** (`Qwen4` ↔ `Qwen3.8-Flash-Next`) + เช็กสถานะ / LAN URL / VRAM |
| [stop-qwen.cmd](file:///C:/Qwen/stop-qwen.cmd) | **ตัวปิด Qwen** หยุด `llama-server.exe` และคืน GPU VRAM |

### 🟢 เปิด `Qwen4-35B-A3B`

เปิดแบบปกติ (รับทั้ง Local + LAN, ไม่บังคับ API Key):
```cmd
C:\Qwen\start-qwen4.cmd
```

เปิดรับ LAN พร้อมตั้ง API Key *(แนะนำเวลาแชร์ให้ทีม)*:
```cmd
C:\Qwen\start-qwen4.cmd -ApiKey "my-lan-key"
```

เปิดโหมดตอบเร็ว (`low` — แนะนำสำหรับ Cline ที่เน้นแก้โค้ดไวๆ):
```cmd
C:\Qwen\start-qwen4.cmd -ReasoningEffort low
```

ปิด Thinking ไปเลย (`off` — ตอบทันที เร็วที่สุด):
```cmd
C:\Qwen\start-qwen4.cmd -ReasoningEffort off
```

ลด Context เหลือ 64K (ประหยัด VRAM ไว้ทำงานอื่นควบคู่):
```cmd
C:\Qwen\start-qwen4.cmd -CtxSize 65536
```

จำกัดเฉพาะเครื่องนี้เท่านั้น (ปิดไม่ให้วง LAN เชื่อมต่อ):
```cmd
C:\Qwen\start-qwen4.cmd -BindHost 127.0.0.1
```

---

### 🟣 เปิด `Qwen3.8-Flash-Next`

เปิดแบบปกติ (64K ctx, Heavy Coding):
```cmd
C:\Qwen\start-qwen38-flash-next.cmd
```

เปิดรับ LAN พร้อมตั้ง API Key:
```cmd
C:\Qwen\start-qwen38-flash-next.cmd -ApiKey "my-lan-key"
```

---

### 🔄 สลับโมเดล & เช็กสถานะ (`switch-model.cmd`)

เปิดเมนูโต้ตอบ (หรือดับเบิลคลิก `C:\Qwen\switch-model.cmd`):
```cmd
C:\Qwen\switch-model.cmd
```

สลับไป **`Qwen4-35B-A3B`** ทันที:
```cmd
C:\Qwen\switch-model.cmd qwen4
```

สลับไป **`Qwen3.8-Flash-Next`** ทันที:
```cmd
C:\Qwen\switch-model.cmd qwen38
```

เช็กสถานะโมเดลที่รันอยู่, LAN URL และ VRAM:
```cmd
C:\Qwen\switch-model.cmd status
```

> [!TIP]
> หากต้องการให้ `switch-model.cmd` ส่ง API Key ด้วย ให้ตั้งตัวแปรก่อนรัน:
> ```cmd
> set QWEN_API_KEY=my-lan-key
> C:\Qwen\switch-model.cmd qwen4
> ```

---

### 🔴 ปิด Qwen และคืน GPU VRAM

```cmd
C:\Qwen\stop-qwen.cmd
```

ปิดแบบเงียบไม่ต้องกดปุ่ม pause (สำหรับเรียกในสคริปต์อื่น):
```cmd
C:\Qwen\stop-qwen.cmd --quiet
```

---

## 🌐 3. ตั้งค่า Cline ใน VS Code (สำหรับเครื่องอื่นในวง LAN)

เปิด VS Code → คลิกไอคอน **Cline** → กด **Settings (ฟันเฟือง)** แล้วกรอกตามตาราง:

| ช่องตั้งค่าใน Cline | สำหรับ `Qwen4-35B-A3B` | สำหรับ `Qwen3.8-Flash-Next` |
|---|---|---|
| **API Provider** | `OpenAI Compatible` | `OpenAI Compatible` |
| **Base URL** | `http://10.83.16.47:8080/v1` | `http://10.83.16.47:8080/v1` |
| **API Key** | `local` *(หรือใส่ค่าเดียวกับ `-ApiKey`)* | `local` *(หรือใส่ค่าเดียวกับ `-ApiKey`)* |
| **Model ID** | `Qwen4-35B-A3B` | `Qwen3.8-Flash-Next` |
| **Context Window** | `262144` *(หรือ `131072`)* | `65536` |
| **Max Output Tokens** | `8192` หรือ `16384` | `8192` หรือ `16384` |
| **Supports Images** | ✅ ติ๊กเปิด | ❌ ไม่ต้องติ๊ก |

> [!TIP]
> - แนะนำให้สร้างเก็บไว้ **2 Profile** ใน Cline (ชื่อ `Qwen4 LAN` และ `Qwen3.8 LAN`) จะได้กดสลับตรงกับฝั่งโฮสต์ได้ทันที
> - ใช้บนเครื่องโฮสต์เอง (`ATA-MA-WD2633`) เปลี่ยน Base URL เป็น `http://127.0.0.1:8080/v1` ได้
> - สามารถใช้ชื่อเครื่องแทน IP ได้: `http://ATA-MA-WD2633:8080/v1`

### 🔍 ทดสอบการเชื่อมต่อจากเครื่องลูกในวง LAN

1) เช็กว่าพอร์ต `8080` เปิดรับอยู่ (`TcpTestSucceeded` ต้องเป็น `True`):
```powershell
Test-NetConnection -ComputerName 10.83.16.47 -Port 8080
```

2) เช็กสถานะเซิร์ฟเวอร์ (ต้องได้ `{"status":"ok"}`):
```cmd
curl.exe --noproxy "*" http://10.83.16.47:8080/health
```

3) ดู Model ID ที่กำลังเปิดอยู่ (แบบไม่มี API Key):
```cmd
curl.exe --noproxy "*" http://10.83.16.47:8080/v1/models
```

4) ดู Model ID ที่กำลังเปิดอยู่ (กรณีตั้ง `-ApiKey "my-lan-key"`):
```cmd
curl.exe --noproxy "*" -H "Authorization: Bearer my-lan-key" http://10.83.16.47:8080/v1/models
```

### 🛡️ กรณีเครื่องลูกติด Corporate Proxy (เชื่อมต่อใน Cline ไม่ได้)

เพิ่ม `10.83.16.47` ใน `settings.json` ของ VS Code เพื่อไม่ให้ทราฟฟิก LAN วิ่งออก Proxy:
```json
{
  "http.noProxy": ["10.83.16.47", "ATA-MA-WD2633", "127.0.0.1", "localhost"]
}
```

> [!IMPORTANT]
> - เครื่องโฮสต์ `ATA-MA-WD2633` ปิด Windows Firewall ทุก profile ไว้แล้ว จึงเชื่อมต่อได้ทันที
> - หากเปิด Windows Firewall ภายหลัง ให้รัน PowerShell (Admin) คำสั่งนี้ 1 ครั้ง:
>   ```powershell
>   New-NetFirewallRule -DisplayName "Qwen llama-server 8080" -Direction Inbound -Protocol TCP -LocalPort 8080 -Action Allow
>   ```

### 🧩 Client อื่นๆ ที่ใช้ได้ทันที

- **Roo Code (VS Code):** ตั้งค่าเหมือน Cline ทุกช่อง (`OpenAI Compatible`, `http://10.83.16.47:8080/v1`)
- **Open WebUI:** ไปที่ **Admin Panel → Settings → Connections → OpenAI API** เพิ่ม `http://10.83.16.47:8080/v1`
- **Continue (`~/.continue/config.yaml`):**
```yaml
models:
  - name: Qwen4-35B-A3B (LAN)
    provider: openai
    model: Qwen4-35B-A3B
    apiBase: http://10.83.16.47:8080/v1
    apiKey: my-lan-key
    contextLength: 262144
```

---

## 💻 4. ตัวอย่างการเรียกใช้ API (`curl` / PowerShell / Python)

### 4.1 ทดสอบยิงผ่าน `curl.exe` จากเครื่องในวง LAN

```cmd
curl.exe --noproxy "*" http://10.83.16.47:8080/v1/chat/completions -H "Content-Type: application/json" -H "Authorization: Bearer my-lan-key" -d "{\"model\":\"Qwen4-35B-A3B\",\"messages\":[{\"role\":\"user\",\"content\":\"Hello! Reply in 1 short sentence.\"}],\"max_tokens\":128}"
```

### 4.2 PowerShell 5.1 (รองรับภาษาไทย UTF-8 ไม่เพี้ยน)

```powershell
$body = @{
    model       = "Qwen4-35B-A3B"
    messages    = @(
        @{ role = "system"; content = "ตอบเป็นภาษาไทย กระชับ ชัดเจน" }
        @{ role = "user";   content = "อธิบาย REST API กับ GraphQL ต่างกันอย่างไรใน 3 บรรทัด" }
    )
    temperature = 1.0
    top_p       = 0.95
    max_tokens  = 512
} | ConvertTo-Json -Depth 10 -Compress

$bytes = [Text.Encoding]::UTF8.GetBytes($body)
$res = Invoke-RestMethod -Uri "http://10.83.16.47:8080/v1/chat/completions" `
    -Method Post -ContentType "application/json; charset=utf-8" -Body $bytes

Write-Host $res.choices[0].message.content
```

### 4.3 Python (`openai` SDK) — Streaming + Vision

```python
import base64
from openai import OpenAI

client = OpenAI(
    base_url="http://10.83.16.47:8080/v1",
    api_key="my-lan-key",  # ถ้าไม่ได้ตั้ง -ApiKey ใส่ "local" ได้
)

# 1) Chat แบบ Streaming
stream = client.chat.completions.create(
    model="Qwen4-35B-A3B",
    messages=[{"role": "user", "content": "เขียนฟังก์ชัน Python อ่านไฟล์ CSV แล้วสรุปยอดขายรายเดือน"}],
    temperature=1.0,
    top_p=0.95,
    stream=True,
)
for chunk in stream:
    if chunk.choices[0].delta.content:
        print(chunk.choices[0].delta.content, end="", flush=True)
print()

# 2) Vision อ่านรูปภาพ (ใช้ได้เฉพาะ Qwen4-35B-A3B)
with open("sample.png", "rb") as f:
    b64 = base64.b64encode(f.read()).decode("utf-8")

vision = client.chat.completions.create(
    model="Qwen4-35B-A3B",
    messages=[{
        "role": "user",
        "content": [
            {"type": "text", "text": "สรุปข้อมูลสำคัญในภาพนี้เป็นภาษาไทย"},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
        ],
    }],
    max_tokens=512,
)
print(vision.choices[0].message.content)
```

---

## ⚙️ 5. การปรับจูน (Tuning) และการใช้งานพร้อมกันบน LAN

### การเลือก `-ReasoningEffort` ให้เหมาะกับงาน

| ค่า | ลักษณะ | แนะนำสำหรับ |
|---|---|---|
| `off` | ปิดการคิด ตอบทันที (`T=0.7, top_p=0.80`) | แชตไวๆ, แปลภาษา, Cline งานแก้เล็กๆ |
| `low` | คิดสั้น กระชับ | ⭐ **แนะนำสำหรับ Cline ทั่วไป และเวลาแชร์ใช้หลายคนใน LAN** |
| `high` *(ค่าเริ่มต้น)* | คิดละเอียดเป็นขั้นตอน | เขียนโค้ดหลายไฟล์, ออกแบบระบบ, วิเคราะห์เอกสารยาว |
| `xhigh` | คิดลึกสุด ใช้เวลาคิดนานขึ้น | ไล่บั๊กยากมาก, อัลกอริทึมซับซ้อน |

### การใช้งานพร้อมกันหลายคน (`n_slots = 4`)
- เซิร์ฟเวอร์แบ่ง KV cache แบบ Unified (`kv_unified = true`) รองรับสูงสุด **4 คำขอพร้อมกัน** (เกิน 4 จะเข้าคิวรออัตโนมัติ)
- ความเร็ว GPU จะแบ่งกันตามจำนวนคนที่ยิงพร้อมกัน (เช่น 2 คนพร้อมกันบน Qwen4 ได้ราว ~50–60 tok/s ต่อคน)

### พารามิเตอร์ทั้งหมดของสคริปต์ PowerShell

| พารามิเตอร์ | ค่าเริ่มต้น (`Qwen4` / `Qwen3.8`) | คำอธิบาย |
|---|---|---|
| `-BindHost` | `"0.0.0.0"` | `0.0.0.0` = รับทั้ง LAN + Local, `"127.0.0.1"` = เฉพาะเครื่องนี้ |
| `-Port` | `8080` | พอร์ต HTTP API + Web UI |
| `-CtxSize` | `262144` / `65536` | ขนาด Context window (ลดลงได้เพื่อประหยัด VRAM) |
| `-ReasoningEffort` | `"high"` | `off`, `low`, `high`, `xhigh` |
| `-ApiKey` | `""` | ตั้งรหัสผ่านสำหรับ API (ว่างไว้ = ไม่บังคับ key) |
| `-NoMtp` / `-NoVision` | *(ปิด)* | เฉพาะ Qwen4: ปิด MTP (~1.9 GB) หรือ Vision (~0.6 GB) |

---

## 🤖 6. การใช้งานแบบ Sub-Agent (`qwen-agent.cmd` & MCP)

เชื่อม `qwen-coder` MCP ไว้กับ Antigravity และ Copilot CLI เรียบร้อยแล้ว รวมถึงเรียกจาก CLI ได้จากทุกโฟลเดอร์:

เช็กสถานะ server, โมเดลที่ติดตั้ง และ VRAM:
```powershell
qwen-agent.cmd status
```

สั่งเขียน/แก้โค้ดด้วย Qwen4 (เร็ว) หรือ Qwen3.8-Flash-Next (โค้ดหนัก):
```powershell
qwen-agent.cmd task --profile qwen4 --cwd "C:\path\to\project" --validate "pytest" -p "เพิ่ม unit test ให้ฟังก์ชัน ..."
```

ถามสั้นๆ โดยไม่แก้ไฟล์:
```powershell
qwen-agent.cmd ask --profile auto -p "สรุปโครงสร้างไฟล์นี้" --files C:\path\to\file.py
```

---

## 🔧 7. แก้ปัญหาที่พบบ่อย (Troubleshooting)

| อาการ | สาเหตุ | วิธีแก้ไข |
|---|---|---|
| เครื่องในวง LAN เชื่อมพอร์ต `8080` ไม่ได้ | โดน Corporate Proxy ดัก หรือเซิร์ฟเวอร์ยังไม่เปิด | 1) เช็กบนโฮสต์ด้วย `C:\Qwen\switch-model.cmd status` <br> 2) ทดสอบจากเครื่องลูกด้วย `curl.exe --noproxy "*" http://10.83.16.47:8080/health` <br> 3) เพิ่ม `10.83.16.47` ใน `http.noProxy` ของ VS Code |
| Cline ขึ้น `401 Unauthorized` | ฝั่งโฮสต์เปิดด้วย `-ApiKey` แต่ใน Cline ใส่ไม่ตรง | ใส่ API Key ใน Cline ให้ตรงกับฝั่งโฮสต์ (หรือรันโฮสต์ใหม่แบบไม่ใส่ `-ApiKey`) |
| พอร์ต `8080` ชน (`bind failed`) | มี `llama-server` หรือโปรแกรมอื่นใช้พอร์ต 8080 อยู่ | รัน `C:\Qwen\stop-qwen.cmd` หรือส่ง `-Port 8081` |
| VRAM ไม่พอ / โหลดโมเดลไม่ขึ้น | **PLIM Ollama** กำลังถือ VRAM ค้างอยู่ | เช็กด้วย `nvidia-smi` หากมีงาน PLIM ค้างอยู่ให้รอจบ หรือหยุด PLIM ก่อน |
| เปิด Web UI แล้วตอบภาษาไทยเพี้ยน/มีอักษรจีนหลุด | ค่า Sampling ในเบราว์เซอร์ค้างจากของเก่า | กด Reset ค่าในหน้า Web UI เป็น `Temp=1.0, Top-P=0.95, Top-K=20, Min-P=0` |

---

## 🗂️ 8. โครงสร้างไฟล์หลักใน `C:\Qwen`

```text
C:\Qwen\
├── start-qwen4.cmd                  # 🟢 ดับเบิลคลิกเปิด Qwen4-35B-A3B
├── start-qwen38-flash-next.cmd      # 🟣 ดับเบิลคลิกเปิด Qwen3.8-Flash-Next
├── switch-model.cmd                 # 🔄 เมนู/CLI สลับโมเดล Qwen4 <-> Qwen3.8-Flash-Next
├── stop-qwen.cmd                    # 🔴 ปิด llama-server คืน GPU VRAM
├── manual.md                        # 📘 คู่มือฉบับนี้
├── run-qwen4-server.ps1             # สคริปต์หลักเปิด Qwen4 Server
├── run-qwen4-cli.ps1                # แชต Qwen4 ในเทอร์มินัล
├── run-qwen38-flash-next-server.ps1 # สคริปต์หลักเปิด Qwen3.8-Flash-Next Server
├── run-qwen38-flash-next-cli.ps1    # แชต Qwen3.8-Flash-Next ในเทอร์มินัล
├── bin\                             # llama.cpp b13002 (CUDA 12.4)
├── models\                          # โมเดล GGUF (Qwen4-35B-A3B & Qwen3.8-Flash-Next)
└── agents\                          # qwen_agent.py & qwen_mcp.py (MCP qwen-coder)
```

> [!NOTE]
> **สำหรับระบบ PLIM (Ollama):** ไฟล์ `switch_qwen.cmd` ในโฟลเดอร์นี้ใช้สำหรับสลับ GPU ระหว่าง **PLIM (`run_plim_gpu.ps1` พอร์ต 11434)** กับ **llama.cpp** — หากต้องการใช้งาน Qwen ใน `C:\Qwen` โดยไม่ชนกับ PLIM ให้เช็ก `nvidia-smi` ก่อนเปิดเสมอ
