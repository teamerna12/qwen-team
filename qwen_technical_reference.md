# คู่มือการใช้งาน Local Qwen Models ผ่าน llama.cpp (CUDA 12.4)

คู่มือฉบับนี้สรุปรายละเอียดการติดตั้ง โครงสร้างไฟล์ วิธีรันใช้งาน (`Qwen4-35B-A3B` และ `Qwen3.8-Flash-Next` ผ่าน CLI / Server / OpenAI API / Vision / MTP Speculative Decoding) ผลทดสอบจริง และการปรับจูนบนเครื่อง **`ATA-MA-WD2633`** (`NVIDIA RTX 5000 Ada Generation 32 GB VRAM`, RAM 64 GB) โดยแยกติดตั้งอิสระจาก Ollama ของระบบ PLIM

---

## 1. ภาพรวมและสเปกที่ติดตั้ง

| รายการ | `Qwen4-35B-A3B` (Fast / Daily / Vision) | `Qwen3.8-Flash-Next` (Heavy Coding) |
|---|---|---|
| **โมเดลต้นทาง** | `ggml-org/Qwen4-35B-A3B-GGUF` (`Qwen/Qwen4-35B-A3B`) | `unsloth/Qwen3.8-Flash-Next-GGUF` (`Qwen/Qwen3.8-Flash-Next`) |
| **สถาปัตยกรรม** | MoE 35B (Active ~3B/token) + 20B PLE + Vision + MTP | MoE 125B (Active ~6B/token) + 51B N-gram table + MTP |
| **Quantization ที่ใช้** | `Q4_K_M` (`30.64 GB`) + `mmproj Q8_0` (`0.57 GB`) + `mtp Q8_0` (`1.87 GB`) + `Multilingual-Fix LoRA v3.2` (`17.7 MB`) | `UD-IQ3_XXS` (`77.9 GiB` ใน 4 shards; 26.8 GiB เป็น N-gram lazy-load) + `mtp-shared-Q8_0` (`2.6 GiB`) |
| **Context ค่าเริ่มต้น** | `262144` (`256K`, `-ctk q8_0 -ctv q8_0`) | `65536` (`64K`, `-ctk q8_0 -ctv q8_0`) |
| **VRAM / RAM จริง** | GPU **`29,044 MiB / 32,760 MiB`** (100% GPU) | GPU **`28,352–28,386 MiB`** + **RAM ~16–18 GB** |
| **ความเร็ว Gen จริง** | **83.5 – 124.7 tok/s** (256K / 16K) | **22.4 – 34.1 tok/s** |
| **จุดเด่น** | เร็วมาก, ภาษาไทยลื่น, อ่านภาพได้, Context 256K | เขียนโค้ด/แก้บั๊กซับซ้อนระดับโปร (`LiveCodeBench 91.9`, `SWE-bench 81.0`) |

