# คู่มือการใช้งาน `qwen-team` ฉบับจับมือทำ (ไม่เป็นโค้ดก็ทำตามได้)

> คู่มือนี้เขียนขึ้นเพื่อให้ทุกคน — **แม้จะเขียนโค้ดไม่เป็นเลยสักบรรทัด** — สามารถสั่งให้ AI ทำงานแก้โค้ด สร้างฟีเจอร์ ตรวจเทส และส่งงานแบบปลอดภัยบนเครื่องนี้ได้ด้วยตัวเอง

---

## 1. `qwen-team` คืออะไร? (อธิบายแบบเห็นภาพ)

ลองนึกภาพว่าในเครื่องคอมพิวเตอร์นี้มี **ทีมวิศวกร AI ส่วนตัว 4+1 คน** นั่งทำงานสลับกันบนการ์ดจอ NVIDIA RTX 5000 Ada (32 GB) ใบเดียว โดยคุณทำหน้าที่เป็น **หัวหน้างาน** แค่พิมพ์บอกว่าอยากได้อะไรเป็นภาษาไทยหรือภาษาอังกฤษ:

| ตำแหน่งในทีม | โมเดล AI ที่ทำหน้าที่ | ทำงานอะไรบ้าง |
| :--- | :--- | :--- |
| **1. คนวางแผน (Planner)** | `Qwen4-35B-A3B` | อ่านไฟล์ในโปรเจกต์ (อ่านอย่างเดียว ห้ามแก้) แล้ววางแผนว่าต้องแก้ไฟล์ไหนบ้าง |
| **2. คนลงมือเขียน (Coder)** | `Qwen3.8-Flash-Next` (125B) | ลงมือแก้/เขียนโค้ดเฉพาะไฟล์ที่คนวางแผนอนุญาต |
| **3. คนทดสอบ (Tester)** | `Qwen3.8-27B` *(สำรอง: Qwen4)* | รันชุดทดสอบเพื่อเช็กว่าโค้ดทำงานได้จริง ไม่แอบปิดเทส |
| **4. คนตรวจงาน (Reviewer)** | `Qwen4-35B-A3B` | ตรวจความเรียบร้อยของโค้ดก่อนส่งงาน |
| **5. ผู้เชี่ยวชาญพิเศษ (Codex CLI)** | Cloud Codex *(เรียกเฉพาะตอนจำเป็น)* | ถ้าทีมในเครื่องแก้ไม่ผ่านจริงๆ จะส่งต่อให้ตัวช่วยบนคลาวด์เข้ามาช่วยแก้อีก 1 รอบ แล้วให้ Reviewer ในเครื่องตรวจซ้ำ |

### ทำไมระบบนี้ถึงปลอดภัยสำหรับมือใหม่?
- **แยกโค้ดด้วย `git worktree` และรัน build/test แบบ Sandbox (รองรับทั้ง OS และ Linux Docker)**: ค่าเริ่มต้นใช้โหมด **`OS` (Windows Job Object)** แยก `HOME`/`TEMP`, ตัด credentials/tokens ของ host และจำกัดจำนวนโปรเซส/หน่วยความจำ หรือสลับเป็นโหมด **`Docker`** (Linux container แบบ `--network=none --read-only --cap-drop=ALL --pull=never`) ได้จากหน้าเว็บเมื่อต้องการการแยกสภาพแวดล้อมสูงสุด
- **ค่าเริ่มต้นปลอดภัย (Local-only + No PR)**: โดยค่าเริ่มต้นระบบจะรันเฉพาะ AI ในเครื่องและยังไม่ push หรือเปิด PR ขึ้น GitHub จนกว่าผู้ใช้จะติ๊กเปิด `Enable Cloud Codex` หรือ `Enable GitHub push / Draft PR` แยกกัน
- **ต้องมีหลักฐานว่ารันเทสต์จริงอย่างน้อย 1 เคสก่อนส่งงาน**: ระบบจะใช้คำสั่งทดสอบที่ repo กำหนดไว้ (`.qwen-team.json`, `package.json`, `pyproject.toml`, ฯลฯ) และตรวจสอบผลลัพธ์ว่ามีเคสทดสอบรันผ่านอย่างน้อย 1 เคส (ไม่นับ `exit 0` ที่รัน `0 tests`) มิฉะนั้นจะขึ้นสถานะ **`unverified`** และหยุดก่อนเผยแพร่เสมอ
- **มีตัวกันความลับหลุด**: ถ้าระบบตรวจเจอไฟล์ `.env`, รหัสผ่าน, หรือ API Key ในโค้ด จะหยุดส่งงานทันที
- **มีปุ่มเบรกฉุกเฉิน (`STOP`)**: กดหยุดได้ทุกเมื่อจากหน้าเว็บ

