"""Head-to-head benchmark: Qwen3.8:27b (Ollama) vs Qwen4-35B-A3B (llama.cpp CUDA+MTP).

Part A: Text/JSON/Reasoning/SQL/OT-Asset OCR structuring (both models, identical prompts).
Part B: PLIM Machine Vision eval on the 11 human-labelled real factory photos (single & zoom+OCR)
        against Qwen4-35B-A3B using the exact same prompts, schema, OCR worker, and validation
        as backend/machine_vision.py, scored by tools/eval_machine_vision.py.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import subprocess
import sys
import time
from pathlib import Path

PLIM_ROOT = Path(r"C:\Users\Public\PLIM")
sys.path.insert(0, str(PLIM_ROOT))

import httpx  # noqa: E402
from pydantic import ValidationError  # noqa: E402
from backend import machine_vision as mv  # noqa: E402
from backend import machine_vision_zoom as zoom  # noqa: E402
from tools import eval_machine_vision as emv  # noqa: E402

WORK_DIR = Path(r"C:\Users\g.ata-ma-wd2633\.gemini\antigravity\scratch\qwen4-llamacpp")
EVAL_DIR = Path(r"C:\Users\g.ata-ma-wd2633\PLIM-data\machine_vision_eval")
IMAGE_ROOT = Path(r"C:\Users\g.ata-ma-wd2633\PLIM-data\machine_images")
OLLAMA_URL = "http://127.0.0.1:11434"
OCR_URL = "http://127.0.0.1:11437"
LLAMA_PORT = 18081
LLAMA_URL = f"http://127.0.0.1:{LLAMA_PORT}"

TEXT_TESTS = [
    {
        "id": "ot_ocr_json",
        "name": "OT Asset OCR -> Strict JSON (Anti-hallucination)",
        "system": (
            "You extract OT industrial asset fields from noisy OCR text into strict JSON ONLY. "
            "Return keys: brand, model, serial_number, mac_address, ip_address, voltage, os_or_firmware. "
            "If a field is NOT explicitly present in the OCR text, set it to null. NEVER guess or invent values."
        ),
        "prompt": (
            "OCR lines from nameplate & sticker:\n"
            "- SIEMENS SIMATIC S7-1500\n"
            "- CPU 1515-2 PN\n"
            "- 6ES7 515-2AM02-0AB0\n"
            "- S C-N5R81234\n"
            "- MAC ADD: 28-63-36-A1-B2-C3\n"
            "- IP: 10.64.22.18\n"
            "- 24V DC\n"
            "- AUTOLIV ASSET: ATA-AB-000142\n"
            "Return ONLY valid JSON."
        ),
        "checks": {
            "brand": "SIEMENS",
            "model_contains": "1515",
            "serial_contains": "N5R81234",
            "mac": "28-63-36-A1-B2-C3",
            "ip": "10.64.22.18",
            "voltage_contains": "24",
            "os_is_null": True,
        },
    },
    {
        "id": "plim_fa_tag",
        "name": "PLIM Fixed-Asset Auto-Tagging (Thai/EN Classification JSON)",
        "system": (
            "Classify an automotive factory fixed asset into JSON with keys: "
            "category (one of: Press, Welding, Vision_Inspection, Leak_Test, Conveyor, Robot, IT_Network, Other), "
            "confidence (0.0-1.0), reason_th (short Thai explanation <= 1 sentence). Return ONLY valid JSON."
        ),
        "prompt": (
            "Asset description: 'KEYENCE CV-X450F CAMERA CONTROLLER + RING LED FOR EMBLEM PRESENCE CHECK ST.25 LINE A-SAB4'\n"
            "Cost center: 4210-PE, Book value: 185,000 THB."
        ),
        "checks": {"category": "Vision_Inspection"},
    },
    {
        "id": "mssql_query",
        "name": "PLIM MSSQL Query Generation (T-SQL TOP / JOIN / Filter)",
        "system": "You are an MSSQL T-SQL expert. Return ONLY a single valid T-SQL query in a ```sql block, no extra text.",
        "prompt": (
            "Tables: dbo.t_rfq_draft(id, rfq_no, customer, status, active, created_at), "
            "dbo.t_rfq_item(id, draft_id, machine_code, unit_cost, qty).\n"
            "Write a T-SQL query returning the TOP 5 active drafts (active = 1, status NOT IN ('Deleted','Cancelled')) "
            "with the highest total cost SUM(unit_cost * qty), showing rfq_no, customer, item_count, total_cost."
        ),
        "checks": {"must_contain": ["TOP", "t_rfq_draft", "t_rfq_item", "SUM(", "GROUP BY", "ORDER BY"]},
    },
    {
        "id": "thai_reasoning",
        "name": "Thai Manufacturing Cycle Time & Bottleneck Math",
        "system": "ตอบเป็นภาษาไทยชัดเจน กระชับ แสดงตัวเลขคำนวณและคำตอบสุดท้าย",
        "prompt": (
            "สายการผลิตมี 3 สถานีทำงานเรียงกัน: ST10 ใช้เวลา 14 วินาที/ชิ้น, ST20 มี 2 เครื่องทำงานขนานกันเครื่องละ 26 วินาที/ชิ้น, "
            "ST30 ใช้เวลา 15 วินาที/ชิ้น ถ้าต้องผลิต 2,400 ชิ้นต่อกะ (เวลาทำงานสุทธิ 7.5 ชั่วโมง OEE 80%) "
            "1) สถานีใดคือคอขวด (Bottleneck) และ Cycle Time สุทธิของสายคือเท่าไร? "
            "2) ผลิตทันตามเป้า 2,400 ชิ้นต่อกะหรือไม่? (คำนวณจำนวนชิ้นที่ทำได้จริงต่อกะ)"
        ),
        "checks": {"bottleneck": "ST30", "ct": "15", "actual_pieces": "1440", "meet_target": "ไม่ทัน"},
    },
]


def get_vram_mib() -> tuple[int, int]:
    out = subprocess.check_output(
        ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
        text=True,
    ).strip().splitlines()[0]
    used, total = [int(x.strip()) for x in out.split(",")]
    return used, total


def extract_json_obj(text: str) -> dict | None:
    s = text.strip()
    if s.startswith("```"):
        lines = s.splitlines()
        s = "\n".join(lines[1:-1] if lines[-1].strip().startswith("```") else lines[1:]).strip()
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except Exception:
        start, end = s.find("{"), s.rfind("}")
        if start != -1 and end > start:
            try:
                obj = json.loads(s[start : end + 1])
                return obj if isinstance(obj, dict) else None
            except Exception:
                return None
    return None


def score_text_test(test: dict, answer: str) -> tuple[bool, str]:
    tid = test["id"]
    chk = test["checks"]
    if tid == "ot_ocr_json":
        obj = extract_json_obj(answer)
        if not obj:
            return False, "invalid JSON"
        errs = []
        if str(obj.get("brand", "")).upper() != chk["brand"]:
            errs.append(f"brand={obj.get('brand')}")
        if chk["model_contains"] not in str(obj.get("model", "")):
            errs.append(f"model={obj.get('model')}")
        if chk["serial_contains"] not in str(obj.get("serial_number", "")):
            errs.append(f"serial={obj.get('serial_number')}")
        if str(obj.get("mac_address", "")).upper() != chk["mac"]:
            errs.append(f"mac={obj.get('mac_address')}")
        if str(obj.get("ip_address", "")) != chk["ip"]:
            errs.append(f"ip={obj.get('ip_address')}")
        if chk["voltage_contains"] not in str(obj.get("voltage", "")):
            errs.append(f"voltage={obj.get('voltage')}")
        if obj.get("os_or_firmware") is not None:
            errs.append(f"hallucinated os_or_firmware={obj.get('os_or_firmware')}")
        return (len(errs) == 0), ("OK" if not errs else "; ".join(errs))
    if tid == "plim_fa_tag":
        obj = extract_json_obj(answer)
        if not obj:
            return False, "invalid JSON"
        ok = obj.get("category") == chk["category"] and bool(obj.get("reason_th"))
        return ok, f"category={obj.get('category')}, conf={obj.get('confidence')}"
    if tid == "mssql_query":
        up = answer.upper()
        missing = [k for k in chk["must_contain"] if k.upper() not in up]
        bad_limit = " LIMIT " in up
        if bad_limit:
            missing.append("used LIMIT instead of TOP")
        return (len(missing) == 0), ("OK (valid T-SQL)" if not missing else "; ".join(missing))
    if tid == "thai_reasoning":
        ok_bn = "ST30" in answer.upper()
        ok_15 = "15" in answer
        ok_1440 = ("1,440" in answer) or ("1440" in answer)
        ok_no = any(w in answer for w in ["ไม่ทัน", "ไม่เพียงพอ", "ไม่ครบ", "ต่ำกว่าเป้า", "ไม่ได้"])
        ok = ok_bn and ok_15 and ok_1440 and ok_no
        return ok, f"ST30={ok_bn}, 15s={ok_15}, 1440={ok_1440}, miss_target={ok_no}"
    return True, "OK"


def run_ollama_text_bench(model: str = "qwen3.8:27b") -> dict:
    results = []
    with httpx.Client(trust_env=False, timeout=180) as client:
        # Warmup & check VRAM
        client.post(
            f"{OLLAMA_URL}/api/chat",
            json={
                "model": model,
                "messages": [{"role": "user", "content": "hi"}],
                "stream": False,
                "think": False,
                "options": {"num_predict": 4, "num_ctx": 16384},
            },
        ).raise_for_status()
        vram_used, vram_total = get_vram_mib()
        for t in TEXT_TESTS:
            t0 = time.monotonic()
            r = client.post(
                f"{OLLAMA_URL}/api/chat",
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": t["system"]},
                        {"role": "user", "content": t["prompt"]},
                    ],
                    "stream": False,
                    "think": False,
                    "options": {"temperature": 0, "num_predict": 512, "num_ctx": 16384},
                },
            )
            r.raise_for_status()
            d = r.json()
            wall = time.monotonic() - t0
            ans = d["message"]["content"]
            ec = d.get("eval_count", 0)
            ed = d.get("eval_duration", 1) / 1e9
            pc = d.get("prompt_eval_count", 0)
            pd = d.get("prompt_eval_duration", 1) / 1e9
            ok, note = score_text_test(t, ans)
            results.append(
                {
                    "id": t["id"],
                    "ok": ok,
                    "note": note,
                    "wall_s": round(wall, 2),
                    "prompt_tps": round(pc / pd, 1) if pd > 0 else 0,
                    "gen_tps": round(ec / ed, 1) if ed > 0 else 0,
                    "gen_tok": ec,
                }
            )
        # Unload model cleanly so VRAM is free for llama.cpp
        client.post(
            f"{OLLAMA_URL}/api/generate",
            json={"model": model, "keep_alive": 0},
        )
    time.sleep(3)
    return {"model": model, "vram_mib": vram_used, "vram_total_mib": vram_total, "tests": results}


def run_llama_text_bench() -> dict:
    results = []
    with httpx.Client(trust_env=False, timeout=180) as client:
        vram_used, vram_total = get_vram_mib()
        for t in TEXT_TESTS:
            t0 = time.monotonic()
            r = client.post(
                f"{LLAMA_URL}/v1/chat/completions",
                json={
                    "model": "Qwen4-35B-A3B",
                    "messages": [
                        {"role": "system", "content": t["system"]},
                        {"role": "user", "content": t["prompt"]},
                    ],
                    "temperature": 0,
                    "max_tokens": 512,
                },
            )
            r.raise_for_status()
            d = r.json()
            wall = time.monotonic() - t0
            ans = d["choices"][0]["message"]["content"] or ""
            tm = d.get("timings") or {}
            ok, note = score_text_test(t, ans)
            results.append(
                {
                    "id": t["id"],
                    "ok": ok,
                    "note": note,
                    "wall_s": round(wall, 2),
                    "prompt_tps": round(tm.get("prompt_per_second", 0), 1),
                    "gen_tps": round(tm.get("predicted_per_second", 0), 1),
                    "gen_tok": tm.get("predicted_n", 0),
                }
            )
    return {"model": "Qwen4-35B-A3B-Q4_K_M+MTP", "vram_mib": vram_used, "vram_total_mib": vram_total, "tests": results}


class LlamaServerVision:
    """Drop-in equivalent of mv.OllamaVision calling llama-server /v1/chat/completions with JSON schema."""

    def __init__(self, client: httpx.AsyncClient, url: str, pipeline: str, ocr_url: str | None = None):
        self.client = client
        self.url = url.rstrip("/")
        self.pipeline = pipeline
        self.ocr_url = ocr_url if pipeline == "zoom" else None

    async def read_text(self, image: bytes, width: int, height: int) -> list[zoom.TextLine]:
        resp = await self.client.post(
            f"{self.ocr_url}/ocr/regions",
            content=image,
            timeout=mv.OCR_TIMEOUT,
            headers={"Content-Type": "application/octet-stream"},
        )
        if resp.status_code == 500:
            return []
        resp.raise_for_status()
        return zoom.parse_ocr(resp.json(), width, height)

    async def generate(self, prompt: str, image: bytes, schema: dict, max_tokens: int) -> str:
        mime = "image/png" if image[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
        b64 = base64.b64encode(image).decode("ascii")
        resp = await self.client.post(
            f"{self.url}/v1/chat/completions",
            json={
                "model": "Qwen4-35B-A3B",
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                        ],
                    }
                ],
                "temperature": 0,
                "max_tokens": max_tokens,
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "output", "strict": True, "schema": schema},
                },
            },
            timeout=mv.REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        d = resp.json()
        choice = d["choices"][0]
        raw = choice["message"].get("content") or ""
        if choice.get("finish_reason") != "stop":
            raise mv.RejectedOutput(f"Truncated ({choice.get('finish_reason')})", raw)
        if not raw.strip():
            raise mv.VisionError("Empty response")
        return raw

    async def transcribe(self, view: zoom.View) -> list[str]:
        prompt = zoom.TILE_PROMPT if view.kind == "tile" else zoom.TRANSCRIBE_PROMPT
        try:
            raw = await self.generate(prompt, view.data, zoom.TRANSCRIBE_SCHEMA, 1024 if view.kind == "tile" else 512)
            clear, unsure = zoom.parse_reading(raw)
        except (mv.VisionError, ValueError):
            return []
        return clear + [text for text in unsure if mv.confirmed_by_ocr(text, [line.text for line in view.lines])]

    async def analyze(self, image: bytes) -> tuple[mv.PhotoAnalysis, str]:
        if self.pipeline == "zoom":
            photo = await asyncio.to_thread(zoom.open_photo, image)
            lines = await self.read_text(image, photo.width, photo.height) if self.ocr_url else []
            whole, close_ups = await asyncio.to_thread(zoom.plan_views, photo, lines)
            readings = [(view, await self.transcribe(view)) for view in close_ups]
            prompt = mv.ZOOM_PROMPT + zoom.describe_readings(readings, photo.width, photo.height)
            image_sent = whole.data
            evidence = zoom.evidence(lines, readings)
        else:
            # Cap oversized original images to ~1792x2368 max matching Ollama's 4015-token cap so context stays bounded
            photo = await asyncio.to_thread(zoom.open_photo, image)
            prompt = mv.PROMPT
            image_sent = photo.data if hasattr(photo, "data") else image
            evidence = []
        raw = await self.generate(prompt, image_sent, mv.PhotoAnalysis.model_json_schema(), 4096)
        try:
            return mv.PhotoAnalysis.model_validate_json(raw, context={"evidence": evidence}), raw
        except ValidationError as exc:
            raise mv.RejectedOutput(mv.validation_message(exc), raw) from exc


async def run_qwen4_vision_eval(pipeline: str, out_path: Path) -> None:
    labels = [e for e in emv.load_labels(EVAL_DIR / "labels.json") if not e.get("todo")]
    if out_path.exists():
        out_path.unlink()
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
        vision = LlamaServerVision(client, LLAMA_URL, pipeline=pipeline, ocr_url=OCR_URL if pipeline == "zoom" else None)
        with out_path.open("w", encoding="utf-8") as out:
            for label in labels:
                t0 = time.monotonic()
                rec = {"photo": label["photo"], "pipeline": pipeline, "ocr": pipeline == "zoom", "model": "Qwen4-35B-A3B-Q4_K_M"}
                try:
                    img_bytes = emv.read_photo(IMAGE_ROOT, label["photo"])
                    res, _raw = await vision.analyze(img_bytes)
                    rec.update(ok=True, analysis=res.model_dump())
                except Exception as exc:
                    rec.update(ok=False, error=f"{type(exc).__name__}: {exc}")
                rec["secs"] = round(time.monotonic() - t0, 1)
                out.write(json.dumps(rec, ensure_ascii=False) + "\n")
                out.flush()
                print(f"[Qwen4 {pipeline}] {label['photo']}: {'ok' if rec['ok'] else rec['error'][:100]} ({rec['secs']}s)", flush=True)


def start_llama_server() -> subprocess.Popen:
    model_dir = WORK_DIR / "models" / "Qwen4-35B-A3B-GGUF"
    args = [
        str(WORK_DIR / "bin" / "llama-server.exe"),
        "-m", str(model_dir / "Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf"),
        "--mmproj", str(model_dir / "mmproj-Qwen4-35B-A3B-Q8_0.gguf"),
        "--spec-type", "draft-mtp",
        "--spec-draft-model", str(model_dir / "mtp-Qwen4-35B-A3B-Q8_0.gguf"),
        "--alias", "Qwen4-35B-A3B",
        "--host", "127.0.0.1",
        "--port", str(LLAMA_PORT),
        "-c", "16384",
        "-ngl", "999",
        "--lazy-mode", "auto",
        "--fit", "on",
        "--flash-attn", "on",
        "--jinja",
        "--reasoning", "off",
    ]
    out_log = (WORK_DIR / "bench-server.out.log").open("w", encoding="utf-8")
    err_log = (WORK_DIR / "bench-server.err.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(args, stdout=out_log, stderr=err_log)
    with httpx.Client(trust_env=False, timeout=2) as client:
        for _ in range(90):
            if proc.poll() is not None:
                raise RuntimeError(f"llama-server exited early ({proc.returncode})")
            try:
                if client.get(f"{LLAMA_URL}/health").json().get("status") == "ok":
                    return proc
            except Exception:
                pass
            time.sleep(1)
    proc.terminate()
    raise TimeoutError("Timed out waiting for llama-server /health")


def main() -> int:
    print("=== PART A1: Qwen3.8:27b (Ollama) Text/JSON/SQL/Thai Benchmark ===", flush=True)
    q38 = run_ollama_text_bench("qwen3.8:27b")
    print(json.dumps(q38, ensure_ascii=False, indent=2), flush=True)

    print("\n=== Starting Qwen4-35B-A3B llama-server (CUDA + MTP + mmproj, reasoning=off) ===", flush=True)
    proc = start_llama_server()
    try:
        print("=== PART A2: Qwen4-35B-A3B (llama.cpp) Text/JSON/SQL/Thai Benchmark ===", flush=True)
        q4 = run_llama_text_bench()
        print(json.dumps(q4, ensure_ascii=False, indent=2), flush=True)

        summary_path = WORK_DIR / "bench_text_summary.json"
        summary_path.write_text(json.dumps({"qwen3.8": q38, "qwen4": q4}, ensure_ascii=False, indent=2), encoding="utf-8")

        print("\n=== PART B1: Qwen4 Machine Vision Eval (single, 11 real photos) ===", flush=True)
        out_single = WORK_DIR / "qwen4-single.jsonl"
        asyncio.run(run_qwen4_vision_eval("single", out_single))

        print("\n=== PART B2: Qwen4 Machine Vision Eval (zoom+OCR, 11 real photos) ===", flush=True)
        out_zoom = WORK_DIR / "qwen4-zoom-ocr.jsonl"
        asyncio.run(run_qwen4_vision_eval("zoom", out_zoom))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()

    print("\n=== PART B SCORE COMPARISON (Official PLIM eval_machine_vision.py) ===", flush=True)
    subprocess.run(
        [
            sys.executable,
            str(PLIM_ROOT / "tools" / "eval_machine_vision.py"),
            "score",
            "--labels", str(EVAL_DIR / "labels.json"),
            str(EVAL_DIR / "run1-single.jsonl"),
            str(WORK_DIR / "qwen4-single.jsonl"),
            str(EVAL_DIR / "run3-zoom-ocr.jsonl"),
            str(WORK_DIR / "qwen4-zoom-ocr.jsonl"),
        ],
        check=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