**สเปกเครื่อง & Runtime ร่วม:**
- **Runtime:** `llama.cpp` `v1.1.1-dev` (`build 13002`, commit `e339c7d31`) CUDA 12.4 x64
- **GPU / Driver / RAM:** `NVIDIA RTX 5000 Ada Generation` (`32,760 MiB` VRAM), Driver `596.71` (CUDA 13.2), System RAM `64 GB`
- **โฟลเดอร์ติดตั้ง:** [C:\Qwen](file:///C:/Qwen) (แยกอิสระจาก Ollama ของระบบ PLIM)

### โครงสร้างโฟลเดอร์

```text
C:\Qwen\
├── bin\                                  # llama.cpp b13002 + CUDA 12.4 runtime DLLs
│   ├── llama-server.exe                  # HTTP API Server + Web UI
│   ├── llama-cli.exe                     # Interactive / Single-turn CLI
│   ├── llama-bench.exe                   # เครื่องมือ Benchmark
│   └── cudart64_12.dll, cublas64_12.dll, ...
├── agents\
│   ├── qwen_agent.py                     # Headless coding sub-agent & CLI (รองรับหลายโปรไฟล์โมเดล)
│   └── qwen_mcp.py                       # MCP stdio server (`qwen-coder`)
├── models\
│   ├── Qwen4-35B-A3B-GGUF\               # Qwen4-35B-A3B Q4_K_M (3 shards) + mmproj + mtp + LoRA v3.2
│   └── Qwen3.8-Flash-Next-GGUF\          # Qwen3.8-Flash-Next UD-IQ3_XXS (4 shards) + mtp-shared-Q8_0
├── downloads\                            # ไฟล์ .zip ต้นฉบับและรายการ URL สำหรับ aria2c
├── start-qwen4.cmd                       # ดับเบิลคลิกเปิด Server: Qwen4-35B-A3B (ปิดตัวเก่าให้อัตโนมัติ)
├── start-qwen38-flash-next.cmd           # ดับเบิลคลิกเปิด Server: Qwen3.8-Flash-Next (ปิดตัวเก่าให้อัตโนมัติ)
├── switch-model.cmd                      # เมนู/CLI สลับโมเดล Qwen4 <-> Qwen3.8-Flash-Next + เช็กสถานะ/VRAM
├── stop-qwen.cmd                         # ปิด llama-server และคืน GPU VRAM
├── run-qwen4-server.ps1                  # เปิด Server: Qwen4-35B-A3B (256K ctx + LoRA + MTP + Vision)
├── run-qwen4-cli.ps1                     # แชต CLI: Qwen4-35B-A3B
├── run-qwen38-flash-next-server.ps1      # เปิด Server: Qwen3.8-Flash-Next (64K ctx + auto-fit)
├── run-qwen38-flash-next-cli.ps1         # แชต CLI: Qwen3.8-Flash-Next
├── download-qwen38-flash-next.ps1        # สคริปต์ดาวน์โหลด Qwen3.8-Flash-Next (resume อัตโนมัติ)
├── test-qwen4.ps1                        # สคริปต์ทดสอบ Qwen4 อัตโนมัติ (4 เคส + VRAM + ตรวจภาษาจีนหลุด)
└── qwen_manual.md                        # คู่มือฉบับนี้
```

> **หมายเหตุสำคัญเรื่องไฟล์แบ่งส่วน (Split GGUF):** เวลาส่งพารามิเตอร์ `-m` ให้ชี้ไปที่ไฟล์ shard แรกเสมอ (`...-00001-of-00003.gguf` สำหรับ Qwen4 หรือ `...-00001-of-00004.gguf` สำหรับ Qwen3.8-Flash-Next) แล้ว `llama.cpp` จะโหลด shard ที่เหลือให้อัตโนมัติ (ไม่สามารถเปิด 2 โมเดลพร้อมกันบน GPU 32 GB ได้)

---

## 2. วิธีรันใช้งานผ่านสคริปต์ (แนะนำ)

### 2.0 ไฟล์ `.cmd` ดับเบิลคลิกใช้งานด่วน (แนะนำสำหรับใช้งานประจำวัน)

สามารถดับเบิลคลิกจากโฟลเดอร์ `C:\Qwen` หรือเรียกจากเทอร์มินัล (`cmd` / PowerShell) ได้ทันที โดยทุกตัวจะ**ปิด `llama-server.exe` ตัวเก่าให้ก่อนอัตโนมัติ**เพื่อไม่ให้ VRAM ชนกัน:

| ไฟล์ | หน้าที่ | ใช้เมื่อไหร่ |
|---|---|---|
| [start-qwen4.cmd](file:///C:/Qwen/start-qwen4.cmd) | เปิดเซิร์ฟเวอร์ **`Qwen4-35B-A3B`** (256K ctx + Vision + MTP + LAN) | ใช้งานประจำวัน, แชตเร็ว, อ่านภาพ, Cline ทั่วไป |
| [start-qwen38-flash-next.cmd](file:///C:/Qwen/start-qwen38-flash-next.cmd) | เปิดเซิร์ฟเวอร์ **`Qwen3.8-Flash-Next`** (64K ctx + Heavy Coding + LAN) | งานเขียนโค้ดซับซ้อน, รีแฟกเตอร์หลายไฟล์, ไล่บั๊กยาก |
| [switch-model.cmd](file:///C:/Qwen/switch-model.cmd) | **ตัวสลับโมเดล** (`Qwen4` <-> `Qwen3.8-Flash-Next`) + เช็กสถานะ/LAN URL/VRAM | อยากสลับโมเดลไปมา หรือดูว่าตอนนี้เปิดโมเดลไหนอยู่ |
| [stop-qwen.cmd](file:///C:/Qwen/stop-qwen.cmd) | **ตัวปิด Qwen** — หยุด `llama-server.exe` และคืน GPU VRAM | เลิกใช้งาน หรือจะปล่อยการ์ดจอให้ PLIM / โปรแกรมอื่น |

> **ข้อแตกต่างกับ `switch_qwen.cmd`:** ไฟล์ `switch_qwen.cmd` (ขีดล่าง) เป็นตัวสลับระหว่าง **PLIM (Ollama)** กับ **VS Code** ส่วน `switch-model.cmd` (ขีดกลาง) เป็นตัวสลับโมเดลภายใน **`C:\Qwen` (`Qwen4-35B-A3B` <-> `Qwen3.8-Flash-Next`)**

#### ตัวอย่างการใช้งาน `.cmd` ในสถานการณ์จริง

**1) เปิด `Qwen4-35B-A3B` แบบต่างๆ:**
```cmd
:: แบบปกติ (เปิดรับทั้งเครื่องนี้และวง LAN พอร์ต 8080, ไม่บังคับ API Key)
C:\Qwen\start-qwen4.cmd

:: เปิดรับ LAN พร้อมตั้งรหัส API Key (แนะนำเวลาแชร์ให้เพื่อนร่วมงาน)
C:\Qwen\start-qwen4.cmd -ApiKey "my-lan-key"

:: เปิดโหมดตอบเร็ว (คิดสั้นลง) เหมาะกับ Cline ที่เน้นแก้โค้ดไวๆ
C:\Qwen\start-qwen4.cmd -ReasoningEffort low

:: ปิด Thinking ไปเลย (เร็วสุดๆ ไม่มี reasoning trace)
C:\Qwen\start-qwen4.cmd -ReasoningEffort off

:: ลด Context เหลือ 64K เพื่อประหยัด VRAM ไว้ทำงานอื่นควบคู่
C:\Qwen\start-qwen4.cmd -CtxSize 65536

:: จำกัดให้ใช้ได้เฉพาะเครื่องนี้เท่านั้น (ปิดไม่ให้วง LAN เข้า)
C:\Qwen\start-qwen4.cmd -BindHost 127.0.0.1

:: เปลี่ยนพอร์ตเป็น 8081 (กรณีพอร์ต 8080 ถูกโปรแกรมอื่นใช้อยู่)
C:\Qwen\start-qwen4.cmd -Port 8081
```

**2) เปิด `Qwen3.8-Flash-Next` สำหรับงานโค้ดหนัก:**
```cmd
:: แบบปกติ (64K ctx, auto-fit GPU 28 GB + RAM 17 GB)
C:\Qwen\start-qwen38-flash-next.cmd

:: แบบตั้ง API Key สำหรับวง LAN
C:\Qwen\start-qwen38-flash-next.cmd -ApiKey "my-lan-key"

:: แบบลดระดับการคิดเพื่อลดเวลารอคำตอบแรก (TTFT)
C:\Qwen\start-qwen38-flash-next.cmd -ReasoningEffort low
```

**3) ใช้ `switch-model.cmd` ทั้งแบบเมนูและแบบคำสั่งด่วน:**
- **ดับเบิลคลิก `C:\Qwen\switch-model.cmd`** จะขึ้นเมนูโต้ตอบพร้อมสถานะปัจจุบัน:
  ```text
  ============================================================
    Qwen Model Switcher (C:\Qwen)
  ============================================================
    Server : READY  (Model: Qwen4-35B-A3B, PID: 12345)
    Local  : http://127.0.0.1:8080/v1
    LAN    : http://10.83.16.47:8080/v1
    VRAM   : 29044 MiB, 32760 MiB

    [1] Qwen4-35B-A3B       (Fast / Daily / Vision / 256K ctx)
    [2] Qwen3.8-Flash-Next  (Heavy Coding / 125B MoE / 64K ctx)
    [3] Refresh Status
    [4] Stop Qwen Server    (Free GPU VRAM)
    [0] Exit
  ============================================================
  ```
- **สั่งจากเทอร์มินัลโดยตรง (ไม่ต้องกดเลือกเมนู):**
  ```cmd
  :: สลับไป Qwen4-35B-A3B (ปิดตัวเก่า -> เปิดหน้าต่างใหม่ -> รอจนขึ้น READY)
  C:\Qwen\switch-model.cmd qwen4

  :: สลับไป Qwen3.8-Flash-Next (ใช้ qwen38, 38 หรือ flash ก็ได้)
  C:\Qwen\switch-model.cmd qwen38

  :: เช็กสถานะโมเดลที่รันอยู่, LAN URL และ VRAM
  C:\Qwen\switch-model.cmd status

  :: ปิดเซิร์ฟเวอร์และคืน VRAM
  C:\Qwen\switch-model.cmd stop
  ```
- **ใช้ร่วมกับ API Key หรือรันแบบไม่หยุดรอ `Press any key` (สำหรับสคริปต์อัตโนมัติ):**
  ```cmd
  set QWEN_API_KEY=my-lan-key
  set QWEN_NOPAUSE=1
  C:\Qwen\switch-model.cmd qwen4
  ```
  *(ใน PowerShell ใช้ `$env:QWEN_API_KEY = "my-lan-key"; $env:QWEN_NOPAUSE = "1"; C:\Qwen\switch-model.cmd qwen4`)*

**4) ปิดเซิร์ฟเวอร์และคืน GPU VRAM:**
```cmd
:: ปิดเซิร์ฟเวอร์แล้วแสดงค่า VRAM คงเหลือ
C:\Qwen\stop-qwen.cmd

:: ปิดแบบเงียบ ไม่ต้องกดปุ่ม pause (เหมาะสำหรับเรียกต่อในสคริปต์อื่น)
C:\Qwen\stop-qwen.cmd --quiet
```

---

### 2.1 เปิด Local / LAN API Server + Web UI (`run-qwen4-server.ps1`)

เปิดพอร์ต `8080` บนทุกอินเทอร์เฟซ (`0.0.0.0` เป็นค่าเริ่มต้น) พร้อม Web UI (`http://127.0.0.1:8080` / `http://10.83.16.47:8080`) และ OpenAI-compatible API (`http://127.0.0.1:8080/v1` / `http://10.83.16.47:8080/v1`), เปิดใช้ **Vision (`mmproj`)** และ **MTP Speculative Decoding (`draft-mtp`)** อัตโนมัติ:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "C:\Qwen\run-qwen4-server.ps1"
```

**พารามิเตอร์ที่ปรับได้:**

| พารามิเตอร์ | ค่าเริ่มต้น | ตัวอย่าง / คำอธิบาย |
|---|---:|---|
| `-BindHost` | `"0.0.0.0"` | ที่อยู่ IP ที่ bind (`0.0.0.0` = รับทั้งเครื่องนี้และวง LAN, ใส่ `"127.0.0.1"` เพื่อจำกัดเฉพาะเครื่องนี้) |
| `-Port` | `8080` | เปลี่ยนพอร์ต เช่น `-Port 8081` |
| `-CtxSize` | `262144` | ขนาด Context window เช่น `-CtxSize 65536`, `-CtxSize 131072` หรือ `-CtxSize 262144` |
| `-KvCacheType` | `"q8_0"` | ชนิด KV cache (`-ctk` / `-ctv`) เช่น `"q8_0"` หรือ `"f16"` |
| `-ReasoningEffort` | `"high"` | ระดับการคิดก่อนตอบ: `xhigh`, `high`, `low`, `off` |
| `-ApiKey` | `""` | *(Optional)* ตั้ง API Key สำหรับบังคับยืนยันตัวตนจากเครื่องในวง LAN เช่น `-ApiKey "my-lan-key"` |
| `-NoMtp` | *(ปิด)* | ใส่ `-NoMtp` เพื่อปิด MTP speculative decoding (ประหยัด VRAM ~1.9 GB) |
| `-NoVision` | *(ปิด)* | ใส่ `-NoVision` เพื่อปิด Vision encoder (ประหยัด VRAM ~0.6 GB) |
| `-NoMultilingualFix` | *(เปิดใช้งานแก้ภาษาจีนหลุดอัตโนมัติ)* | ใส่ `-NoMultilingualFix` เพื่อปิดการโหลด `qwen4-35b-a3b-multilingual-fix.gguf` |

ตัวอย่าง: เปิดพอร์ต `8081`, context 64K, โหมดคิดเร็ว (`low`):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "C:\Qwen\run-qwen4-server.ps1" -Port 8081 -CtxSize 65536 -ReasoningEffort low
```

เมื่อเซิร์ฟเวอร์พร้อมใช้งาน สามารถเปิดเบราว์เซอร์ไปที่ `http://127.0.0.1:8080` เพื่อแชตและแนบรูปภาพได้ทันที (หากเคยปรับค่า Sampling ในหน้า Web UI ค้างไว้ แนะนำให้กด Reset ค่ากลับเป็น `Temperature = 1.0`, `Top-P = 0.95`, `Top-K = 20`, `Min-P = 0`)

---

### 2.2 แชตผ่านเทอร์มินัล (`run-qwen4-cli.ps1`)

**แบบโต้ตอบต่อเนื่อง (Interactive Chat):**

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "C:\Qwen\run-qwen4-cli.ps1"
```

**แบบถามครั้งเดียวแล้วจบ (Single-turn):**

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "C:\Qwen\run-qwen4-cli.ps1" -ReasoningEffort low -Prompt "สรุปความต่างระหว่าง REST API กับ GraphQL เป็นตารางภาษาไทย"
```

คำสั่งภายในโหมด Interactive CLI:
- `/clear` — ล้างประวัติการสนทนา
- `/regen` — สั่งสร้างคำตอบล่าสุดใหม่
- `/read <path>` — แนบไฟล์ข้อความเข้า prompt
- `/exit` หรือ `Ctrl+C` — ออกจากโปรแกรม

---

### 2.3 เปิดใช้งาน `Qwen3.8-Flash-Next` (`run-qwen38-flash-next-server.ps1` / CLI)

สำหรับงานเขียนโค้ดซับซ้อนหรือไล่แก้หลายไฟล์ (ใช้พอร์ต `8080`, Web UI และ API เหมือนกัน — **ต้องปิด `Qwen4-35B-A3B` ก่อน หรือสลับอัตโนมัติผ่าน `qwen-agent.cmd`**):

```powershell
# เปิด Server (64K ctx, auto-fit GPU + RAM)
powershell -NoProfile -ExecutionPolicy Bypass -File "C:\Qwen\run-qwen38-flash-next-server.ps1"

# แชต CLI
powershell -NoProfile -ExecutionPolicy Bypass -File "C:\Qwen\run-qwen38-flash-next-cli.ps1"
```

**พารามิเตอร์ที่ปรับได้ ([run-qwen38-flash-next-server.ps1](file:///C:/Qwen/run-qwen38-flash-next-server.ps1)):**

| พารามิเตอร์ | ค่าเริ่มต้น | ตัวอย่าง / คำอธิบาย |
|---|---:|---|
| `-BindHost` | `"0.0.0.0"` | ที่อยู่ IP ที่ bind (`0.0.0.0` = รับทั้งเครื่องนี้และวง LAN, ใส่ `"127.0.0.1"` เพื่อจำกัดเฉพาะเครื่องนี้) |
| `-Port` | `8080` | เปลี่ยนพอร์ต เช่น `-Port 8081` |
| `-CtxSize` | `65536` | ขนาด Context window (`64K`) |
| `-KvCacheType` | `"q8_0"` | ชนิด KV cache (`-ctk` / `-ctv`) |
| `-ReasoningEffort` | `"high"` | ระดับการคิดก่อนตอบ: `xhigh`, `high`, `low`, `off` |
| `-ApiKey` | `""` | *(Optional)* ตั้ง API Key สำหรับบังคับยืนยันตัวตนจากเครื่องในวง LAN |
| `-EnableMtp` | *(ปิด)* | ใส่ `-EnableMtp` เพื่อลองเปิด MTP draft (ต้องใช้ build `unslothai/llama.cpp` สำหรับไฟล์ `shared-` หรือใช้ไฟล์ non-shared) |

---

### 2.4 รันคำสั่ง `llama-server.exe` โดยตรง (ขั้นสูง)

```powershell
& "C:\Qwen\bin\llama-server.exe" `
  -m "C:\Qwen\models\Qwen4-35B-A3B-GGUF\Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf" `
  --mmproj "C:\Qwen\models\Qwen4-35B-A3B-GGUF\mmproj-Qwen4-35B-A3B-Q8_0.gguf" `
  --spec-type draft-mtp `
  --spec-draft-model "C:\Qwen\models\Qwen4-35B-A3B-GGUF\mtp-Qwen4-35B-A3B-Q8_0.gguf" `
  --lora "C:\Qwen\models\Qwen4-35B-A3B-GGUF\qwen4-35b-a3b-multilingual-fix.gguf" `
  --alias Qwen4-35B-A3B `
  --host 0.0.0.0 --port 8080 `
  -c 262144 -ctk q8_0 -ctv q8_0 -ngl 999 `
  --lazy-mode auto --fit on --flash-attn on --jinja `
  --reasoning-effort high `
  --temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0 --presence-penalty 0.0 --repeat-penalty 1.0
```

**ความหมายของ Flags สำคัญสำหรับ Qwen4:**
- `--lora <lora.gguf>`: โหลด `LPFchan/Qwen4-35B-A3B-Multilingual-Fix-LoRA` (v3.2) ปรับเฉพาะ `output.weight` เพื่อป้องกันอักษรจีนตัวย่อหลุดในภาษาไทยและภาษาอื่น (ใช้ร่วมกับ MTP ได้และไม่เพิ่ม latency)
- `-ctk q8_0 -ctv q8_0`: บีบอัด KV cache เป็น 8-bit ช่วยให้ขยาย Context ได้ถึง `262144` (`256K`) ภายใน VRAM 32 GB
- `--lazy-mode auto`: ให้ตาราง 20B Per-Layer N-gram Embedding (PLE) โหลดแบบ on-demand จาก SSD แทนที่จะกิน VRAM/RAM ทั้งหมด
- `--spec-type draft-mtp --spec-draft-model <mtp.gguf>`: เปิด Multi-Token Prediction speculative decoding ช่วยเร่งความเร็วการตอบจาก ~91 tok/s เป็น ~110–125 tok/s
- `--mmproj <mmproj.gguf>`: เปิดความสามารถอ่านภาพ (Multimodal Vision)
- `--fit on`: ปรับการจัดสรรเลเยอร์และ context ให้พอดีกับ VRAM 32 GB อัตโนมัติ
- `--flash-attn on`: เปิด Flash Attention ลดการใช้ VRAM ของ KV cache
- `--jinja`: ใช้ Chat template มาตรฐานของ Qwen4 (จำเป็นสำหรับ Thinking / Tool calling)
- `--reasoning-effort <xhigh|high|low|off>`: ควบคุมความละเอียดในการคิด (หรือใช้ `--reasoning off` เพื่อปิด thinking trace ทั้งหมด)

---

## 3. การเรียกใช้งานผ่าน OpenAI-Compatible API

เมื่อรัน server แล้ว (`run-qwen4-server.ps1` หรือ `run-qwen38-flash-next-server.ps1`) สามารถเรียก endpoint มาตรฐาน OpenAI ได้ที่ `http://127.0.0.1:8080/v1`:
- Health check: `GET http://127.0.0.1:8080/health`
- Model list / alias: `GET http://127.0.0.1:8080/v1/models` (`Qwen4-35B-A3B` หรือ `Qwen3.8-Flash-Next`)
- Chat completions: `POST http://127.0.0.1:8080/v1/chat/completions`
- *(หมายเหตุ: Vision/`image_url` ใช้ได้เฉพาะตอนเปิด `Qwen4-35B-A3B`; ส่วน `Qwen3.8-Flash-Next` เป็น Text/Code เท่านั้น)*

### 3.1 ตัวอย่าง PowerShell (ข้อความ)

```powershell
$body = @{
    model       = "Qwen4-35B-A3B"
    messages    = @(
        @{ role = "system"; content = "ตอบเป็นภาษาไทย กระชับ ชัดเจน" }
        @{ role = "user";   content = "อธิบายหลักการทำงานของ Mixture-of-Experts (MoE) ใน 3 บรรทัด" }
    )
    temperature = 1.0
    top_p       = 0.95
    top_k       = 20
    max_tokens  = 512
} | ConvertTo-Json -Depth 10 -Compress

$bytes = [Text.Encoding]::UTF8.GetBytes($body)
$res = Invoke-RestMethod -Uri "http://127.0.0.1:8080/v1/chat/completions" `
    -Method Post -ContentType "application/json; charset=utf-8" -Body $bytes

Write-Host "=== Thinking ===" -ForegroundColor DarkGray
Write-Host $res.choices[0].message.reasoning_content
Write-Host "=== Answer ===" -ForegroundColor Green
Write-Host $res.choices[0].message.content
```

> **ทิป PowerShell 5.1:** ควรแปลง JSON เป็น UTF-8 bytes (`[Text.Encoding]::UTF8.GetBytes($body)`) เสมอเมื่อมีภาษาไทย เพื่อป้องกันปัญหาตัวอักษรเพี้ยน (mojibake)

### 3.2 ตัวอย่าง Python (`openai` SDK) — ข้อความ + อ่านภาพ (Vision)

```python
import base64
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8080/v1", api_key="not-needed")

# 1) Text Chat
resp = client.chat.completions.create(
    model="Qwen4-35B-A3B",
    messages=[{"role": "user", "content": "เขียน SQL query หา Top 5 ลูกค้าที่มียอดซื้อสูงสุด"}],
    temperature=1.0,
    top_p=0.95,
    max_tokens=1024,
)
print(resp.choices[0].message.content)

# 2) Vision (Image + Text)
with open("sample.png", "rb") as f:
    b64 = base64.b64encode(f.read()).decode("utf-8")

vision_resp = client.chat.completions.create(
    model="Qwen4-35B-A3B",
    messages=[
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "สรุปข้อมูลสำคัญในภาพนี้เป็นภาษาไทย"},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
            ],
        }
    ],
    max_tokens=512,
)
print(vision_resp.choices[0].message.content)
```

### 3.3 การเชื่อมต่อจาก Cline ใน VS Code และ IDE / Client อื่นๆ (ทั้งเครื่องนี้และวง LAN)

#### A. คู่มือตั้งค่า **Cline ใน VS Code** (ทีละขั้นตอนสำหรับเครื่องอื่นในวง LAN)

1. เปิด VS Code บนเครื่องในวง LAN → คลิกไอคอน **Cline** ที่แถบด้านซ้าย → กดปุ่ม **Settings (รูปฟันเฟือง)** มุมขวาบน
2. กรอกค่าตามตารางด้านล่าง (แนะนำให้สร้างเก็บไว้ 2 Profile ใน Cline ถ้ามีการสลับโมเดลไปมา):

| ช่องตั้งค่าใน Cline | สำหรับ `Qwen4-35B-A3B` (เร็ว / Vision) | สำหรับ `Qwen3.8-Flash-Next` (โค้ดหนัก) |
|---|---|---|
| **API Provider** | `OpenAI Compatible` | `OpenAI Compatible` |
| **Base URL** | `http://10.83.16.47:8080/v1` *(หรือ `http://ATA-MA-WD2633:8080/v1`)* | `http://10.83.16.47:8080/v1` |
| **API Key** | ใส่ค่าอะไรก็ได้ที่ไม่ว่าง เช่น `local` *(หรือใส่ key เดียวกับ `-ApiKey`)* | เหมือนกัน |
| **Model ID** | `Qwen4-35B-A3B` | `Qwen3.8-Flash-Next` |
| **Context Window** *(Model Config)* | `262144` *(หรือตั้ง `131072` เพื่อให้ส่ง prompt ไวขึ้น)* | `65536` |
| **Max Output Tokens** | `8192` หรือ `16384` | `8192` หรือ `16384` |
| **Supports Images** | **ติ๊กเปิด** (รองรับแนบภาพหน้าจอให้ Cline อ่าน) | **ไม่ต้องติ๊ก** (Text/Code เท่านั้น) |
| **Supports Prompt Cache** | ไม่ต้องติ๊ก *(llama.cpp ทำ prefix cache ฝั่งเซิร์ฟเวอร์อัตโนมัติ)* | ไม่ต้องติ๊ก |