### ความต้องการของระบบ (Prerequisites)
- **Python ขั้นต่ำ**: **Python 3.10 ขึ้นไป** *(แนะนำ Python 3.11–3.14; Python 3.9 ไม่รองรับและจะบันทึกไฟล์ state ไม่ได้)*
- **Git** (รองรับ `git worktree`) และการ์ดจอ NVIDIA ที่มี VRAM ว่างเพียงพอ (หรือ `llama-swap` ที่พร้อมใช้งาน)
- **Docker Engine โหมด Linux containers *(เลือกใช้เมื่อสลับเป็นโหมด `Docker`)*:** ใช้ engine ที่ได้รับอนุญาตจากองค์กร เช่น Rancher Desktop (`dockerd (moby)`) และเตรียม image ในเครื่องให้พร้อมทำงานแบบ offline แล้วระบุใน `sandbox.docker_image` ของ `qwen-team-policy.json` (เช่น `mcr.microsoft.com/devcontainers/python:3.12`) ตัวรันจะไม่แอบดาวน์โหลด image ให้เอง และ `doctor` จะตรวจให้เมื่อเลือกโหมด `Docker`
- สำหรับ Go ระบบรันทดสอบแบบ JSON และปิดการใช้ผลจาก cache นับเฉพาะผลระดับ test case ที่รันและผ่านจริง ไม่ถือว่าบรรทัดสรุประดับแพ็กเกจเป็นเคสทดสอบ
- ผลเทสต์จากก่อนอัปเกรดไม่ใช้ปลดล็อกการเผยแพร่ งานเก่าที่ค้างก่อน push ให้เริ่ม run ใหม่
- ควรใช้ค่าเริ่มต้นที่แยก `git worktree` และไม่ใช้ `--no-worktree` กับงานจริง (หากใช้โหมด `Docker` คำสั่งทดสอบไม่ควรพึ่งเครื่องมือบน host หรือเครือข่ายระหว่างรัน)

---

## 2. เตรียมเครื่องก่อนเริ่มใช้งาน (ทำแค่ 2 คลิก!)

ก่อนสั่งงานครั้งแรกของวัน ให้ดับเบิลคลิกเปิด 2 ไฟล์นี้ (ทั้งคู่จะรันแบบ background และปิดหน้าต่างตัวเปิดให้อัตโนมัติเมื่อพร้อมใช้งาน):

### ขั้นตอน A: เช็กว่าไม่มีโปรแกรมอื่นแย่งการ์ดจอ (`PLIM Ollama`)
เครื่องนี้มีการ์ดจอ 1 ใบ ถ้ามีระบบ `PLIM` เปิดค้างอยู่ การ์ดจอจะเต็ม (~30 GB) ทำให้ `qwen-team` เริ่มไม่ได้
- **ถ้าไม่แน่ใจ**: เดี๋ยวขั้นตอนเปิดหน้าเว็บจะมีปุ่ม `Run Preflight Doctor` ช่วยเช็กให้ครับ
- **ถ้าเจอแจ้งเตือนว่าติด `PLIM` / VRAM ไม่พอ**: ให้เปิด PowerShell หรือ Command Prompt แล้ววาง 2 คำสั่งนี้ตามลำดับ:
  ```bat
  C:\Qwen\switch_qwen.cmd vscode
  C:\Qwen\stop-qwen.cmd --quiet
  ```

### ขั้นตอน B: เปิดตัวจัดการโมเดล AI (`start-llama-swap.cmd`)
1. เปิดโฟลเดอร์ `C:\Qwen`
2. ดับเบิลคลิกไฟล์ **`start-llama-swap.cmd`**
3. ระบบจะเปิด `llama-swap.exe` แบบ background (ไม่ต้องเปิดหน้าต่างดำค้างไว้) รอจนพอร์ต `8080` พร้อม แล้วเปิดหน้า `http://127.0.0.1:8080/ui/` ให้อัตโนมัติ (จุดข้างคำว่า `llama-swap` จะเป็นสีเขียว)

