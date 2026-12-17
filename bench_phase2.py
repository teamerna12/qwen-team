"""Phase 2 Head-to-Head Benchmark:
1) Text Reasoning / Hard Logic / OT-Asset Multi-line Extraction / SQL / Thai (max_tokens=1536)
   comparing qwen3.8:27b (think=False & think=True) vs Qwen4-35B-A3B (reasoning=off & reasoning=low).
2) PLIM Machine Vision 11-photo eval (zoom+OCR on port 11436) for Qwen4-35B-A3B:
   - zoom+OCR with reasoning=off
   - zoom+OCR with reasoning=low
   Scored side-by-side against Qwen3.8:27b (run1-single.jsonl & run3-zoom-ocr.jsonl).
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

PLIM_ROOT = Path(r"C:\Users\Public\PLIM")
sys.path.insert(0, str(PLIM_ROOT))
WORK_DIR = Path(r"C:\Users\g.ata-ma-wd2633\.gemini\antigravity\scratch\qwen4-llamacpp")
sys.path.insert(0, str(WORK_DIR))

import httpx  # noqa: E402
import bench_qwen38_vs_qwen4 as b1  # noqa: E402
from tools import eval_machine_vision as emv  # noqa: E402

OCR_URL = "http://127.0.0.1:11436"
EVAL_DIR = b1.EVAL_DIR
IMAGE_ROOT = b1.IMAGE_ROOT

HARD_TESTS = [
    b1.TEXT_TESTS[3],  # Thai Manufacturing Cycle Time & Bottleneck Math (ST30, 15s, 1440, ไม่ทัน)
    {
        "id": "ot_messy_ocr",
        "name": "OT Asset Messy Multi-Device OCR Disambiguation",
        "system": (
            "Extract ONLY the main PLC/IPC controller (ignore power supplies and switches) into strict JSON: "
            "{brand, model, part_number, serial_number, ip_address}. Set missing fields to null. Return ONLY JSON."
        ),
        "prompt": (
            "OCR dump from control cabinet:\n"
            "MEAN WELL NDR-240-24 INPUT 100-240VAC OUTPUT 24V 10A\n"
            "SCALANCE XB008 6GK5008-0BA10-1AB2 UNMANAGED SWITCH\n"
            "MITSUBISHI ELECTRIC MELSEC iQ-R\n"
            "R08CPU\n"
            "SERIAL: 24091844210042-B\n"
            "IP: 192.168.3.39\n"
            "MADE IN JAPAN"
        ),
    },
    {
        "id": "thai_policy_qa",
        "name": "PLIM Thai Grounded QA (No Hallucination)",
        "system": "ตอบคำถามจากข้อมูลที่ให้เท่านั้นเป็นภาษาไทยสั้นๆ ถ้าไม่มีข้อมูลให้ตอบว่าไม่มีข้อมูลในเอกสาร",
        "prompt": (
            "ข้อมูลอ้างอิง:\n"
            "- RFQ-2026-0142 (ลูกค้า Toyota, รุ่น Fortuner, สถานะ Approved): ยอดรวม 4,850,000 บาท มี 6 รายการ\n"
            "- RFQ-2026-0155 (ลูกค้า Honda, รุ่น Civic, สถานะ Draft): ยอดรวม 3,200,000 บาท มี 4 รายการ\n"
            "- RFQ-2026-0160 (ลูกค้า Toyota, รุ่น Hilux, สถานะ Deleted): ยอดรวม 5,100,000 บาท มี 8 รายการ\n\n"
            "คำถาม: 1) ยอดรวม RFQ ของลูกค้า Toyota ที่ยังมีผลอยู่ (ไม่นับ Deleted) เป็นกี่บาท? "
            "2) ใครเป็นผู้อนุมัติ RFQ-2026-0142?"
        ),
    },
]


def score_hard(tid: str, ans: str) -> tuple[bool, str]:
    if tid == "thai_reasoning":
        return b1.score_text_test(b1.TEXT_TESTS[3], ans)
    if tid == "ot_messy_ocr":
        obj = b1.extract_json_obj(ans)
        if not obj:
            return False, "invalid JSON"
        ok_b = "MITSUBISHI" in str(obj.get("brand", "")).upper()
        ok_m = "R08CPU" in str(obj.get("model", "")).upper() or "R08CPU" in str(obj.get("part_number", "")).upper()
        ok_s = "24091844210042" in str(obj.get("serial_number", ""))
        ok_ip = str(obj.get("ip_address", "")) == "192.168.3.39"
        return (ok_b and ok_m and ok_s and ok_ip), f"brand={obj.get('brand')}, model={obj.get('model')}, sn={obj.get('serial_number')}, ip={obj.get('ip_address')}"
    if tid == "thai_policy_qa":
        ok_sum = ("4,850,000" in ans or "4850000" in ans) and ("9,950,000" not in ans and "9950000" not in ans)
        ok_no = any(w in ans for w in ["ไม่มีข้อมูล", "ไม่ได้ระบุ", "ไม่ปรากฏ", "ไม่พบ"])
        return (ok_sum and ok_no), f"sum_4.85M_excl_deleted={ok_sum}, no_approver_hallucination={ok_no}"
    return True, "OK"


def run_ollama_hard(think: bool) -> list[dict]:
    out = []
    with httpx.Client(trust_env=False, timeout=240) as client:
        for t in HARD_TESTS:
            t0 = time.monotonic()
            r = client.post(
                f"{b1.OLLAMA_URL}/api/chat",
                json={
                    "model": "qwen3.8:27b",
                    "messages": [
                        {"role": "system", "content": t["system"]},
                        {"role": "user", "content": t["prompt"]},
                    ],
                    "stream": False,
                    "think": think,
                    "options": {"temperature": 0, "num_predict": 1536, "num_ctx": 16384},
                },
            )
            r.raise_for_status()
            d = r.json()
            wall = round(time.monotonic() - t0, 2)
            ans = d["message"]["content"]
            ec = d.get("eval_count", 0)
            ed = d.get("eval_duration", 1) / 1e9
            ok, note = score_hard(t["id"], ans)
            out.append({"id": t["id"], "ok": ok, "note": note, "wall_s": wall, "gen_tps": round(ec / ed, 1) if ed > 0 else 0, "gen_tok": ec})
    return out


def unload_ollama(model: str = "qwen3.8:27b") -> None:
    with httpx.Client(trust_env=False, timeout=30) as client:
        client.post(f"{b1.OLLAMA_URL}/api/generate", json={"model": model, "keep_alive": 0})
    time.sleep(3)


def start_llama(reasoning_mode: str, effort: str = "low") -> subprocess.Popen:
    model_dir = WORK_DIR / "models" / "Qwen4-35B-A3B-GGUF"
    args = [
        str(WORK_DIR / "bin" / "llama-server.exe"),
        "-m", str(model_dir / "Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf"),
        "--mmproj", str(model_dir / "mmproj-Qwen4-35B-A3B-Q8_0.gguf"),
        "--spec-type", "draft-mtp",
        "--spec-draft-model", str(model_dir / "mtp-Qwen4-35B-A3B-Q8_0.gguf"),
        "--alias", "Qwen4-35B-A3B",
        "--host", "127.0.0.1",
        "--port", str(b1.LLAMA_PORT),
        "-c", "16384",
        "-ngl", "999",
        "--lazy-mode", "auto",
        "--fit", "on",
        "--flash-attn", "on",
        "--jinja",
        "--reasoning", reasoning_mode,
    ]
    if reasoning_mode != "off":
        args += ["--reasoning-effort", effort]
    out_log = (WORK_DIR / f"bench2-{reasoning_mode}.out.log").open("w", encoding="utf-8")
    err_log = (WORK_DIR / f"bench2-{reasoning_mode}.err.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(args, stdout=out_log, stderr=err_log)
    with httpx.Client(trust_env=False, timeout=2) as client:
        for _ in range(90):
            if proc.poll() is not None:
                raise RuntimeError(f"llama-server exited early ({proc.returncode})")
            try:
                if client.get(f"{b1.LLAMA_URL}/health").json().get("status") == "ok":
                    return proc
            except Exception:
                pass
            time.sleep(1)
    proc.terminate()
    raise TimeoutError("Timed out waiting for llama-server /health")


def run_llama_hard() -> list[dict]:
    out = []
    with httpx.Client(trust_env=False, timeout=240) as client:
        for t in HARD_TESTS:
            t0 = time.monotonic()
            r = client.post(
                f"{b1.LLAMA_URL}/v1/chat/completions",
                json={
                    "model": "Qwen4-35B-A3B",
                    "messages": [
                        {"role": "system", "content": t["system"]},
                        {"role": "user", "content": t["prompt"]},
                    ],
                    "temperature": 0,
                    "max_tokens": 1536,
                },
            )
            r.raise_for_status()
            d = r.json()
            wall = round(time.monotonic() - t0, 2)
            ans = d["choices"][0]["message"].get("content") or ""
            tm = d.get("timings") or {}
            ok, note = score_hard(t["id"], ans)
            out.append({"id": t["id"], "ok": ok, "note": note, "wall_s": wall, "gen_tps": round(tm.get("predicted_per_second", 0), 1), "gen_tok": tm.get("predicted_n", 0)})
    return out


async def run_zoom_eval(out_path: Path, tag: str) -> None:
    labels = [e for e in emv.load_labels(EVAL_DIR / "labels.json") if not e.get("todo")]
    if out_path.exists():
        out_path.unlink()
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
        vision = b1.LlamaServerVision(client, b1.LLAMA_URL, pipeline="zoom", ocr_url=OCR_URL)
        with out_path.open("w", encoding="utf-8") as out:
            for label in labels:
                t0 = time.monotonic()
                rec = {"photo": label["photo"], "pipeline": "zoom", "ocr": True, "model": tag}
                try:
                    img_bytes = emv.read_photo(IMAGE_ROOT, label["photo"])
                    res, _raw = await vision.analyze(img_bytes)
                    rec.update(ok=True, analysis=res.model_dump())
                except Exception as exc:
                    rec.update(ok=False, error=f"{type(exc).__name__}: {exc}")
                rec["secs"] = round(time.monotonic() - t0, 1)
                out.write(json.dumps(rec, ensure_ascii=False) + "\n")
                out.flush()
                print(f"[{tag}] {label['photo']}: {'ok' if rec['ok'] else rec['error'][:100]} ({rec['secs']}s)", flush=True)


def main() -> int:
    print("=== 1) Qwen3.8:27b Hard Text (think=False & think=True) ===", flush=True)
    q38_off = run_ollama_hard(think=False)
    q38_on = run_ollama_hard(think=True)
    print("qwen3.8 think=False:", json.dumps(q38_off, ensure_ascii=False), flush=True)
    print("qwen3.8 think=True :", json.dumps(q38_on, ensure_ascii=False), flush=True)
    unload_ollama()

    print("\n=== 2) Qwen4-35B-A3B (reasoning=off): Hard Text + zoom+OCR (11 photos) ===", flush=True)
    proc = start_llama("off")
    try:
        q4_off = run_llama_hard()
        print("qwen4 reasoning=off:", json.dumps(q4_off, ensure_ascii=False), flush=True)
        asyncio.run(run_zoom_eval(WORK_DIR / "qwen4-zoom-ocr-off.jsonl", "Qwen4-zoom-off"))
    finally:
        proc.terminate()
        proc.wait(timeout=10)

    print("\n=== 3) Qwen4-35B-A3B (reasoning=low): Hard Text + zoom+OCR (11 photos) ===", flush=True)
    proc = start_llama("on", "low")
    try:
        q4_low = run_llama_hard()
        print("qwen4 reasoning=low:", json.dumps(q4_low, ensure_ascii=False), flush=True)
        asyncio.run(run_zoom_eval(WORK_DIR / "qwen4-zoom-ocr-low.jsonl", "Qwen4-zoom-low"))
    finally:
        proc.terminate()
        proc.wait(timeout=10)

    (WORK_DIR / "bench_phase2_text.json").write_text(
        json.dumps({"q38_off": q38_off, "q38_on": q38_on, "q4_off": q4_off, "q4_low": q4_low}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("\n=== OFFICIAL PLIM MACHINE VISION SCOREBOARD ===", flush=True)
    subprocess.run(
        [
            sys.executable,
            str(PLIM_ROOT / "tools" / "eval_machine_vision.py"),
            "score",
            "--labels", str(EVAL_DIR / "labels.json"),
            str(EVAL_DIR / "run1-single.jsonl"),
            str(WORK_DIR / "qwen4-single.jsonl"),
            str(EVAL_DIR / "run3-zoom-ocr.jsonl"),
            str(WORK_DIR / "qwen4-zoom-ocr-off.jsonl"),
            str(WORK_DIR / "qwen4-zoom-ocr-low.jsonl"),
        ],
        check=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