*(ถ้าใช้งานบนเครื่อง `ATA-MA-WD2633` เอง ให้ใช้ Base URL เป็น `http://127.0.0.1:8080/v1`)*

#### B. วิธีทดสอบการเชื่อมต่อจากเครื่องลูกในวง LAN ก่อนเริ่มใช้ Cline

เปิด PowerShell หรือ Command Prompt บนเครื่องลูก แล้วลองรันทีละขั้น:

```powershell
# 1) เช็กว่าพอร์ต 8080 ของเครื่องโฮสต์เปิดรับจากวง LAN หรือไม่ (TcpTestSucceeded ต้องเป็น True)
Test-NetConnection -ComputerName 10.83.16.47 -Port 8080

# 2) เช็กสถานะเซิร์ฟเวอร์ (ต้องได้ {"status":"ok"})
curl.exe --noproxy "*" http://10.83.16.47:8080/health

# 3) ดูชื่อ Model ID ที่เปิดอยู่ตอนนี้ (กรณีไม่ได้ตั้ง API Key)
curl.exe --noproxy "*" http://10.83.16.47:8080/v1/models

# 4) ดูชื่อ Model ID (กรณีฝั่งโฮสต์ตั้ง -ApiKey "my-lan-key")
curl.exe --noproxy "*" -H "Authorization: Bearer my-lan-key" http://10.83.16.47:8080/v1/models
```