### ขั้นตอน C: เปิดหน้าเว็บควบคุม (`start-qwen-team-ui.cmd`)
1. ในโฟลเดอร์ `C:\Qwen` ดับเบิลคลิกไฟล์ **`start-qwen-team-ui.cmd`**
2. ระบบจะปิดตัวเก่าที่ค้างอยู่ (ถ้ามี) เปิดหน้าเว็บแบบ background และเปิดเบราว์เซอร์ไปที่ **`http://127.0.0.1:8088/`** ให้อัตโนมัติ (หน้า **qwen-team Local Control Panel** โทนขาวสะอาดตา ใช้งานได้เฉพาะบนเครื่องนี้)

> ⚠️ **ระวังเข้าผิดพอร์ต!**
> - หน้าสั่งงาน `qwen-team` คือ **`http://127.0.0.1:8088/`** (พอร์ต **8088**)
> - พอร์ต **`8080`** คือหลังบ้านของ `llama-swap` (ถ้าเข้า `http://127.0.0.1:8080` เฉยๆ จะขึ้น error `no model id could be identified` — ดูรายละเอียดในหัวข้อที่ 6)

---

## 3. วิธีสั่งงานผ่านหน้าเว็บ (วิธีที่ง่ายที่สุด!)

เมื่อเปิดหน้าเว็บ `http://127.0.0.1:8088/` ขึ้นมา จะเห็นหน้าจอแบ่งเป็น 4 ส่วนหลักๆ:

**Dashboard layout:** Start a task from the center composer. Search and inspect previous runs from the sidebar. Open **Settings** (gear) for the repository path, per-role models, sandbox, Preflight Doctor, and Cloud Codex/GitHub options. **Emergency STOP** stays at the top, outside Settings.

In **Settings → Context per model**, enter the requested token windows for the installed llama-swap profiles. **Save context** changes only the selected values in the launcher config after it validates the file; it does not restart llama-swap, change standalone launchers, or verify that the GPU can fit the values. The next llama-swap start reads the saved settings. If a model does not start or its measured slot is smaller, reduce the setting.

### ส่วนที่ 1: แถบด้านบน (ปุ่มเบรกฉุกเฉิน)
- ป้าย **`STOP: OFF`** (สีเขียว) = ระบบพร้อมทำงานปกติ
- ปุ่มสีแดง **`Emergency STOP`** = กดเมื่ออยากสั่งหยุด AI ทันที (AI จะหยุดเมื่อจบขั้นตอนย่อยที่กำลังทำอยู่)
- ปุ่มสีเทา **`Clear STOP`** = กดปลดเบรกเมื่อพร้อมให้ AI กลับมาทำงานใหม่

### ส่วนที่ 2: กล่อง `Runtime & GPU Status` (ดูสุขภาพเครื่องและสลับ Sandbox)
- แสดง VRAM, สถานะ `llama-swap`, การล็อก GPU และโหมด **Sandbox** ที่กำลังใช้งาน (`OS (Windows Job)` หรือ `Docker (<image>)`)
- ปุ่ม **`Sandbox: OS`** / **`Sandbox: Docker`**: กดสลับโหมด Sandbox ได้ทันทีจากหน้าเว็บ (ปุ่มสีน้ำเงินคือโหมดที่ใช้อยู่ และบันทึกลง `qwen-team-policy.json` ให้อัตโนมัติ)
  - **`OS` (ค่าเริ่มต้น)**: ใช้ Windows Job Object + แยก `HOME`/`TEMP` + ตัด credentials — รันได้กับทุกภาษาและใช้ `.venv` / `node_modules` บน Windows ได้ทันที
  - **`Docker`**: รันคำสั่งใน Linux container แบบตัดเน็ต 100% (`--network=none --read-only --cap-drop=ALL --pull=never`) — ต้องเปิด Docker Engine โหมด Linux เช่น Rancher Desktop (`dockerd (moby)`) และตั้งชื่อ image ที่มีอยู่บนเครื่องในช่อง **`Approved local Docker image`** แล้วกด **`Save Docker image`** (ระบบจะตรวจว่า image มีอยู่ในเครื่องจริงโดยไม่แอบ pull ให้เอง)
- กด **`Run Preflight Doctor`** ก่อนเริ่มงาน เพื่อตรวจ VRAM, โมเดล, Git และ Sandbox (ถ้าได้ `"ok": false` ให้ดู `errors` และแก้ก่อนเริ่มงาน)