#### C. การตั้งค่า Bypass Proxy บนเครื่องลูก (กรณีบริษัทใช้ Corporate Proxy)

หากคำสั่ง `curl.exe --noproxy "*"` ผ่าน แต่ใน VS Code / Cline ขึ้น `Connection error` หรือ `502 / 403` แปลว่า VS Code วิ่งออก corporate proxy ให้แก้โดย:
- **ใน VS Code (`settings.json`):** เพิ่ม `http.noProxy` (หรือปิด `http.proxySupport` ชั่วคราว):
  ```json
  {
    "http.noProxy": ["10.83.16.47", "ATA-MA-WD2633", "127.0.0.1", "localhost"]
  }
  ```
- **ใน Windows Environment Variable:** เพิ่ม `10.83.16.47;ATA-MA-WD2633;10.*` ใน `NO_PROXY` หรือใน **Internet Options → LAN Settings → Proxy → Advanced → Exceptions**

#### D. ตัวอย่างการตั้งค่า Client อื่นๆ บนวง LAN

- **Roo Code (VS Code):** ตั้งค่าเหมือน Cline ทุกช่อง (`OpenAI Compatible`, Base URL `http://10.83.16.47:8080/v1`, Model ID `Qwen4-35B-A3B`)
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
- **Open WebUI:** ไปที่ **Admin Panel → Settings → Connections → OpenAI API** → เพิ่ม URL `http://10.83.16.47:8080/v1` และ API Key แล้วกด Refresh

> **หมายเหตุสำหรับเครื่องในวง LAN:**
> - เซิร์ฟเวอร์เปิด `n_slots = 4` (Unified KV cache) รองรับการยิง request พร้อมกันสูงสุด 4 เครื่อง (ถ้ามาเกิน 4 เครื่องจะเข้าคิวรออัตโนมัติ ไม่หลุด)
> - เครื่อง `ATA-MA-WD2633` ปิด Windows Firewall ทุก profile ไว้แล้ว จึงเชื่อมต่อพอร์ต `8080` ได้ทันที (หากเปิด Firewall ภายหลัง ให้รัน PowerShell แบบ Admin: `New-NetFirewallRule -DisplayName "Qwen llama-server 8080" -Direction Inbound -Protocol TCP -LocalPort 8080 -Action Allow`)

---

### 3.4 ตัวอย่างการเรียก API เพิ่มเติม (`curl.exe` + API Key + Streaming)

**1) ทดสอบยิง Chat Completion จากเครื่องในวง LAN ด้วย `curl.exe` (รองรับ API Key):**
```cmd
curl.exe --noproxy "*" http://10.83.16.47:8080/v1/chat/completions ^
  -H "Content-Type: application/json" ^
  -H "Authorization: Bearer my-lan-key" ^
  -d "{\"model\":\"Qwen4-35B-A3B\",\"messages\":[{\"role\":\"user\",\"content\":\"Hello! Reply in 1 short sentence.\"}],\"max_tokens\":128}"
```

**2) ตัวอย่าง Python (`openai` SDK) แบบ Streaming จากเครื่องในวง LAN:**
```python
from openai import OpenAI

client = OpenAI(
    base_url="http://10.83.16.47:8080/v1",
    api_key="my-lan-key",  # ถ้าฝั่งโฮสต์ไม่ตั้ง -ApiKey ใส่ "not-needed" ได้
)

stream = client.chat.completions.create(
    model="Qwen4-35B-A3B",
    messages=[{"role": "user", "content": "เขียนฟังก์ชัน Python อ่านไฟล์ CSV แล้วสรุปยอดขายรายเดือน"}],
    temperature=1.0,
    top_p=0.95,
    stream=True,
)

for chunk in stream:
    delta = chunk.choices[0].delta
    # แสดงข้อความคำตอบแบบไหลทีละ token
    if delta.content:
        print(delta.content, end="", flush=True)
print()
```

---

## 4. ผลการทดสอบจริงบนเครื่องนี้ (Benchmark)