### ส่วนที่ 3: กล่อง `Launch New Run` (ช่องสั่งงาน AI)

**Local Qwen models**: Pick a local model separately for Planner (also Triage), Coder, Tester, and Reviewer. Default keeps the existing routing and fallback. Explicit choices apply only to the new run, are retained on resume, and pause the run if the selected model cannot start instead of switching models silently. Changing a selection does not load a model or enable Cloud Codex.
กรอกแค่ 2 ช่องหลัก แล้วกดปุ่ม:
1. **`Repository Path`**: ใส่ที่อยู่โฟลเดอร์โปรเจกต์ที่ต้องการให้ AI แก้ (ต้องเป็นโฟลเดอร์ Git บนเครื่องนี้ เช่น `C:\Projects\my-app` — ห้ามใส่ path เครือข่าย `\\server\...`)
2. **`Task Prompt`**: พิมพ์คำสั่งงานที่อยากให้ทำ (ภาษาไทยหรืออังกฤษก็ได้)
3. **`Codex Model`** และ **`Codex Reasoning Effort`** *(ตั้งค่าเฉพาะตอนที่งานถูกส่งต่อให้ Codex ช่วยแก้)*:
   - **`Codex Model`**: เลือกได้จาก `Default (config.toml)` หรือโมเดลที่รองรับทั้ง 10 ตัว ได้แก่ `GPT-6.3 Astra`, `GPT-6.2 Astra`, `GPT-6.2 Sol`, `GPT-6.1 Terra`, `GPT-6.1 Sol`, `GPT-6 Astra`, `GPT-6 Sol`, `GPT-6 Luna`, `GPT-5.6 Luna`, `GPT-6.2 Sol Light`
   - **`Codex Reasoning Effort`**: เลือกระดับความละเอียดในการคิด (`Default (config.toml)`, `low`, `medium`, `high`, `xhigh`)
4. **ตัวเลือกเพิ่มเติม (ค่าเริ่มต้นคือ Local-only + No PR — ติ๊กเปิดเฉพาะที่ต้องการ)**:
   - ☐ **`Enable Cloud Codex`**: เปิดสิทธิ์ให้ส่งต่อให้ Cloud Codex ช่วยแก้เมื่อทีมในเครื่องแก้ไม่ผ่าน
   - ☐ **`Enable GitHub push / Draft PR`**: เปิดสิทธิ์ให้ `git push` และสร้าง Draft PR บน GitHub อัตโนมัติหลังผ่านเทสและคนตรวจงาน
5. กดปุ่มสีฟ้า **`Start Pipeline`** -> ระบบจะเริ่มทำงานเบื้องหลัง และแสดง `run_id` ขึ้นมา

### ส่วนที่ 4: ตาราง `Recent Runs` (ติดตามผลและดูงาน)
หน้าเว็บจะอัปเดตสถานะให้อัตโนมัติทุก 3 วินาที โดยสถานะที่พบบ่อยมีความหมายดังนี้:
- **`running`**: AI กำลังทำงานอยู่ (ดูได้ว่ากำลังอยู่ขั้นไหน เช่น `plan`, `code_attempt_1`, `test_attempt_1`, `review`)
- **`completed`** (สีเขียว): เสร็จสมบูรณ์! ผ่านทั้งเทสจริงและคนตรวจงานแล้ว
- **`unverified`** (สีเหลือง): ยังไม่ได้รันคำสั่งเทสจริง (`validation_command` ว่าง) ระบบจึงหยุดก่อนเผยแพร่จนกว่าจะมีผลเทสจริง
- **`held`** (สีเหลือง): AI ทำเสร็จบางส่วนแต่หยุดรอคนตรวจสอบ (เช่น แก้เกินโควต้า, แก้โค้ดเกิน 2,000 บรรทัด, หรือระบบกันความลับตรวจเจอข้อมูลสำคัญ)
- **`failed`** (สีแดง): งานล้มเหลวตั้งแต่ขั้นตรวจความพร้อม (Preflight) หรือเริ่มต้นทำงาน — แสดงเหตุผลในตารางและกด **`Inspect`** เพื่อดูรายละเอียด `doctor` ได้
- **`paused`** / **`stopped`** (สีเหลือง): งานหยุดชั่วคราว (เช่น กดปุ่ม STOP, เน็ตหลุดตอนส่ง PR, หรือเกินเวลา 45 นาที) — **กดปุ่ม `Resume` เพื่อทำต่อจากจุดเดิมได้เลย ไม่ต้องเริ่มใหม่!**