ทดสอบด้วย [test-qwen4.ps1](file:///C:/Qwen/test-qwen4.ps1) บน **NVIDIA RTX 5000 Ada (32 GB VRAM)**, `Q4_K_M` + `mmproj-Q8_0` + `mtp-Q8_0` + Context `16384` + `--lazy-mode auto`:

- **การใช้งาน VRAM:** `23,878 MiB / 32,760 MiB` (**~23.3 GB**, เหลือว่าง **~8.9 GB**)
- **เปรียบเทียบความเร็ว:**
  - ไม่เปิด MTP (`llama-cli`): **91.0 tok/s** (Prompt 221.1 tok/s)
  - เปิด **MTP (`draft-mtp`)** (`llama-server`): **106.5 – 124.7 tok/s** (เร็วขึ้น ~24–37%)

| เคสทดสอบ | Prompt Speed | Gen Speed | MTP Accept Rate | ผลลัพธ์ |
|---|---:|---:|---:|---|
| 1. ภาษาไทย + Python (`sieve(n)`) | 154.5 t/s | **112.9 t/s** | 45.6% | โค้ดถูกต้อง + อธิบาย `O(n log log n)` และ `O(n)` ครบถ้วน |
| 2. คณิตศาสตร์ & การให้เหตุผล | 574.4 t/s | **124.7 t/s** | 52.7% | แก้โจทย์ถูก (ปากกา 25 บาท, สมุด 35 บาท) แสดง `reasoning_content` ชัดเจน |
| 3. อ่านภาพ (Multimodal Vision) | 347.3 t/s | **106.5 t/s** | 41.0% | อ่านข้อความ `QWEN4 OK 2026`, ตัวอักษรสีเหลือง, พื้นหลังกรอบสีน้ำเงิน ถูกต้อง 100% |

รันชุดทดสอบซ้ำได้ตลอดเวลาด้วย:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "C:\Qwen\test-qwen4.ps1"
```

---

## 5. การปรับจูนประสิทธิภาพ (Tuning)

1. **ขนาด Context กับการใช้งาน VRAM จริงบนเครื่องนี้ (รวม `mmproj` + `mtp` + `LoRA`):**
   - `16K` (`16384`, KV `f16`): **23,504 MiB** (~23.0 GB)
   - `32K` (`32768`, KV `f16`): **24,112 MiB** (~23.5 GB)
   - **`256K` (`262144`, `-ctk q8_0 -ctv q8_0`) — ค่าเริ่มต้นปัจจุบัน:** **29,044 MiB** (~28.4 GB, เหลือว่าง **3,198 MiB**, ความเร็ว ~83.5 t/s)
   - หากต้องการลดการใช้ VRAM ชั่วคราว (เช่น เพื่อรันงานอื่นควบคู่) สามารถส่ง `-CtxSize 65536` หรือ `-CtxSize 131072` ได้ทันที
2. **การเลือก `ReasoningEffort` ให้เหมาะกับงาน (ลดเวลารอคำตอบแรก / TTFT):**

   | ค่า `-ReasoningEffort` | ลักษณะการทำงาน | เหมาะกับงานแบบไหน |
   |---|---|---|
   | `off` | ปิดการคิด ตอบทันที (`T=0.7, top_p=0.80, presence_penalty=1.5`) | แชตถาม-ตอบไวๆ, แปลภาษา, สรุปข้อความ, Cline งานแก้โค้ดง่ายๆ |
   | `low` | คิดสั้นๆ กระชับ แล้วตอบ | **แนะนำสำหรับ Cline ทั่วไป** (สมดุลระหว่างความแม่นยำกับความเร็ว) |
   | `high` *(ค่าเริ่มต้น)* | คิดละเอียดเป็นขั้นตอน | เขียนโค้ดหลายไฟล์, ออกแบบระบบ, วิเคราะห์เอกสารยาว |
   | `xhigh` | คิดลึกสุด ใช้ token คิดเยอะ | ไล่บั๊กยากมาก, คณิตศาสตร์/อัลกอริทึมซับซ้อน |

3. **การใช้งานพร้อมกันหลายคนบนวง LAN (`n_slots = 4`):**
   - `llama-server` แบ่ง KV cache แบบ Unified (`kv_unified = true`) รองรับได้สูงสุด **4 คำขอพร้อมกัน** โดยไม่ต้องจอง VRAM ซ้ำ 4 เท่า
   - หากมีเพื่อนร่วมงานใน LAN ใช้งานพร้อมกัน 2–4 คน ความเร็วรวมของ GPU จะถูกแบ่งกันตามจำนวน slot ที่กำลังประมวลผล (เช่น 2 คนพร้อมกันจะได้ ~50–60 tok/s ต่อคนบน Qwen4)
   - แนะนำให้ตั้ง `-ReasoningEffort low` เมื่อมีผู้ใช้งานใน LAN พร้อมกันหลายคน เพื่อไม่ให้แต่ละคำขอถือ slot นานเกินไป
4. **ค่า Sampling ที่แนะนำสำหรับ Qwen4 (ตั้งค่าให้อัตโนมัติในสคริปต์แล้ว):**
   - โหมด Thinking (`xhigh`/`high`/`low`): `temp = 1.0`, `top_p = 0.95`, `top_k = 20`, `min_p = 0.0`, `presence_penalty = 0.0`
   - โหมด Non-thinking (`off`): `temp = 0.7`, `top_p = 0.80`, `top_k = 20`, `min_p = 0.0`, `presence_penalty = 1.5`
   - การแก้ปัญหาภาษาจีนหลุด (Hanzi leakage): ใช้ `LPFchan/Qwen4-35B-A3B-Multilingual-Fix-LoRA` (Global v3.2, Rank-37 บน `output.weight`) ผ่าน `--lora` ซึ่งโหลดให้อัตโนมัติและทำงานร่วมกับ MTP ได้โดยไม่เพิ่ม latency
5. **หากต้องการขยายไปรุ่นความละเอียดสูงกว่า (`Q8_0` หรือ `BF16`):**
   - `Q8_0` (~60 GB, resident ~37.6 GB): ใกล้เคียงโมเดลเต็มมาก จะใช้ GPU 32 GB + RAM บางส่วน
   - `BF16` (~113 GB, resident ~70 GB+): โมเดลเต็มไม่ quantize จะใช้ GPU 32 GB + RAM 64 GB + lazy-load SSD (ช้ากว่า `Q4_K_M` มาก)

---

## 6. การแก้ปัญหาที่พบบ่อย (Troubleshooting)

| อาการ / ปัญหา | สาเหตุ | วิธีแก้ไข |
|---|---|---|
| `hf download` ค้างที่ 0 MB สำหรับไฟล์ใหญ่ | `hf_xet` (Rust TLS) ติด Corporate TLS inspection / proxy | ใช้ `aria2c -x 16 -s 16 -k 8M --file-allocation=none --continue=true` โหลดตรงจาก URL `https://huggingface.co/.../resolve/main/<filename>` |
| `aria2c` ขึ้น `Got EOF from the server` ระหว่างโหลดไฟล์ >10 GB | ลิงก์ pre-signed redirect ของ Hugging Face หมดอายุ (~35–40 นาที) | รันคำสั่ง `aria2c --continue=true` ซ้ำเดิม ระบบจะขอ pre-signed URL ใหม่และโหลดต่อจากเปอร์เซ็นต์เดิมทันที |
| `CUDA error` หรือมองไม่เห็น GPU | ใช้ CUDA build ใหม่กว่าที่ไดรเวอร์รองรับ (เช่น CUDA 13.5 บนไดรเวอร์ที่รองรับสูงสุด 13.2) | ใช้ `llama-*-bin-win-cuda-12.4-x64.zip` คู่กับ `cudart-llama-bin-win-cuda-12.4-x64.zip` และเช็กด้วย `bin\llama-cli.exe --list-devices` |
| พอร์ต `8080` ถูกใช้งานอยู่แล้ว (`bind failed`) | มีโปรเซสอื่นถือพอร์ต 8080 | ส่ง `-Port 8081` (หรือพอร์ตอื่นที่ว่าง) ตอนรัน `run-qwen4-server.ps1` |
| VRAM ไม่พอเมื่อเปิดพร้อมโมเดลใน Ollama | Ollama (`C:\Users\Public\PLIM\tools\ollama`) โหลดโมเดลค้างใน GPU | เช็กด้วย `nvidia-smi` และ `ollama ps` ก่อนรัน (หรือใช้ `-NoMtp -NoVision` เพื่อลด VRAM ลง ~2.5 GB) |
| ตอบภาษาไทยแล้วมีอักษรจีนหลุดแทรก | ปัญหา routing/unembedding ของ Qwen4 ต้นฉบับ + sampling ไม่ตรงสเปก | สคริปต์โหลด `qwen4-35b-a3b-multilingual-fix.gguf` (`--lora`) พร้อม sampling ทางการให้อัตโนมัติแล้ว (เช็กที่ `GET http://127.0.0.1:8080/lora-adapters` ต้องขึ้น `scale: 1.0`) และหากใช้ Web UI ให้ Reset ค่า sampling ในเบราว์เซอร์เป็น `T=1.0, top_p=0.95, top_k=20, min_p=0` |
| `common_fit_params: n_gpu_layers already set by user to 999, abort` | ส่ง `-ngl 999` คู่กับ `--fit on` บนโมเดลขนาดใหญ่เกิน 32 GB (`Qwen3.8-Flash-Next`) | ใช้ `-ngl auto` ร่วมกับ `--fit on --fit-target 3072` (ตั้งค่าให้แล้วใน `run-qwen38-flash-next-*.ps1`) เพื่อให้ `llama.cpp` แบ่ง layer ลง CPU RAM อัตโนมัติ |
| `check_tensor_dims: tensor 'token_embd.weight' not found` | ส่ง `-md mtp-*-shared-*.gguf` บน upstream `llama.cpp b13002` ซึ่งไม่รองรับ `borrow_shared_tensor` | ปิด MTP เป็นค่าเริ่มต้นใน `run-qwen38-flash-next-server.ps1` (ใช้ `-EnableMtp` เฉพาะเมื่อเปลี่ยน binary เป็น `unslothai/llama.cpp` หรือใช้ไฟล์ MTP แบบ non-shared) |
| สลับโปรไฟล์ไม่ได้ทั้งที่เห็นไฟล์ `00001` แล้ว | ไฟล์ shard 2–4 ยังโหลดไม่ครบ หรือยังมีไฟล์ `.aria2` ค้างอยู่ | รัน [download-qwen38-flash-next.ps1](file:///C:/Qwen/download-qwen38-flash-next.ps1) ให้จบครบทุก shard และตรวจด้วย `qwen-agent.cmd status` จน `installed_profiles` เป็น `true` |
| เครื่องอื่นในวง LAN เชื่อมต่อพอร์ต `8080` ไม่ได้ | เซิร์ฟเวอร์ยังรัน instance เก่าที่ bind `127.0.0.1`, โดน corporate proxy ดัก, หรือ Windows Firewall เปิดอยู่ | 1) รีสตาร์ท `run-qwen4-server.ps1` แล้วเช็กด้วย `netstat -ano \| findstr :8080` ว่าขึ้น `0.0.0.0:8080` 2) ทดสอบจากเครื่องปลายทางด้วย `curl.exe --noproxy "*" http://10.83.16.47:8080/v1/models` 3) เพิ่ม `10.83.16.47` ใน `NO_PROXY` / `ProxyOverride` ของเครื่องปลายทาง |