ปุ่มท้ายแถวของแต่ละงาน:
- **`Inspect`**: เปิดดูรายละเอียดทั้งหมดของงานนั้น (แผนงาน, ผลตรวจ, รายชื่อไฟล์ที่แก้, ลิงก์ Draft PR)
- **`Resume`**: สั่งให้ทำต่อจากจุดที่หยุดค้างไว้

---

## 4. เคล็ดลับเขียนคำสั่ง (`Task Prompt`) ให้ AI ทำได้ตรงใจ

ถึงจะเขียนโค้ดไม่เป็น แค่บอก **"ปัญหาคืออะไร / อยากได้ผลลัพธ์แบบไหน / อยู่แถวหน้าจอไหน"** AI ก็ทำงานได้แม่นยำขึ้นมากครับ

| แบบที่ควรเลี่ยง (กว้างเกินไป) | แบบที่แนะนำ (ชัดเจน ทำได้ตรงจุด) |
| :--- | :--- |
| "ช่วยแก้บั๊กหน้าเว็บให้หน่อย" | "ในหน้า Login เวลากดปุ่มเข้าสู่ระบบโดยไม่กรอกรหัสผ่าน ให้ขึ้นข้อความสีแดงว่า 'กรุณากรอกรหัสผ่าน' แทนที่จะค้าง" |
| "ทำให้เร็วขึ้นหน่อย" | "เพิ่มปุ่ม Export CSV ในตารางรายงานยอดขาย โดยให้มีคอลัมน์ วันที่, ชื่อสินค้า, และยอดรวม พร้อมเขียนเทสเช็กผลลัพธ์" |
| "เพิ่มฟีเจอร์ใหม่" | "แก้ฟังก์ชันคำนวณส่วนลดใน `src/pricing.py` ให้รองรับส่วนลดสูงสุดไม่เกิน 50% และรัน unit test ให้ผ่านทั้งหมด" |

---

## 5. วิธีใช้งานผ่าน Command Prompt (สำหรับคนอยากก๊อปปี้คำสั่งไปวาง)

ถ้าไม่อยากเปิดหน้าเว็บ หรืออยากสั่งงานหลายๆ ชิ้นข้ามคืน สามารถเปิด Command Prompt / PowerShell แล้วก๊อปปี้คำสั่งเหล่านี้ไปใช้ได้ทันที:

### 5.1 เช็กความพร้อมเครื่องก่อนสั่งงาน (`doctor`)
```bat
C:\Qwen\qwen-team.cmd doctor --cwd C:\path\to\your-repo
```
*(ค่าเริ่มต้นเป็น Local-only + No PR; เพิ่ม `--enable-codex` และ/หรือ `--enable-pr` หากต้องการเช็กความพร้อมของ Cloud Codex / GitHub)*

### 5.2 สั่งทำงาน 1 งาน (ค่าเริ่มต้น: Local-only + เก็บไว้ในเครื่อง ยังไม่ส่ง GitHub)
```bat
C:\Qwen\qwen-team.cmd run --cwd C:\path\to\your-repo -p "เพิ่มปุ่มล้างค่าในฟอร์มค้นหา พร้อมเขียนเทสให้ผ่าน"
```

### 5.3 สั่งทำงาน 1 งาน พร้อมเปิด Cloud Codex และสร้าง Draft PR บน GitHub อัตโนมัติ
```bat
C:\Qwen\qwen-team.cmd run --cwd C:\path\to\your-repo --enable-codex --enable-pr --codex-model gpt-6.3-astra --codex-reasoning high -p "แก้บั๊กวันที่แสดงผลผิดในหน้ารายงาน"
```
*(หากต้องการตั้งค่าโมเดล Codex เป็นค่าเริ่มต้นถาวรเฉพาะของ `qwen-team` ให้แก้ `codex_model` และ `codex_reasoning_effort` ใน `C:\Qwen\qwen-team-policy.json`)*

### 5.4 ดูสถานะรวมของเครื่องและงานล่าสุด (`status`)
```bat
C:\Qwen\qwen-team.cmd status
```

### 5.5 ทำต่อจากงานที่หยุดค้างไว้ (`resume`)
```bat
C:\Qwen\qwen-team.cmd resume --cwd C:\path\to\your-repo --run-id <ใส่-run-id-ที่นี่>
```

### 5.6 สั่งทำงานเป็นคิวหลายงานรวดเดียว เช่น รันข้ามคืน (`queue`)
1. สร้างไฟล์ข้อความชื่อ `tasks.jsonl` (1 บรรทัด = 1 งาน) แบบนี้:
   ```json
   {"task": "เพิ่มข้อความแจ้งเตือนเมื่อกรอกอีเมลผิดรูปแบบ", "no_pr": true}
   {"task": "เพิ่มปุ่มพิมพ์รายงาน PDF ในหน้าสรุปผล", "no_pr": true}
   ```
2. รันคำสั่ง:
   ```bat
   C:\Qwen\qwen-team.cmd queue tasks.jsonl --cwd C:\path\to\your-repo --no-pr
   ```
   เมื่อเสร็จทุกงาน ระบบจะสรุปผลรวมไว้ให้ในไฟล์ `.qwen-team\digest-<เวลา>.md`

### 5.7 เก็บกวาดห้องซ้อมและประวัติงานเก่า (`clean`)
ลบห้องซ้อม (`worktree`) และบันทึกงานที่เก่ากว่า 7 วัน (โดยยังเก็บ 10 งานล่าสุดไว้เสมอ และไม่ลบงานที่กำลังรันอยู่):
```bat
C:\Qwen\qwen-team.cmd clean --cwd C:\path\to\your-repo --older-than 7d --keep 10
```

---

## 6. คู่มือแก้ปัญหาที่พบบ่อย (Troubleshooting)

### ปัญหาที่ 0: เปิดเบราว์เซอร์แล้วขึ้น `Server unavailable: no model id could be identified` ที่ `127.0.0.1:8080`
- **สาเหตุ**:
  1. คุณเปิดผิดพอร์ต (`8080` คือพอร์ตหลังบ้านของ `llama-swap` ไม่ใช่หน้าเว็บสั่งงาน `qwen-team`)
  2. เบราว์เซอร์จำหน้าแชตเก่าของ `llama-server` ค้างไว้ แต่ `llama-swap` จะยังไม่โหลดโมเดลลงการ์ดจอจนกว่าจะมีคำสั่งระบุชื่อโมเดลเข้ามา จึงแจ้งว่า `no model id could be identified` (**ไม่ได้แปลว่าระบบพัง**)
- **วิธีแก้**:
  - **ถ้าต้องการสั่งงาน `qwen-team`**: ให้รัน `C:\Qwen\start-qwen-team-ui.cmd --open` แล้วเข้าที่ **`http://127.0.0.1:8088/`** (พอร์ต **8088**) แทน
  - **ถ้าต้องการดูหน้าจอสถานะของ `llama-swap`**: ให้เข้าที่ **`http://127.0.0.1:8080/ui/`** (ต้องมี `/ui/` ต่อท้าย)
  - **ถ้าต้องการเปิดหน้าแชตคุยกับโมเดลตัวเดียวแบบเดิม**: ให้ปิด `llama-swap` แล้วดับเบิลคลิก `C:\Qwen\start-qwen4.cmd` หรือ `C:\Qwen\start-qwen38-flash-next.cmd` จากนั้นรีเฟรชหน้า `http://127.0.0.1:8080/` (`Ctrl + F5`)

### ปัญหาที่ 1: ขึ้น `Insufficient effective free VRAM` (การ์ดจอเต็ม)
- **สาเหตุ**: มีโปรแกรมอื่นใช้การ์ดจออยู่ (ส่วนใหญ่มักเป็น `PLIM Ollama` ที่รันค้างไว้)
- **วิธีแก้**: รัน 2 คำสั่งนี้เพื่อปิด PLIM อย่างถูกวิธี แล้วค่อยเปิด `start-llama-swap.cmd` ใหม่:
  ```bat
  C:\Qwen\switch_qwen.cmd vscode
  C:\Qwen\stop-qwen.cmd --quiet
  ```
  *(หมายเหตุ: ห้ามกด End Task แค่ `ollama.exe` ใน Task Manager เพราะตัวคุมระบบ PLIM จะเปิดมันขึ้นมาใหม่ทันที)*