---

## 7. ผลเปรียบเทียบ `Qwen4-35B-A3B` vs `qwen3.8:27b` บนงานจริง (2026-12-05)

ผลจากการรัน [bench_qwen38_vs_qwen4.py](file:///C:/Qwen/bench_qwen38_vs_qwen4.py) และ [bench_phase2.py](file:///C:/Qwen/bench_phase2.py) บน RTX 5000 Ada (32 GB VRAM):

### 7.1 งาน Text / JSON / SQL / OT-Asset OCR / Reasoning ภาษาไทย (**Qwen4 ชนะ**)

| หัวข้อ | `qwen3.8:27b` (Ollama) | `Qwen4-35B-A3B` (`llama.cpp` + MTP) |
|---|---:|---:|
| ความเร็ว Gen (tok/s) | 60 – 91 t/s | **103 – 124 t/s** (~1.4–1.9x เร็วกว่า) |
| ความแม่นยำ (ปิด Thinking) | 5/6 (พลาดคำนวณ Cycle Time/OEE 1,440 ชิ้น, 23.1s) | **6/6 (100%, 7.2s)** |
| ความแม่นยำ (เปิด Thinking) | 6/6 (4.3 – 16.0s) | **6/6 (0.7 – 11.8s)** |
| VRAM (16K ctx) | **19.2 GB** | 23.9 GB (รวม `mmproj` + `mtp`) |

### 7.2 งาน PLIM Machine Photo Vision (11 ภาพโรงงานจริง, 187 ป้าย, `eval_machine_vision.py`) (**`qwen3.8:27b` ชนะ**)

| โมเดล / Pipeline | ตอบผ่าน | อ่านข้อความ (187 ป้าย) | Station | Machine Name | Brands | เดามั่ว (Invented) | เวลากลาง/ภาพ |
|---|---:|---:|---:|---:|---:|---:|---:|
| `qwen3.8:27b` (`single`) | 11/11 | 127/187 (68%) | **11/11 (100%)** | **4/9 (44%)** | 2/2 (100%) | 2 | 17.6 s |
| `Qwen4-35B-A3B` (`single`, off) | 11/11 | **132/187 (71%)** | 9/11 (82%) | 1/9 (11%) | 2/2 (100%) | **0** | **8.3 s** |
| **`qwen3.8:27b` (`zoom+OCR`)** | **11/11** | **165/187 (88%)** | **11/11 (100%)** | **7/9 (78%)** | 1/2 (50%) | 1 | 32.7 s |
| `Qwen4-35B-A3B` (`zoom+OCR`, off) | 10/11 | 148/187 (79%) | 10/11 (91%) | 3/9 (33%) | 1/2 (50%) | **0** | **23.2 s** |
| `Qwen4-35B-A3B` (`zoom+OCR`, low) | 11/11 | 148/187 (79%) | 9/11 (82%) | 2/9 (22%) | 1/2 (50%) | **0** | 64.1 s |

### การเลือกใช้โมเดลในเครื่อง
- **`qwen3.8:27b` (Ollama):** ใช้สำหรับ **Production (`PLIM` และ `OT_Asset_Inventory`)** ตามเดิม เพื่อรักษาความแม่นยำของ Machine Photo Vision (`zoom+OCR` 88% vs 79%, `machine_name` 78% vs 33%) และไม่ให้ VRAM ชนกับ `llama-server`
- **`Qwen4-35B-A3B` (`llama.cpp` + LoRA v3.2 + MTP + Vision):** เหมาะสำหรับงานทั่วไปประจำวัน แชตภาษาไทย ถามเร็ว SQL อ่านภาพ และงานโค้ดที่ต้องการความเร็วสูง (**83.5 – 124.7 tok/s**, Context 256K)
- **`Qwen3.8-Flash-Next` (`llama.cpp` `UD-IQ3_XXS`, 125B MoE):** เหมาะสำหรับงานเขียนโค้ดซับซ้อน รีแฟกเตอร์ข้ามไฟล์ และแก้บั๊กยาก (**22.4 – 34.1 tok/s**, Context 64K, ใช้ GPU ~28.4 GB + RAM ~17 GB) — *หมายเหตุ: ก่อนเปิดใช้งาน `llama-server` ควรเช็ก `nvidia-smi` ให้แน่ใจว่าไม่มีงานกลางคืนของ PLIM Machine Vision กำลังถือ VRAM อยู่*

---

## 8. การเรียกใช้ Qwen เป็น Sub-Agent จาก Antigravity และ VS Code Agents

ติดตั้งช่องทางเชื่อมต่อมาตรฐาน **MCP (`qwen-coder`)**, **Skills**, **VS Code Custom Agent** และ **CLI** ไว้พร้อมใช้งานแล้ว:

### 8.1 ไฟล์ระบบ Sub-Agent
- [qwen_agent.py](file:///C:/Qwen/agents/qwen_agent.py) — Headless coding worker (มี tools: `Read`, `Write`, `Edit`, `ListFiles`, `Grep`, `RunCommand`, `done` พร้อมระบบล็อกขอบเขต `workspace_dir` / `allowed_files` และ auto-start/switch server)
- [qwen_mcp.py](file:///C:/Qwen/agents/qwen_mcp.py) — Zero-dependency MCP stdio server เปิด 3 tools: `qwen_status`, `qwen_ask`, `qwen_code_task`
- [qwen-agent.cmd](file:///C:/Users/g.ata-ma-wd2633/.local/bin/qwen-agent.cmd) — คำสั่งเรียกใช้จากเทอร์มินัลโดยตรง

### 8.2 การตั้งค่าในแต่ละแพลตฟอร์ม
- **Antigravity:**
  - MCP Config: [mcp_config.json](file:///C:/Users/g.ata-ma-wd2633/.gemini/config/mcp_config.json) (`qwen-coder`)
  - Skill: [SKILL.md](file:///C:/Users/g.ata-ma-wd2633/.gemini/config/skills/qwen-coder/SKILL.md)
- **VS Code Agents / GitHub Copilot:**
  - VS Code MCP: [mcp.json](file:///C:/Users/g.ata-ma-wd2633/AppData/Roaming/Code/User/mcp.json) (`qwen-coder`)
  - VS Code Language Models (`Local llama.cpp`): [chatLanguageModels.json](file:///C:/Users/g.ata-ma-wd2633/AppData/Roaming/Code/User/chatLanguageModels.json) (`Qwen4 35B-A3B` 256K + `Qwen3.8-Flash-Next` 64K)
  - VS Code / Copilot Custom Agent: [qwen-coder.agent.md](file:///C:/Users/g.ata-ma-wd2633/.copilot/agents/qwen-coder.agent.md)
  - Copilot CLI MCP & Skill: [mcp-config.json](file:///C:/Users/g.ata-ma-wd2633/.copilot/mcp-config.json) และ [SKILL.md](file:///C:/Users/g.ata-ma-wd2633/.copilot/skills/qwen-coder/SKILL.md)

### 8.3 ตัวอย่างคำสั่ง CLI (ใช้ได้ทุกเทอร์มินัล / Sub-Agent)
```powershell
# ตรวจสถานะ server, โมเดลที่โหลดไว้ และ VRAM
qwen-agent.cmd status

# สั่งเขียน/แก้โค้ดด้วย Qwen4 (เร็ว 85-135 t/s) หรือ Qwen3.8-Flash-Next (เก่งโค้ดระดับโปร)
qwen-agent.cmd task --profile qwen4 --cwd "C:\path\to\project" --allowed-files src\util.py tests\test_util.py --validate "pytest" -p "เพิ่มฟังก์ชัน..."
qwen-agent.cmd task --profile qwen3.8-flash-next --cwd "C:\path\to\project" --validate "pytest" -p "แก้บั๊กซับซ้อน..."

# ถามสั้นๆ หรือให้ร่างโค้ดโดยไม่แก้ไฟล์
qwen-agent.cmd ask --profile auto -p "เขียน unit test สำหรับฟังก์ชันนี้" --files C:\path\to\file.py
```

---

## 9. โมเดลเสริม: `Qwen3.8-Flash-Next` (`UD-IQ3_XXS`, เน้นเขียนโค้ดซับซ้อน)

- **โฟลเดอร์โมเดล:** `models\Qwen3.8-Flash-Next-GGUF\` (125B MoE / 6B active + 51B N-gram table, ~77.9 GiB ใน 4 shards + `mtp-Qwen3.8-Flash-Next-shared-Q8_0.gguf` 2.6 GiB)
- **สคริปต์ดาวน์โหลด:** [download-qwen38-flash-next.ps1](file:///C:/Qwen/download-qwen38-flash-next.ps1) (รองรับ resume อัตโนมัติด้วย `aria2c`)
- **เปิด Server / CLI แยก:** [run-qwen38-flash-next-server.ps1](file:///C:/Qwen/run-qwen38-flash-next-server.ps1) และ [run-qwen38-flash-next-cli.ps1](file:///C:/Qwen/run-qwen38-flash-next-cli.ps1)
- **ทรัพยากรและความเร็วจริง (`CtxSize=65536`, `-ctk q8_0 -ctv q8_0`, `-ngl auto --fit on --fit-target 3072`):**
  - **GPU VRAM:** **28,352 MiB / 32,760 MiB** (เหลือ ~3.8 GiB) + **System RAM:** ~16–18 GB (split GPU + CPU บน `--lazy-mode auto`)
  - **ความเร็ววัดจริง:** Prompt **54 – 285 tok/s** (มี LCP prompt caching), Generation **22.4 – 34.1 tok/s**
  - **ทดสอบ E2E MCP (`qwen_code_task`):** สร้าง `interval_ops.py` + `test_interval_ops.py` และรัน `unittest` ผ่าน **18/18 เคสใน 3 รอบ (`104.97s`)**
  - **หมายเหตุ `--fit` กับ `MTP shared-*`:** ห้ามส่ง `-ngl 999` คู่ `--fit on` (เพราะ `llama.cpp` จะ abort auto-fit และกิน VRAM เต็ม 32 GB); สคริปต์ตั้ง `-ngl auto` ให้แล้ว ส่วนไฟล์ `mtp-Qwen3.8-Flash-Next-shared-Q8_0.gguf` ต้องใช้กับ build `unslothai/llama.cpp` (ที่รองรับ `borrow_shared_tensor`) จึงปิด MTP เป็นค่าเริ่มต้นบน `b13002` และเปิดเฉพาะเมื่อส่ง `-EnableMtp`
- **การสลับใช้งานกับ Qwen4:** ไม่สามารถเปิดพร้อมกัน 2 โมเดลบน GPU 32 GB ได้ หากเรียก MCP หรือ CLI โดยระบุ `model_profile = "qwen3.8-flash-next"` (หรือ `--profile qwen3.8-flash-next`) ระบบจะสลับปิด/เปิด `llama-server` ให้อัตโนมัติ