### ปัญหาที่ 2: ขึ้น `Workspace is not a git repository`
- **สาเหตุ**: โฟลเดอร์ที่ใส่ในช่อง `Repository Path` ยังไม่ได้เป็นโปรเจกต์ Git (เช่น ใส่ `C:\Qwen` ซึ่งไม่ใช่ Git repo)
- **วิธีแก้**: เปลี่ยนเป็นโฟลเดอร์โปรเจกต์ที่มีโฟลเดอร์ `.git` อยู่ข้างใน

### ปัญหาที่ 3: ขึ้น `GPU is locked by active qwen-team run` หรือหน้าเว็บขึ้น `HTTP 409 Conflict`
- **สาเหตุ**: มีงาน `qwen-team` อีกชิ้นกำลังใช้การ์ดจออยู่ ระบบจะไม่ยอมให้ 2 งานแย่งการ์ดจอพร้อมกัน
- **วิธีแก้**: รอให้งานปัจจุบันเสร็จก่อน หรือกดปุ่ม `Emergency STOP` บนหน้าเว็บเพื่อหยุดงานเก่า

### ปัญหาที่ 4: งานหยุดแล้วขึ้นสถานะ `held`
- **สาเหตุ**: ระบบความปลอดภัยช่วยเบรกไว้ให้คนดูก่อน เช่น:
  - AI แก้โค้ดเกิน 2,000 บรรทัด หรือลบไฟล์เกิน 5 ไฟล์ (Blast Radius Guard)
  - ตรวจพบข้อความคล้ายรหัสผ่าน/คีย์ลับในโค้ด (Secret Scan)
  - คนตรวจงาน (`Reviewer`) เห็นว่ายังไม่ควรส่งอัตโนมัติ
- **วิธีแก้**: กดปุ่ม **`Inspect`** ในหน้าเว็บ แล้วอ่านช่อง `hold_reason` เพื่อดูสาเหตุที่ชัดเจน (โค้ดที่ AI ทำไว้ยังเก็บอยู่ใน branch `qwen/<run-id>` ไม่หายไปไหน)

### ปัญหาที่ 5: อยากปิดระบบทั้งหมดเมื่อเลิกใช้งาน (คืนการ์ดจอ 100%)
ดับเบิลคลิก **`C:\Qwen\qwen-team-stop.cmd`** เพียงไฟล์เดียว ระบบจะปิดทั้งงาน `qwen-team`, หน้าเว็บ Dashboard, `llama-swap`, `llama-server`, ล้าง `.gpu.lock` และแสดงพื้นที่การ์ดจอ (VRAM) ที่คืนกลับมาทันทีครับ

---

## 7. สรุปไฟล์สำคัญใน `C:\Qwen` (เผื่อหาไม่เจอ)

| ไฟล์ | หน้าที่ |
| :--- | :--- |
| `start-llama-swap.cmd` | เปิดเซิร์ฟเวอร์ AI หลัก (สลับโมเดลอัตโนมัติบนการ์ดจอ) |
| `start-qwen-team-ui.cmd` | เปิดหน้าเว็บควบคุม `http://127.0.0.1:8088/` (รันแบบ background + เปิดเบราว์เซอร์อัตโนมัติ) |
| `qwen-team-stop.cmd` | ปิดระบบ `qwen-team` ทั้งหมด (Pipeline + Web UI + `llama-swap` + `llama-server`) และคืนการ์ดจอ 100% |
| `stop-qwen.cmd` | ปิดเฉพาะเซิร์ฟเวอร์ AI (`llama-swap` / `llama-server`) |
| `qwen-team.cmd` | ตัวสั่งงานผ่าน Command Prompt (`doctor`, `run`, `status`, `resume`, `clean`, `queue`) |
| `llama-swap.yaml` | ไฟล์ตั้งค่าโมเดลทั้ง 3 ตัว (`Qwen4-35B-A3B`, `Qwen3.8-Flash-Next`, `Qwen3.8-27B`) |
| `qwen-team-policy.json` | ไฟล์ตั้งค่ากฎความปลอดภัย (คำสั่งที่อนุญาต/ห้าม, ลิมิตจำนวนรอบ, ตัวสแกนรหัสผ่าน) |
| `agents\qwen_team.py` | สมองหลักของระบบ `qwen-team` |
| `agents\qwen_team_ui.py` | โค้ดหน้าเว็บควบคุม |
| `agents\test_qwen_team.py` | ชุดทดสอบอัตโนมัติสำหรับตรวจเช็กระบบ |
