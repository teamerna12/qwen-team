#!/usr/bin/env python3
"""
qwen_team_ui.py - Hardened local Web Dashboard for qwen-team (default: 127.0.0.1:8088).

Security controls:
  - Binds 127.0.0.1 by default (Windows Firewall is disabled on this host).
  - Generates a 32-byte random ui_token on startup (or uses --token).
  - Enforces Host header check on all requests, and Origin + Content-Type: application/json
    + X-Qwen-Token / Bearer auth (hmac.compare_digest) on all POST / DELETE requests.
  - Rejects UNC paths (\\... / //...) in all query and body parameters.
  - GET /api/status is strictly lightweight & read-only (5s-cached VRAM, never calls gh auth).
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qwen_agent  # noqa: E402
import qwen_project_dashboard  # noqa: E402
import qwen_job_queue  # noqa: E402
import qwen_team  # noqa: E402
import qwen_run_changes  # noqa: E402
import qwen_integrations  # noqa: E402
import qwen_local_search  # noqa: E402
import qwen_public_repo  # noqa: E402
import qwen_performance  # noqa: E402


LLAMA_SWAP_CONFIG = qwen_team.ROOT_DIR / "llama-swap.yaml"
MIN_MODEL_CONTEXT = 4096
MAX_MODEL_CONTEXT = 262144


def _context_slots(config: str) -> dict[str, tuple[int, int]]:
    """Locate the one context argument in each known model's folded command."""
    root = re.search(r"(?m)^models:[ \t]*(?:#[^\r\n]*)?\r?$", config)
    if not root:
        raise ValueError("Unsupported llama-swap format: expected a models section")
    rest = config[root.end():]
    next_root = re.search(r"(?m)^\w[\w-]*:", rest)
    models = rest[:next_root.start()] if next_root else rest
    stanzas = list(re.finditer(r'(?m)^  (?:"([^"\r\n]+)"|([A-Za-z0-9._-]+)):[ \t]*(?:#[^\r\n]*)?\r?$', models))
    slots = {}
    for profile, data in qwen_agent.MODEL_PROFILES.items():
        matches = [i for i, match in enumerate(stanzas) if (match.group(1) or match.group(2)) == data["alias"]]
        if len(matches) != 1:
            raise ValueError(f"Could not identify a unique config block for {data['alias']}")
        i = matches[0]
        block_start = stanzas[i].end()
        block_end = stanzas[i+1].start() if i+1 < len(stanzas) else len(models)
        block = models[block_start:block_end]
        command = re.search(r"(?m)^    cmd:[ \t]*>[+-]?[ \t]*\r?$", block)
        if not command:
            raise ValueError(f"Unsupported command format for {data['alias']}")
        body = block[command.end():]
        next_field = re.search(r"(?m)^    \S", body)
        if next_field:
            body = body[:next_field.start()]
        opts = re.findall(r"(?<!\S)(?:-c|--ctx-size)(?=[=\s])", body)
        values = list(re.finditer(r"(?m)^      (?:-c|--ctx-size)[ \t]+(\d+)[ \t]*(?:#[^\r\n]*)?\r?$", body))
        if len(opts) != 1 or len(values) != 1:
            raise ValueError(f"Expected one context setting on its own line for {data['alias']}")
        offset = root.end() + block_start + command.end()
        a, b = values[0].span(1)
        slots[profile] = (offset + a, offset + b)
    return slots


def _context_config(path: Path) -> tuple[bytes, dict[str, Any]]:
    raw = path.read_bytes()
    config = raw.decode("utf-8")
    slots = _context_slots(config)
    return raw, {
        "revision": hashlib.sha256(raw).hexdigest(),
        "values": {key: int(config[a:b]) for key, (a, b) in slots.items()},
    }


def _validate_swap_config(path: Path) -> None:
    binary = qwen_team.ROOT_DIR / "bin" / "llama-swap.exe"
    if not binary.is_file():
        raise OSError("llama-swap config validator is not installed")
    result = subprocess.run(
        [str(binary), "-config", str(path), "-validate"],
        cwd=path.parent,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        timeout=10, check=False,
    )
    if result.returncode != 0:
        raise ValueError("llama-swap rejected the new config; no changes were saved")


def _save_context_config(path: Path, original: bytes, overrides: Any) -> None:
    if not isinstance(overrides, dict) or not overrides or any(k not in qwen_agent.MODEL_PROFILES for k in overrides):
        raise ValueError("Select one or more known local Qwen models")
    for value in overrides.values():
        if type(value) is not int or not MIN_MODEL_CONTEXT <= value <= MAX_MODEL_CONTEXT:
            raise ValueError(f"Context must be a whole number from {MIN_MODEL_CONTEXT} to {MAX_MODEL_CONTEXT} tokens")
    updated = original.decode("utf-8")
    slots = _context_slots(updated)
    for key in sorted(overrides, key=lambda key: slots[key][0], reverse=True):
        a, b = slots[key]
        updated = updated[:a] + str(overrides[key]) + updated[b:]
    if updated.encode("utf-8") == original:
        return
    with tempfile.NamedTemporaryFile(mode="wb", prefix=".qwen-context-", suffix=".yaml", dir=path.parent, delete=False) as output:
        tmp = Path(output.name)
        output.write(updated.encode("utf-8"))
    try:
        _validate_swap_config(tmp)
        if path.read_bytes() != original:
            raise ValueError("The config changed while saving. Reopen Settings and try again.")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)



def _read_run_object(path: Path, limit: int = 2_000_000) -> dict[str, Any]:
    try:
        if path.resolve().parent != path.parent.resolve():
            return {}
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        result = json.loads(data) if len(data) <= limit else {}
        return result if isinstance(result, dict) else {}
    except (OSError, RuntimeError, ValueError):
        return {}


def _qa_reports(run_dir: Path, *, max_bytes: int = 2_000_000) -> list[dict[str, Any]]:
    def normalize(data: dict[str, Any], label: str, key: str, post_codex: bool = False) -> dict[str, Any]:
        evidence = data.get("test_evidence")
        if not isinstance(evidence, dict):
            evidence = {}
        def count(value: Any) -> int:
            return value if type(value) is int and value >= 0 else 0

        verified_count = count(data.get("tests_executed"))
        reported = data.get("verification_status")
        ok = data.get("validation_passed" if post_codex else "passed") is True
        status = "verified" if reported == "verified" and ok and verified_count > 0 else (
            "failed" if reported == "failed" else "unverified"
        )
        raw_output = str(data.get("validation_output" if post_codex else "error_output") or "")
        reason = str(evidence.get("reason") or "") if status == "unverified" else ""
        files = data.get("new_test_files")
        if not isinstance(files, list):
            files = []
        return {
            "key": key,
            "label": label,
            "status": status,
            "files": [file[:300] for file in files[:30] if isinstance(file, str)],
            "model": str(data.get("model") or "")[:150],
            "runner": str(evidence.get("runner_detected") or "")[:70],
            "verified_count": verified_count if status == "verified" else 0,
            "observed_count": count(evidence.get("tests_executed")),
            "reason": reason[:600],
            "output": raw_output[-1800:] if status != "verified" and raw_output != reason else "",
        }

    reports = []
    codex = _read_run_object(run_dir / "codex_result.json", max_bytes)
    if codex and "verification_status" in codex:
        reports.append(normalize(codex, "After Codex", "post-codex", post_codex=True))
    attempts = []
    for path in run_dir.glob("test_report_attempt_*.json"):
        match = re.fullmatch(r"test_report_attempt_([0-9]{1,8})\.json", path.name)
        if match:
            attempts.append((int(match.group(1)), path))
    for attempt, path in sorted(attempts, reverse=True)[:8]:
        report = _read_run_object(path, max_bytes)
        if report:
            reports.append(normalize(report, f"QA attempt {attempt}", f"qa-{attempt}"))
    return reports


def _audit_tail(path: Path) -> list[dict[str, Any]]:
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            offset = max(0, size - 128_000)
            stream.seek(offset)
            lines = stream.read(128_000).splitlines()
    except OSError:
        return []
    result = []
    for line in lines[1 if offset else 0:][-50:]:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            result.append(event)
    return result


def _search_recent_runs(recent_path: Path, query: str) -> list[dict[str, Any]]:
    """Search only recorded recent runs and bounded, local QA/plan artifacts."""
    terms = query.casefold().split()
    if not terms:
        return []
    try:
        with recent_path.open("rb") as stream:
            data = stream.read(512_001)
        runs = json.loads(data) if len(data) <= 512_000 else []
    except (OSError, ValueError):
        return []
    if not isinstance(runs, list):
        return []

    def matches(*fields: Any) -> bool:
        haystack = " ".join(str(field or "") for field in fields).casefold()
        return all(term in haystack for term in terms)

    def snippet(value: str) -> str:
        value = " ".join(value.split())
        folded = value.casefold()
        offsets = [folded.find(term) for term in terms if term in folded]
        start = max(0, min(offsets) - 30) if offsets else 0
        return ("…" if start else "") + value[start:start + 135] + (
            "…" if start + 135 < len(value) else ""
        )

    qa_hits: list[dict[str, Any]] = []
    run_hits: list[dict[str, Any]] = []
    for run in runs[:20]:
        if not isinstance(run, dict) or not isinstance(run.get("repo_dir"), str):
            continue
        try:
            rid = qwen_team.validate_run_id(str(run.get("run_id") or ""))
            repo = Path(run["repo_dir"])
            if not repo.is_absolute() or qwen_agent.is_unc_path(str(repo)):
                continue
            # A linked .qwen-team tree must not make search leave this workspace.
            repo = repo.resolve()
            if qwen_agent.is_unc_path(str(repo)):
                continue
            run_dir = (repo / ".qwen-team" / "runs" / rid).resolve()
            if not run_dir.is_relative_to(repo):
                continue
        except (OSError, RuntimeError, ValueError):
            continue
        metadata = [run.get(k) for k in ("task", "run_id", "branch", "stage", "status", "error")]
        plan = _read_run_object(run_dir / "plan.json", 256_000)
        files = plan.get("allowed_files", [])
        files = " ".join(f for f in files[:100] if isinstance(f, str)) if isinstance(files, list) else ""
        state = _read_run_object(run_dir / "state.json", 256_000)
        timeline = state.get("timeline")
        stages = " ".join(str(row.get("stage") or "") for row in timeline[-80:] if isinstance(row, dict)) if isinstance(timeline, list) else ""
        signal = []
        audit = run_dir / "audit.jsonl"
        try:
            events = _audit_tail(audit) if audit.resolve().parent == run_dir else []
        except (OSError, RuntimeError, ValueError):
            events = []
        for event in events:
            changes = event.get("files_changed")
            if isinstance(changes, list):
                signal.extend(x for x in changes[:30] if isinstance(x, str))
        changed = " ".join(dict.fromkeys(signal))
        for qa in _qa_reports(run_dir, max_bytes=256_000):
            qa_text = " ".join([qa["reason"], qa["output"], *qa["files"]])
            status = "passed" if qa["status"] == "verified" else qa["status"]
            if matches(*metadata[:5], qa["label"], status, qa["model"], qa["runner"], qa_text):
                if not matches(*metadata[:5]) or any(
                    term in f'{qa["label"]} {status} {qa_text}'.casefold() for term in terms
                ):
                    qa_hits.append({
                        "run": run, "qa": qa["key"], "label": f'{qa["label"]} · {status.capitalize()}',
                        "snippet": snippet(qa_text),
                    })
        if matches(*metadata, stages, changed, files):
            detail = str(run.get("error") or "")
            if not matches(*metadata, stages):
                detail = changed if matches(*metadata, stages, changed) else files
            run_hits.append({"run": run, "label": "", "snippet": snippet(detail)})
    return (qa_hits + run_hits)[:30]


DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>qwen-team Dashboard</title>
<style>
  :root { --bg:#fafafa; --side:#f4f4f4; --paper:#fff; --border:#e5e5e5; --text:#191919; --muted:#606060; --ink:#202020; --ok:#286443; --warn:#865d26; --err:#a8252a; --safety-height:48px; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:var(--text); font:14px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif; }
  [hidden] { display:none !important; }
  .topbar { position:sticky; z-index:20; top:0; height:var(--safety-height); display:grid; grid-template-columns:minmax(0,1fr) auto minmax(0,1fr); align-items:center; gap:6px; padding:4px 14px; background:var(--paper); border-bottom:1px solid var(--border); }
  .topbar-actions { justify-self:end; min-width:0; }
  .stop-controls { position:relative; }
  .stop-controls #stopBadge { position:absolute; right:calc(100% + 7px); top:50%; transform:translateY(-50%); white-space:nowrap; }
  .stop-controls #emergencyStopButton { white-space:nowrap; min-height:36px; }
  .stop-controls #clearStopButton { position:absolute; left:calc(100% + 7px); top:50%; transform:translateY(-50%); white-space:nowrap; }
  .app { display:grid; grid-template-columns:var(--left-width,250px) minmax(0,1fr); min-height:calc(100dvh - var(--safety-height)); }
  .app.sidebar-collapsed { grid-template-columns:minmax(0,1fr); }
  .rail { position:sticky; top:var(--safety-height); height:calc(100dvh - var(--safety-height)); min-width:0; background:var(--side); border-right:1px solid var(--border); }
  .rail-content { height:100%; overflow:auto; padding:18px 13px; }
  .rail .brand { justify-content:space-between; }
  .brand-name { display:flex; align-items:center; gap:10px; min-width:0; }
  .panel-close { display:inline-flex; align-items:center; justify-content:center; padding:6px; }
  .topbar-leading { display:flex; gap:7px; align-items:center; }
  .queue-panel { padding:12px 20px 18px; }
  .queue-panel .hint { margin:5px 0; }
  .queue-job { padding:7px 0; border-top:1px solid var(--border); overflow-wrap:anywhere; }
  .queue-job .row { margin-top:3px; gap:3px; }
  .queue-job button, .queue-control { padding:4px 6px; font-size:11px; }
  .queue-composer { display:flex; flex-wrap:wrap; justify-content:flex-end; gap:5px; }
  .pane-resize { position:absolute; z-index:1; top:0; bottom:0; width:10px; cursor:col-resize; touch-action:none; border-radius:3px; }
  .pane-resize::after { content:""; position:absolute; top:50%; left:50%; width:3px; height:38px; border-radius:4px; background:#aaa; transform:translate(-50%,-50%); }
  .pane-resize:hover, .pane-resize:focus-visible, .pane-resize.is-dragging { background:#ddd; }
  .pane-resize:focus-visible { outline-offset:-2px; }
  #resizeSidebar { right:0; }
  #resizeRunPanel { left:0; }
  body.resizing-panes { user-select:none; cursor:col-resize; }
  .brand { display:flex; align-items:center; gap:10px; padding:3px 8px 20px; font-size:16px; font-weight:720; letter-spacing:-.02em; }
  .brand-mark { display:grid; place-items:center; width:30px; height:30px; border:1px solid var(--border); border-radius:9px; background:var(--paper); font-size:15px; }
  .nav { display:grid; gap:3px; }
  button, input, textarea, select { font:inherit; color:inherit; }
  button { border:1px solid transparent; background:var(--ink); color:white; padding:8px 12px; border-radius:9px; font-weight:620; cursor:pointer; }
  button:hover { filter:brightness(.92); }
  button:disabled { opacity:.52; cursor:not-allowed; }
  button.secondary { background:var(--paper); color:var(--text); border-color:var(--border); }
  button.quiet { background:transparent; color:var(--text); }
  button.quiet:hover { background:#eaeaea; filter:none; }
  .nav button { display:flex; align-items:center; text-align:left; width:100%; gap:9px; }
  .nav svg, .icon { flex:none; width:17px; height:17px; }
  .history-head { padding:21px 8px 8px; font-weight:650; font-size:13px; }
  .search { position:relative; margin:0 4px 6px; }
  .search .icon { pointer-events:none; position:absolute; left:8px; top:10px; color:var(--muted); }
  .search input { padding:7px 8px 7px 32px; background:#fbfbfb; font-size:13px; }
  #searchDialog { width:min(770px,calc(100vw - 28px)); height:min(575px,calc(100dvh - 30px)); }
  #searchDialog[open] { display:grid; grid-template-rows:auto minmax(0,1fr) auto; overflow:hidden; }
  .palette-head { display:flex; align-items:center; min-height:64px; padding:10px 15px 10px 20px; border-bottom:1px solid #eeeeee; }
  .palette-head #runSearch { border:none; background:transparent; padding:6px 0; font-size:18px; }
  .palette-head #runSearch:focus-visible { outline:none; }
  .palette-head button { padding:4px 9px; color:var(--muted); font-size:20px; font-weight:450; }
  .palette-body { overflow:auto; padding:8px 9px 15px; }
  .palette-label { font-size:12px; color:var(--muted); font-weight:580; margin:7px 10px 5px; }
  #searchActionsSection { margin-top:12px; }
  .palette-list { display:grid; gap:2px; }
  .palette-row { width:100%; display:grid; grid-template-columns:17px minmax(0,1fr) auto; align-items:center; gap:9px; text-align:left; padding:7px 10px; font-weight:540; min-height:36px; }
  .palette-row .icon { width:15px; height:15px; color:var(--muted); }
  .palette-result-title { display:grid; min-width:0; gap:1px; }
  .palette-result-hint { display:block; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .palette-row[aria-current="true"], .palette-row:focus-visible { background:#ececec; }
  .palette-footer { display:flex; align-items:center; gap:14px; color:var(--muted); border-top:1px solid #eeeeee; padding:10px 16px; font-size:12px; }
  .palette-footer > :last-child { margin-left:auto; white-space:nowrap; }
  .palette-footer kbd { font:inherit; border:1px solid var(--border); border-radius:4px; background:#fafafa; padding:1px 4px; }
  @media (max-width:370px) { .palette-footer { gap:7px; padding-inline:9px; } }
  .nav { flex-wrap:wrap; }
  .history { display:grid; gap:3px; }
  .history button { width:100%; text-align:left; display:grid; gap:3px; min-width:0; padding:8px; }
  .history button[aria-current="true"] { background:#e8e8e8; }
  .history-title { overflow:hidden; white-space:nowrap; text-overflow:ellipsis; font-weight:580; }
  .history-meta, .empty, .hint { color:var(--muted); font-size:12px; }
  .empty { padding:7px 8px; margin:0; }
  .workspace { --inspector-span:min(var(--right-width,400px),max(280px,calc(100% - 340px))); min-width:0; }
  .detail-toggle { display:inline-flex; align-items:center; gap:6px; white-space:nowrap; }
  .detail-toggle[aria-expanded="true"] { background:#ededed; }
  .runtime-mini { display:flex; align-items:center; gap:7px; color:var(--muted); font-size:12px; }
  .dot { width:7px; height:7px; border-radius:100%; background:#888; }
  .dot.ok { background:#408263; }
  .dot.err { background:var(--err); }
  button.danger { color:var(--err); border-color:#ecd2d2; background:#fffafa; font-size:12px; }
  button.danger:hover { background:#ffecec; filter:none; }
  main { width:min(100% - 42px, 740px); margin:clamp(24px,8vh,78px) auto 30px; }
  .intro { text-align:center; margin-bottom:16px; }
  .eyebrow { color:var(--muted); font-size:11px; font-weight:690; letter-spacing:.13em; text-transform:uppercase; }
  h1 { margin:7px 0 4px; font-size:clamp(25px,4vw,35px); font-weight:650; letter-spacing:-.05em; line-height:1.16; }
  .intro p { margin:6px 0 0; color:var(--muted); }
  .details-open .intro h1 { font-size:clamp(24px,2.65vw,32px); }
  .inspector-scroll .run-section { margin-top:12px; }
  .composer { background:var(--paper); border:1px solid var(--border); border-radius:18px; padding:12px; box-shadow:0 2px 8px #11111109; }
  label { display:block; margin:8px 0 4px; color:var(--muted); font-size:12px; font-weight:570; }
  input:not([type=checkbox]), textarea, select { width:100%; min-width:0; background:var(--paper); border:1px solid #d8d8d8; border-radius:8px; padding:8px 10px; }
  input[type=checkbox] { width:auto; margin:0 5px 0 0; vertical-align:middle; }
  :focus-visible { outline:2px solid #5b6474; outline-offset:2px; }
  .composer textarea { resize:vertical; display:block; border:0; padding:5px 6px 1px; min-height:76px; }
  .composer textarea:focus-visible { outline:none; }
  .composer:focus-within { border-color:#9e9e9e; }
  .composer-bar { display:flex; justify-content:space-between; gap:10px; align-items:center; padding-top:6px; }
  .model-lineup { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,116px),1fr)); gap:6px; padding-top:8px; }
  button.model-chip { display:grid; align-content:start; gap:3px; min-width:0; padding:8px; text-align:left; background:#f6f6f6; border:1px solid var(--border); border-radius:9px; }
  button.model-chip:hover { background:#ededed; }
  .chip-backup { color:var(--muted); font-size:11px; overflow-wrap:anywhere; }
  .backup-label { font-size:11px; margin-top:7px; }
  .backup-select { font-size:12px; }
  .model-role { color:var(--muted); font-size:11px; font-weight:650; }
  .model-value { font-size:12px; font-weight:620; overflow-wrap:anywhere; }
  .model-chip[data-off] .model-value { color:var(--muted); }
  .chip { max-width:100%; display:flex; align-items:center; gap:5px; min-width:0; color:#454545; font-size:12px; font-weight:530; }
  .run { display:flex; align-items:center; gap:7px; white-space:nowrap; }
  .run .icon { width:14px; height:14px; }
  .row { display:flex; gap:8px; align-items:center; flex-wrap:wrap; margin-top:8px; }
  .launch-target { display:flex; flex-wrap:wrap; gap:4px; min-width:0; }
  .launch-target .chip { min-width:0; max-width:100%; text-align:left; overflow-wrap:anywhere; white-space:normal; }
  .mode { margin:10px 2px 0; text-align:center; }
  .message { margin:8px 2px 0; font-size:13px; min-height:18px; }
  .message:empty { min-height:0; margin:0; }
  .message.error { color:var(--err); }
  .pill { display:inline-block; padding:2px 8px; border-radius:100px; font-size:11px; font-weight:620; background:#eee; color:#474747; white-space:nowrap; }
  .pill.ok { background:#e9f4ed; color:var(--ok); }
  .pill.err { background:#f9e9e9; color:var(--err); }
  .pill.warn { background:#fff3e2; color:var(--warn); }
  .work-layout { display:grid; grid-template-columns:minmax(0,1fr); align-items:start; }
  .work-layout.details-open { grid-template-columns:minmax(0,1fr) var(--inspector-span); }
  .run-inspector { position:sticky; top:var(--safety-height); height:calc(100dvh - var(--safety-height)); min-width:0; display:grid; grid-template-rows:auto minmax(0,1fr); background:var(--paper); border-left:1px solid var(--border); }
  .inspector-bar { display:flex; align-items:center; justify-content:space-between; gap:10px; padding:10px 13px 10px 17px; border-bottom:1px solid var(--border); }
  .inspector-bar h2 { font-size:14px; }
  .inspector-scroll { min-width:0; overflow:auto; overscroll-behavior:contain; padding:14px 16px 22px; }
  #detailHeading { overflow-wrap:anywhere; }
  .inspector-scroll .hint { overflow-wrap:anywhere; }
  .run-detail-tabs { display:flex; flex-wrap:wrap; gap:4px; border-bottom:1px solid var(--border); margin:12px 0; }
  .run-detail-tabs button { padding:6px 9px; border-radius:7px 7px 0 0; }
  .run-detail-tabs [aria-selected="true"] { background:#ededed; border-bottom:2px solid var(--ink); }
  .changes-diff { max-height:38vh; white-space:pre; padding:5px 0; background:#fcfcfd; }
  .diff-line { display:inline-block; min-width:100%; padding:0 8px; border-left:3px solid transparent; }
  .diff-add { color:#14532d; background:#e9f7ed; border-color:#3b9056; }
  .diff-delete { color:#8d1c24; background:#fcecee; border-color:#c85159; }
  .diff-hunk { color:#274e71; background:#eaf2f9; border-color:#7698b7; }
  .diff-header { color:#414b57; background:#f0f2f4; font-weight:600; }
  .diff-legend { display:flex; flex-wrap:wrap; gap:8px; margin:5px 0 0; }
  .diff-legend span { padding:2px 7px; border-radius:4px; }
  .changes-review textarea { display:block; resize:vertical; min-height:58px; }
  .changes-review p { white-space:pre-wrap; overflow-wrap:anywhere; }
  @media (max-width:1050px) {
    .work-layout.details-open { grid-template-columns:minmax(0,1fr); }
    .run-inspector { position:fixed; z-index:5; inset:var(--safety-height) 0 0 auto; width:min(var(--right-width,400px),100%); height:calc(100dvh - var(--safety-height)); box-shadow:-12px 0 32px #1112; }
  }
  .detail-head, .settings-head { display:flex; align-items:center; justify-content:space-between; gap:12px; }
  h2 { margin:0; font-size:17px; letter-spacing:-.02em; }
  .run-section { margin:16px 0; }
  .run-section h3 { font-size:14px; margin:0 0 8px; }
  .run-timeline { display:grid; gap:4px; list-style:none; margin:0; padding:0; }
  .run-step { display:grid; grid-template-columns:minmax(0,1fr) auto; gap:3px 10px; align-items:start; padding:8px 10px; border-left:2px solid var(--border); background:#f8f8f8; border-radius:0 7px 7px 0; overflow-wrap:anywhere; }
  .run-step[aria-current] { border-left-color:#474747; background:#f0f0f0; }
  .run-step small { grid-column:1/-1; color:var(--muted); }
  .step-context { grid-column:1/-1; display:grid; gap:3px; margin-top:4px; }
  .step-context small { font-variant-numeric:tabular-nums; }
  .step-context progress { width:100%; height:5px; accent-color:#525252; }
  .step-context[data-over] progress { accent-color:#a33; }

  .step-status { text-align:right; }
  .qa-card { margin:6px 0; padding:8px 10px; border:1px solid var(--border); border-radius:8px; }
  .qa-card summary { cursor:pointer; white-space:normal; overflow-wrap:anywhere; }
  .qa-card p { margin:6px 0 0; white-space:pre-wrap; overflow-wrap:anywhere; }
  .qa-card pre { white-space:pre-wrap; overflow-wrap:anywhere; }
  #detailSummary { margin:6px 0 12px; white-space:pre-wrap; overflow-wrap:anywhere; }
  pre { padding:10px; background:#f7f7f7; border:1px solid var(--border); border-radius:8px; max-height:300px; overflow:auto; font-size:12px; }
  dialog { width:min(570px, calc(100vw - 24px)); max-height:min(88dvh,850px); padding:0; border:1px solid var(--border); border-radius:17px; background:var(--paper); color:var(--text); box-shadow:0 15px 70px #1112; }
  dialog::backdrop { background:#18181842; }
  .settings-head { position:sticky; top:0; z-index:1; background:var(--paper); padding:14px 20px; border-bottom:1px solid var(--border); }
  .settings-body { padding:5px 20px 16px; }
  .settings-group { padding:12px 0; border-bottom:1px solid var(--border); min-width:0; }
  .settings-group:last-child { border:0; }
  #performanceDialog { width:min(1000px, calc(100vw - 28px)); }
  #performanceDialog .settings-head { padding:6px 18px; }
  #performanceDialog .settings-head button { min-width:32px; min-height:32px; padding:4px; }
  .perf-body { padding:10px 18px 18px; }
  .perf-cards { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,205px),1fr)); gap:10px; }
  .perf-card { padding:10px; min-width:0; border:1px solid var(--border); border-radius:9px; }
  .perf-card h3 { font-size:13px; margin:0 0 4px; }
  .perf-card strong { font-size:16px; }
  .perf-card p { margin:4px 0 0; }
  .perf-card svg { display:block; width:100%; height:56px; margin-top:7px; background:#f8f8fb; border:1px solid var(--border); }
  .perf-gridlines { fill:none; stroke:#e3e3e8; stroke-width:1; }
  .perf-line { fill:none; stroke:#6450a3; stroke-width:1.5; vector-effect:non-scaling-stroke; }
  .perf-point { fill:#6450a3; }
  #projectDialog { width:min(780px, calc(100vw - 28px)); }
  .project-body { padding:12px 20px 20px; display:grid; gap:10px; }
  .project-picker { display:grid; grid-template-columns:minmax(0,1fr) auto; gap:8px; align-items:end; }
  .project-known { display:flex; flex-wrap:wrap; gap:5px; }
  .project-known button { max-width:100%; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .project-header { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:6px; }
  .project-header strong { overflow-wrap:anywhere; }
  .project-steps { list-style:none; display:grid; gap:6px; padding:0; margin:0; }
  .project-step { display:grid; grid-template-columns:minmax(0,1fr) auto; gap:4px 10px; align-items:center; padding:8px 10px; background:#f7f7f7; border:1px solid var(--border); border-radius:8px; }
  .project-step p { grid-column:1/-1; margin:0; overflow-wrap:anywhere; }
  .project-step[data-status="running"] { border-color:#666; }
  .project-chip { font-size:11px; }
  @media(max-width:460px) { .project-body { padding-inline:12px; } }
  #toolsDialog { width:min(760px, calc(100vw - 28px)); }
  .tools-content { padding:10px 18px 18px; }
  .tools-content form { padding:12px 0 14px; border-bottom:1px solid var(--border); }
  .tools-content h3 { font-size:14px; margin:6px 0; }
  .tools-content form h3 { margin-top:0; }
  .tools-entries { display:grid; gap:6px; margin-top:10px; }
  .tools-entry { border:1px solid var(--border); border-radius:8px; padding:8px 10px; }
  .tools-entry summary { cursor:pointer; font-weight:620; }
  .tools-entry .hint { margin:6px 0; }
  .lookup-output { margin:7px 0 0; white-space:pre-wrap; overflow-wrap:anywhere; }
  .tools-confirm { padding:4px 0 7px; }
  #settingsDialog { width:min(1000px, calc(100vw - 28px)); max-height:calc(100dvh - 24px); }
  .settings-layout { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1fr); gap:24px; }
  .settings-column { min-width:0; }
  .settings-column fieldset { min-width:0; }
  #contextSettings { margin:8px 0 0; padding:9px; border:1px solid var(--border); border-radius:8px; }
  #contextSettings summary { cursor:pointer; font-weight:620; }
  .context-fields { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; }
  @media (max-width:400px) { .context-fields { grid-template-columns:minmax(0,1fr); } }
  #sandboxForm .row input { flex:1 1 170px; width:auto; }
  #sandboxForm .row button { white-space:nowrap; }
  @media (max-width:730px) {
    .settings-layout { grid-template-columns:minmax(0,1fr); gap:0; }
    .settings-column:first-child { border-bottom:1px solid var(--border); }
  }
  .settings-group h3 { margin:0 0 5px; font-size:14px; }
  #statusBox { overflow-wrap:anywhere; }
  :is(button,input,textarea,select) { scroll-margin-top:70px; }
  .sr-only { position:absolute; width:1px; height:1px; overflow:hidden; clip-path:inset(50%); white-space:nowrap; }
  @media (max-width:700px) {
    .app { grid-template-columns:minmax(0,1fr); }
    .rail { position:static; height:auto; border-right:0; border-bottom:1px solid var(--border); }
    .rail-content { max-height:210px; padding:10px; }
    #resizeSidebar, #resizeRunPanel { display:none; }
    .brand { padding:0 6px 6px; }
    .nav { display:flex; }
    .nav button { width:auto; }
    .history-head { padding-top:7px; }
    .history { grid-template-columns:repeat(auto-fit,minmax(min(100%,170px),1fr)); }
    .topbar { padding-inline:8px; }
    .topbar-leading, .topbar-actions { gap:5px; }
    .topbar .detail-toggle { min-width:34px; justify-content:center; padding-inline:7px; }
    .topbar .detail-toggle .toolbar-label, .runtime-mini #runtimeMini {
      position:absolute; width:1px; height:1px; overflow:hidden; clip-path:inset(50%); white-space:nowrap;
    }
    main { margin:22px auto; width:calc(100% - 28px); }
  }
  @media (max-width:370px) {
    .topbar { gap:4px; padding-inline:5px; }
    .stop-controls #emergencyStopButton, .stop-controls #clearStopButton { padding-inline:5px; font-size:11px; }
    .stop-controls #stopBadge { font-size:9px; right:calc(100% + 4px); }
    .stop-controls #clearStopButton { left:calc(100% + 4px); }
  }
  @media (max-width:370px) { .composer-bar { align-items:stretch; flex-direction:column; } .run { justify-content:center; } }
</style>
</head>
<body>
<header class="topbar" aria-label="Workspace controls">
  <div class="topbar-leading">
        <button class="secondary detail-toggle" id="expandSidebar" aria-label="Sidebar" title="Sidebar" type="button" aria-controls="sidebar" aria-expanded="false" hidden>
          <svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="M9 5v14"/></svg><span class="toolbar-label">Sidebar</span>
        </button>
        <div class="runtime-mini" role="status"><span id="runtimeDot" class="dot" aria-hidden="true"></span><span id="runtimeMini">Checking runtime...</span></div>
      </div>
  <div class="stop-controls" role="group" aria-label="Emergency controls">
    <span id="stopBadge" class="pill ok" role="status">STOP: OFF</span>
  <button id="emergencyStopButton" type="button" class="danger" onclick="setStop(true)">Emergency STOP</button>
  <button id="clearStopButton" type="button" class="secondary" onclick="setStop(false)" hidden>Clear STOP</button>
  </div>
  <div class="topbar-actions"><button id="runPanelToggle" aria-label="Run details" title="Run details" type="button" class="secondary detail-toggle" aria-controls="runPanel" aria-expanded="false">
          <svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="M15 5v14"/></svg><span class="toolbar-label">Run details</span>
        </button></div>
</header>
<div class="app" id="appShell">
  <aside class="rail" id="sidebar" aria-label="Navigation and recent runs">
  <div class="rail-content">
    <div class="brand">
      <span class="brand-name"><span class="brand-mark" aria-hidden="true">Q</span>Qwen Team</span>
      <button class="quiet panel-close" id="collapseSidebar" type="button" aria-label="Collapse sidebar" title="Collapse sidebar">
        <svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="m16 7-5 5 5 5m-6-10-5 5 5 5"/></svg>
      </button>
    </div>
    <nav class="nav" aria-label="Actions">
      <button class="quiet" type="button" onclick="newTask()"><svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>New task</button>
      <button id="searchButton" class="quiet" type="button" onclick="openSearch()" aria-haspopup="dialog"><svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><circle cx="10.5" cy="10.5" r="5.5"/><path d="m15 15 5 5"/></svg>Search</button>
      <button id="settingsButton" class="quiet" type="button" onclick="openSettings()"><svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="M10 3h4l.5 3 2.4 1.4 2.8-1 2 3.5-2.3 2v2.7l2.3 2-2 3.5-2.8-1-2.4 1.4-.5 2.5h-4l-.5-2.5-2.4-1.4-2.8 1-2-3.5 2.3-2v-2.7l-2.3-2 2-3.5 2.8 1L9.5 6z" transform="translate(0 -1)"/><circle cx="12" cy="12" r="3"/></svg>Settings</button>
      <button id="projectsButton" class="quiet" type="button" onclick="openProjectDialog()" aria-haspopup="dialog"><svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M3 6h7l2 2h9v11H3z"/><path d="M7 13h10m-10 3h7"/></svg>Projects</button>
      <button id="toolsButton" class="quiet" type="button" onclick="openTools()" aria-haspopup="dialog"><svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 10h3v-3l-3.5 -3.5a6 6 0 0 1 8 8l6 6a2 2 0 0 1 -3 3l-6 -6a6 6 0 0 1 -8 -8l3.5 3.5"/></svg>Tools</button>
      <button id="queueButton" class="quiet" type="button" aria-haspopup="dialog" aria-controls="queueDialog"><svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M4 6h16M4 12h16M4 18h16"/></svg><span id="queueTitle">GPU queue</span></button>
      <button id="performanceButton" class="quiet" type="button" aria-haspopup="dialog" aria-controls="performanceDialog"><svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M3 19h18M4 14l5-5 4 4 6-7"/></svg>Performance</button>
    </nav>
    <div class="history-head" id="historyTitle">Recent runs</div>
    <div id="runsBody" class="history" aria-labelledby="historyTitle"><p class="empty">No runs yet</p></div>
  </div>
  <div class="pane-resize" id="resizeSidebar" role="separator" aria-label="Sidebar width" aria-controls="sidebar" aria-orientation="vertical" tabindex="0" title="Drag or use arrow keys to resize. Double-click to reset."></div>
  </aside>

  <div class="workspace">
    <div class="work-layout" id="workLayout">
    <main>
      <section class="intro" aria-labelledby="composerTitle">
        <div class="eyebrow">Local coding workspace</div>
        <h1 id="composerTitle">What should Qwen work on?</h1>
        <p>Describe a change, ask for a fix, or give the team a task.</p>
      </section>
      <form id="composer" class="composer">
        <label class="sr-only" for="taskInput">Task prompt</label>
        <textarea id="taskInput" rows="3" placeholder="Describe your task..." required></textarea>
        <div class="model-lineup" aria-label="Models for this run">
          <button type="button" class="quiet model-chip" id="plannerChip" onclick="openSettings('qwenPlanner')"><span class="model-role">Planner</span><span class="model-value">Default</span><small class="chip-backup" hidden></small></button>
          <button type="button" class="quiet model-chip" id="coderChip" onclick="openSettings('qwenCoder')"><span class="model-role">Coder</span><span class="model-value">Default</span><small class="chip-backup" hidden></small></button>
          <button type="button" class="quiet model-chip" id="testerChip" onclick="openSettings('qwenTester')"><span class="model-role">QA / Tester</span><span class="model-value">Test runner</span><small class="chip-backup" hidden></small></button>
          <button type="button" class="quiet model-chip" id="reviewerChip" onclick="openSettings('qwenReviewer')"><span class="model-role">Reviewer</span><span class="model-value">Default</span><small class="chip-backup" hidden></small></button>
          <button type="button" class="quiet model-chip" id="codexChip" onclick="openSettings('enableCodexChk')" data-off><span class="model-role">ChatGPT / Codex</span><span class="model-value">Off</span></button>
        </div>
        <div class="composer-bar">
          <div class="launch-target" aria-label="Run target">
            <button type="button" class="quiet chip" id="repoChip" onclick="openSettings('cwdInput')">Repository: C:\Qwen</button>
            <button type="button" class="quiet chip" id="sandboxChip" onclick="openSettings('btnSandboxOs')">Sandbox: checking...</button>
          </div>
          <div class="queue-composer">
          <button type="button" class="secondary" id="enqueueRun" title="Queue a local-only run without publishing">Enqueue</button>
          <button class="run" id="startRun" type="submit" aria-describedby="startAvailability" disabled>Start run <svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="m5 12 13 0m-5-5 5 5-5 5"/></svg></button>
          </div>
        </div>
      </form>
      <p id="startAvailability" class="message" role="status">Checking dashboard status...</p>
      <p id="modeSummary" class="hint mode">Local only &middot; No GitHub push or PR</p>
      <p id="launchMsg" class="message" role="status"></p>
    </main>
    <aside id="runPanel" class="run-inspector" aria-labelledby="runPanelTitle" hidden>
      <header class="inspector-bar">
        <h2 id="runPanelTitle">Run details</h2>
        <button id="collapseRunPanel" type="button" class="quiet" aria-label="Collapse run details" title="Collapse run details">
          <svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="m8 7 5 5-5 5m6-10 5 5-5 5"/></svg>
        </button>
      </header>
      <div id="runPanelScroll" class="inspector-scroll">
      <section id="detailCard" aria-labelledby="detailHeading" hidden>
        <h2 id="detailHeading" tabindex="-1">Run details</h2>
        <p id="detailSummary" class="hint"></p>
        <div class="row"><button id="resumeButton" class="secondary" type="button" hidden>Resume run</button></div>
        <p id="detailMessage" class="message" role="status"></p>
      </section>
        <div class="run-detail-tabs" role="tablist" aria-label="Run detail views">
          <button id="timelineTab" type="button" class="quiet" role="tab" aria-selected="true" aria-controls="timelineView">Timeline &amp; QA</button>
          <button id="changesTab" type="button" class="quiet" role="tab" aria-selected="false" aria-controls="changesView" tabindex="-1">Changes</button>
        </div>
        <div id="timelineView" role="tabpanel" aria-labelledby="timelineTab">
      <p id="runPanelEmpty" class="hint">Select a run from Recent runs to see its timeline and QA evidence.</p>
        <div id="timelineContent" hidden>
        <section class="run-section" aria-labelledby="timelineHeading">
          <h3 id="timelineHeading">Run timeline</h3>
          <p class="hint">Input context refreshes every 10 seconds.</p>
          <ol id="runTimeline" class="run-timeline"></ol>
        </section>
        <section class="run-section" aria-labelledby="qaHeading">
          <h3 id="qaHeading">QA evidence</h3>
          <div id="qaReports"></div>
        </section>
        <details><summary id="detailTitle">Technical details</summary><pre id="detailOut"></pre></details>
        </div>
        </div>
        <div id="changesView" role="tabpanel" aria-labelledby="changesTab" hidden>
          <p id="changesEmpty" class="hint">Select a run from Recent runs to see its changes.</p>
          <div id="changesContent" hidden>
          <div class="row"><button id="refreshChanges" class="secondary" type="button">Refresh changes</button></div>
          <p id="changesStatus" class="hint" role="status"></p>
          <p id="diffLegend" class="hint diff-legend" hidden><span class="diff-delete">− Removed</span><span class="diff-add">+ Added</span></p>
          <pre id="changesDiff" class="changes-diff" aria-label="Git diff" tabindex="0" hidden></pre>
          <div class="changes-review">
            <p id="lastLocalReview" class="hint" hidden></p>
            <p class="hint">Review decisions are local. Approving does not push changes or open a pull request.</p>
            <label for="localReviewNote">Review note (required when requesting changes)</label>
            <textarea id="localReviewNote" rows="2" maxlength="2000"></textarea>
            <div class="row">
              <button id="approveLocalChanges" class="secondary" type="button" disabled>Approve changes</button>
              <button id="requestLocalChanges" class="secondary" type="button" disabled>Request changes</button>
            </div>
            <div class="row">
              <button id="publishReviewedDraft" type="button" hidden>Publish reviewed draft</button>
            </div>
            <p id="localReviewMessage" class="message" role="status"></p>
          </div>
          </div>
        </div>
      </div>
      <div class="pane-resize" id="resizeRunPanel" role="separator" aria-label="Run details width" aria-controls="runPanel" aria-orientation="vertical" tabindex="0" title="Drag or use arrow keys to resize. Double-click to reset."></div>
    </aside>
    </div>
  </div>
</div>

<dialog id="searchDialog" aria-label="Search">
  <header class="palette-head">
    <label for="runSearch" class="sr-only">Search runs, QA evidence, files, and actions</label>
    <input id="runSearch" type="search" placeholder="Search runs, QA, files..." maxlength="200" aria-controls="searchResults searchActions" autocomplete="off" oninput="renderSearchResults(true)"/>
    <form method="dialog"><button class="quiet" aria-label="Close search" type="submit">&times;</button></form>
  </header>
  <div class="palette-body">
    <section aria-labelledby="searchRecentsTitle">
      <h2 id="searchRecentsTitle" class="palette-label">Recents</h2>
      <div id="searchResults" class="palette-list" aria-live="polite"></div>
    </section>
    <section id="searchActionsSection" aria-labelledby="searchActionsTitle">
      <h2 id="searchActionsTitle" class="palette-label">Actions</h2>
      <div id="searchActions" class="palette-list">
        <button type="button" class="quiet palette-row" data-palette-action="New task">
          <svg class="icon palette-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>
          <span>New</span>
        </button>
        <button type="button" class="quiet palette-row" data-palette-action="Settings">
          <svg class="icon palette-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="M10 3h4l.5 3 2.4 1.4 2.8-1 2 3.5-2.3 2v2.7l2.3 2-2 3.5-2.8-1-2.4 1.4-.5 2.5h-4l-.5-2.5-2.4-1.4-2.8 1-2-3.5 2.3-2v-2.7l-2.3-2 2-3.5 2.8 1L9.5 6z" transform="translate(0 -1)"/><circle cx="12" cy="12" r="3"/></svg>
          <span>Settings</span>
        </button>
      </div>
    </section>
  </div>
  <footer class="palette-footer" aria-label="Keyboard shortcuts">
    <span>Close <kbd>Esc</kbd></span><span>Navigate <kbd>&uarr;</kbd> <kbd>&darr;</kbd></span>
    <span>Open <kbd>&crarr;</kbd></span>
  </footer>
</dialog>

<dialog id="projectDialog" aria-labelledby="projectHeading">
  <div class="settings-head"><h2 id="projectHeading">Projects</h2><form method="dialog"><button class="quiet" aria-label="Close Projects">✕</button></form></div>
  <div class="project-body">
    <form id="projectLookup" class="project-picker">
      <div><label for="projectFolder">Project repository</label><input id="projectFolder" spellcheck="false" required placeholder="Local folder containing milestones.json"></div>
      <button class="secondary" type="submit">Open project</button>
    </form>
    <div id="projectKnown" class="project-known"></div>
    <div id="projectMsg" class="hint" role="status">Pick a recent project or enter its folder.</div>
    <section id="projectView" hidden aria-labelledby="projectName">
      <div class="project-header">
        <strong id="projectName"></strong>
        <span id="projectStatus" class="pill"></span>
        <label><input id="projectAutoResume" type="checkbox"/> Continue after Qwen Team restarts</label>
        <button id="projectStart" class="run" type="button">Start project</button>
      </div>
      <p id="projectSummary" class="hint"></p>
      <ol id="projectSteps" class="project-steps"></ol>
      <p class="hint">Local only. The next milestone starts from the last verified commit. Emergency STOP still applies.</p>
    </section>
  </div>
</dialog>

<dialog id="toolsDialog" aria-labelledby="toolsHeading">
  <header class="settings-head">
    <h2 id="toolsHeading">Tools and integrations</h2>
    <form method="dialog"><button type="submit" class="quiet" aria-label="Close tools">&times;</button></form>
  </header>
  <div class="tools-content">
    <form id="codeLookupForm">
      <h3>Local code search</h3>
      <p class="hint">Search tracked files in the current repository with Git. No request leaves this computer.</p>
      <p class="hint" id="codeLookupRepo"></p>
      <label for="codeLookupQuery">Find in code</label>
      <input id="codeLookupQuery" type="search" required maxlength="160" placeholder="Text in tracked files">
      <div class="row"><button type="submit" class="secondary">Search code</button></div>
      <p id="codeLookupStatus" class="message" role="status"></p>
      <pre id="codeLookupOutput" class="lookup-output" hidden></pre>
    </form>
    <section class="run-section" aria-labelledby="integrationsTitle">
      <h3 id="integrationsTitle">Manual integrations</h3>
      <p class="hint">These lookups are never run by an agent. No external request is sent until you choose it here and confirm.</p>
      <label for="toolFilter">Find a tool</label>
      <input id="toolFilter" type="search" placeholder="GitHub, issue, web..." maxlength="120" autocomplete="off">
      <div id="toolsEntries" class="tools-entries"></div>
    </section>
  </div>
</dialog>

<dialog id="queueDialog" aria-labelledby="queueHeading">
  <header class="settings-head">
    <h2 id="queueHeading">GPU queue</h2>
    <form method="dialog"><button type="submit" class="quiet" aria-label="Close GPU queue" autofocus>&times;</button></form>
  </header>
  <div class="queue-panel">
      <p class="hint">Local-only · No cloud, public search, or publishing.</p>
      <p id="queueState" class="hint">Loading queue…</p>
      <button id="queueControl" type="button" class="secondary queue-control" disabled>Resume queue</button>
      <p id="queueMessage" class="message" role="status"></p>
      <p id="queueEmpty" class="hint" hidden>No queued jobs.</p>
      <div id="queueList"></div>
  </div>
</dialog>

<dialog id="performanceDialog" aria-labelledby="performanceHeading">
  <header class="settings-head">
    <h2 id="performanceHeading">Performance</h2>
    <form method="dialog"><button type="submit" class="quiet" aria-label="Close performance" autofocus>&times;</button></form>
  </header>
  <div class="perf-body">
    <p class="hint" id="performanceStatus" role="status" hidden></p>
    <div class="perf-cards" id="performanceGrid"></div>
  </div>
</dialog>

<dialog id="settingsDialog" aria-labelledby="settingsHeading">
  <header class="settings-head"><h2 id="settingsHeading">Settings</h2><form method="dialog"><button class="secondary" aria-label="Close settings" type="submit">&times;</button></form></header>
  <div class="settings-body settings-layout">
    <div class="settings-column">
    <section class="settings-group">
      <h3>Workspace</h3>
      <label for="cwdInput">Repository path (local only)</label>
      <input id="cwdInput" value="C:\\Qwen" />
    </section>
    <section class="settings-group">
      <h3>Runtime &amp; sandbox</h3>
      <div id="statusBox" style="font-size:13px;color:var(--muted)">Loading...</div>
    <div class="row">
      <button class="secondary" onclick="runDoctor()">Run Preflight Doctor</button>
      <button id="btnSandboxOs" class="secondary" onclick="setSandboxRunner('os')">Sandbox: OS</button>
      <button id="btnSandboxDocker" class="secondary" onclick="setSandboxRunner('docker')">Sandbox: Docker</button>
    </div>
    <form id="sandboxForm">
      <label for="sandboxImage">Approved local Docker image</label>
      <div class="row">
        <input id="sandboxImage" type="text" placeholder="mcr.microsoft.com/devcontainers/python:3.12" required spellcheck="false" />
        <button id="btnSandboxSave" class="secondary" type="submit">Save Docker image</button>
      </div>
    </form>
    <div id="sandboxMsg" role="status" style="margin-top:6px;font-size:12px;color:var(--muted)"></div>
    <pre id="doctorOut" style="display:none;margin-top:10px"></pre>
    </section>
    </div>
    <div class="settings-column">
    <section class="settings-group" aria-label="Local Qwen models">
      <fieldset style="border:1px solid var(--border);border-radius:8px;margin:10px 0;padding:8px">
      <legend>Local Qwen models</legend>
      <div style="display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px">
        <div><label for="qwenPlanner">Planner (and Triage)</label><select id="qwenPlanner"></select>
          <label class="backup-label" for="qwenPlannerBackup">Backup for Planner (and Triage)</label>
          <select class="backup-select" id="qwenPlannerBackup"><option value="">Default behavior</option></select></div>
        <div><label for="qwenCoder">Coder</label><select id="qwenCoder"></select>
          <label class="backup-label" for="qwenCoderBackup">Backup for Coder</label>
          <select class="backup-select" id="qwenCoderBackup"><option value="">Default behavior</option></select></div>
        <div><label for="qwenTester">Tester model (legacy runs)</label><select id="qwenTester"></select>
          <label class="backup-label" for="qwenTesterBackup">Backup for Tester</label>
          <select class="backup-select" id="qwenTesterBackup"><option value="">Default behavior</option></select></div>
        <div><label for="qwenReviewer">Reviewer</label><select id="qwenReviewer"></select>
          <label class="backup-label" for="qwenReviewerBackup">Backup for Reviewer</label>
          <select class="backup-select" id="qwenReviewerBackup"><option value="">Default behavior</option></select></div>
      </div>
      <div id="qwenModelsInfo" role="status" style="margin-top:6px;color:var(--muted);font-size:11px">
        Backup is optional and local. It runs only if the primary cannot start, not when code or tests fail. Default behavior is unchanged.
      </div>
    </fieldset>
      <details id="contextSettings">
        <summary>Context per model</summary>
        <p class="hint">Requested window in tokens. Applies next time llama-swap starts, not to an already loaded server. The actual value can be lower.</p>
        <form id="contextForm">
          <div class="context-fields">
            <div><label for="contextQwen4">Qwen4 35B</label><input id="contextQwen4" type="number" min="4096" max="262144" step="1" required disabled></div>
            <div><label for="contextFlash">Flash-Next</label><input id="contextFlash" type="number" min="4096" max="262144" step="1" required disabled></div>
            <div><label for="context27b">Qwen 27B</label><input id="context27b" type="number" min="4096" max="262144" step="1" required disabled></div>
          </div>
          <div class="row"><button id="saveContexts" class="secondary" type="submit" disabled>Save context</button></div>
          <p id="contextMsg" class="message" role="status"></p>
        </form>
      </details>
    </section>
    <section class="settings-group">
      <details id="publicRepoSettings">
        <summary>Public GitHub search</summary>
        <p class="hint">Optional for this run. Planner can search public repository names and metadata once, using only the keywords you enter here. The task, files, and logs are not sent.</p>
        <label for="publicRepoQuery">Public keywords (not company data)</label>
        <input id="publicRepoQuery" maxlength="100" placeholder="Example: ripgrep" autocomplete="off">
        <label><input type="checkbox" id="publicRepoConsent"> Allow Planner to send these keywords to GitHub once</label>
      </details>
    </section>
    <section class="settings-group">
      <h3>Cloud Codex &amp; publishing</h3>
      <div class="hint">Both are off by default and apply only when enabled for a run.</div>
      <p class="hint">Codex receives only approved tracked text files from the selected repository. Qwen applies the proposed patch to the run worktree and validates it offline in Docker.</p>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
      <div>
        <label for="codexModelInput">Codex Model</label>
        <select id="codexModelInput">
          <option value="">Default (config.toml)</option>
          __CODEX_MODEL_OPTIONS__
        </select>
      </div>
      <div>
        <label for="codexEffortSelect">Codex Reasoning Effort</label>
        <select id="codexEffortSelect">
          <option value="">Default (config.toml)</option>
          <option value="low">low</option>
          <option value="medium">medium</option>
          <option value="high">high</option>
          <option value="xhigh">xhigh</option>
        </select>
      </div>
    </div>
    <div class="row">
      <label style="margin:0"><input type="checkbox" id="enableCodexChk" style="width:auto" /> Enable Cloud Codex</label>
      <label style="margin:0"><input type="checkbox" id="enablePrChk" style="width:auto" /> Allow reviewed GitHub Draft PR</label>

    </div>
    </section>
    </div>
  </div>
</dialog>
<script>
const QWEN_TOKEN = __QWEN_TOKEN_JSON__;
async function api(method, path, body) {
  const opts = { method, headers: { 'X-Qwen-Token': QWEN_TOKEN } };
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  const r = await fetch(path, opts);
  const txt = await r.text();
  let data = {};
  try { data = JSON.parse(txt); } catch { data = { raw: txt }; }
  if (!r.ok) throw new Error(data.error || ('HTTP ' + r.status));
  return data;
}
let recentRuns = [];
let recentKey = '';
let activeRun = null;
let detailRequest = 0;
let qaKey = '';
let submittedRunId = null;
let latestStop = null;
let stopBusy = false;
let launchBusy = false;
let resumeBusy = false;
let statusRequest = 0;
const stopMessage = 'Emergency STOP is active. Select Clear STOP to start or resume a run.';

function updateLaunchControls() {
  const blocked = latestStop !== false || stopBusy;
  document.getElementById('startRun').disabled = blocked || launchBusy;
  document.getElementById('resumeButton').disabled = blocked || resumeBusy;
  const availability = document.getElementById('startAvailability');
  availability.textContent = stopBusy ? 'Updating Emergency STOP...'
    : latestStop === true ? stopMessage
    : latestStop === null ? 'Waiting for dashboard status before starting a run.' : '';
  availability.className = 'message' + (latestStop === true ? ' error' : '');
}
function showStopState(active) {
  latestStop = active;
  const badge = document.getElementById('stopBadge');
  badge.textContent = active === null ? 'STOP: UNKNOWN' : active ? 'STOP: ACTIVE' : 'STOP: OFF';
  badge.className = 'pill' + (active === null ? '' : active ? ' err' : ' ok');
  document.getElementById('clearStopButton').hidden = active === false;
  updateLaunchControls();
}
function showRunState(element, run) {
  const status = run.status || 'pending';
  const display = status.charAt(0).toUpperCase() + status.slice(1);
  const message = [display + ' run ' + run.run_id, run.stage].filter(Boolean).join(' / ') +
    (run.error ? ': ' + run.error : '');
  if (element.textContent !== message) element.textContent = message;
  element.className = 'message' + (['failed','stopped','held','unverified'].includes(status) ? ' error' : '');
}
function updateRunViews() {
  const submitted = recentRuns.find(run => run.run_id === submittedRunId);
  if (submitted) showRunState(document.getElementById('launchMsg'), submitted);
  const selected = recentRuns.find(run => activeRun && run.run_id === activeRun.run_id);
  if (selected && JSON.stringify(selected) !== JSON.stringify(activeRun)) {
    inspectRun(selected, false);
  }
}

const projectDialog = document.getElementById('projectDialog');
const projectFolder = document.getElementById('projectFolder');
const projectMsg = document.getElementById('projectMsg');
const projectStart = document.getElementById('projectStart');
let selectedProject = null;
let projectLookupTicket = 0;
let projectPolling = false;
let projectLaunching = false;
let projectRowsKey = '';
async function openProjectDialog() {
  if (!projectDialog.open) projectDialog.showModal();
  if (!projectFolder.value) projectFolder.value = document.getElementById('cwdInput').value || '';
  try {
    const data = await api('GET', '/api/projects/recent');
    const buttons = (data.roots || []).map(root => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'secondary';
      b.title = root;
      b.textContent = root.split(/[\\\\/]/).filter(Boolean).at(-1) || root;
      b.onclick = () => { projectFolder.value = root; loadProject(root); };
      return b;
    });
    document.getElementById('projectKnown').replaceChildren(...buttons);
    if (!selectedProject && data.roots?.length === 1) {
      projectFolder.value = data.roots[0];
      loadProject(data.roots[0]);
    } else if (selectedProject) {
      loadProject(selectedProject.cwd, true);
    }
  } catch (err) {
    projectMsg.textContent = err.message;
  }
}
function paintProject(data) {
  selectedProject = data;
  document.getElementById('projectView').hidden = false;
  document.getElementById('projectName').textContent = data.project;
  document.getElementById('projectStatus').textContent = data.status;
  const verified = data.steps.filter(s => s.status === 'verified').length;
  document.getElementById('projectSummary').textContent = verified + ' / ' + data.steps.length
    + ' milestones verified · ' + data.model + ' · base ' + data.base.slice(0,7);
  projectMsg.textContent = data.reason || '';
  projectStart.hidden = data.status === 'completed';
  const resumeChoice = document.getElementById('projectAutoResume');
  resumeChoice.parentElement.hidden = data.status === 'completed' || data.status === 'blocked';
  resumeChoice.disabled = data.active || data.recovery_pending;
  if (resumeChoice.disabled) resumeChoice.checked = !!data.recovery_armed;
  projectStart.disabled = projectLaunching || data.active || data.status === 'blocked';
  projectStart.textContent = data.active ? 'Running…' : data.status === 'ready' ? 'Start project' : 'Continue project';
  const key = data.cwd + JSON.stringify(data.steps);
  if (key === projectRowsKey) return;
  projectRowsKey = key;
  document.getElementById('projectSteps').replaceChildren(...data.steps.map(step => {
    const card = document.createElement('li');
    card.className = 'project-step';
    card.dataset.status = step.status;
    const title = document.createElement('strong');
    title.textContent = step.id.replaceAll('-', ' ');
    const badge = document.createElement('span');
    badge.className = 'project-chip pill';
    badge.textContent = step.status;
    const detail = document.createElement('p');
    detail.textContent = step.task;
    const note = document.createElement('p');
    note.className = 'hint';
    note.textContent = [step.stage, step.status === 'verified' ? step.tests + ' tests · ' + step.commit.slice(0,7) :
      step.minimum_tests + ' tests required', step.reason].filter(Boolean).join(' · ');
    const contract = document.createElement('p');
    contract.className = 'hint';
    contract.textContent = 'Write: ' + step.allowed_files.join(', ') + ' · Test: ' + step.command;
    card.append(title, badge, detail, contract, note);
    if (step.run_id) {
      const open = document.createElement('button');
      open.type = 'button';
      open.className = 'quiet';
      open.textContent = 'Open run';
      open.onclick = () => {
        projectDialog.close();
        const existing = recentRuns.find(r => r.run_id === step.run_id);
        inspectRun(existing || {run_id:step.run_id, repo_dir:data.cwd, task:step.task,
          stage:step.stage, status:step.status === 'verified' ? 'completed' : step.status});
      };
      card.append(open);
    }
    return card;
  }));
}
async function loadProject(cwd, quiet = false) {
  const ticket = ++projectLookupTicket;
  if (!quiet) {
    selectedProject = null;
    document.getElementById('projectAutoResume').checked = false;
    document.getElementById('projectView').hidden = true;
    projectMsg.textContent = 'Reading milestones.json…';
  }
  try {
    const result = await api('GET', '/api/projects/detail?cwd=' + encodeURIComponent(cwd));
    if (ticket === projectLookupTicket) paintProject(result);
  } catch (err) {
    if (ticket === projectLookupTicket && !quiet) projectMsg.textContent = err.message;
  }
}
document.getElementById('projectLookup').addEventListener('submit', event => {
  event.preventDefault();
  loadProject(projectFolder.value.trim());
});
projectStart.addEventListener('click', async () => {
  const project = selectedProject;
  if (!project || projectLaunching) return;
  projectLaunching = true;
  ++projectLookupTicket;
  projectStart.disabled = true;
  try {
    const result = await api('POST', '/api/projects/start', {
      cwd:project.cwd, manifest_sha256:project.manifest_sha256,
      auto_resume:!project.recovery_pending && document.getElementById('projectAutoResume').checked
    });
    if (selectedProject?.cwd === project.cwd) paintProject(result);
  } catch (err) {
    projectMsg.textContent = err.message;
  } finally {
    projectLaunching = false;
    if (selectedProject) projectStart.disabled = selectedProject.active || selectedProject.status === 'blocked';
  }
});
setInterval(async () => {
  if (!projectDialog.open || document.hidden || !selectedProject || projectLaunching || projectPolling) return;
  projectPolling = true;
  try { await loadProject(selectedProject.cwd, true); }
  finally { projectPolling = false; }
}, 3000);

const toolsDialog = document.getElementById('toolsDialog');
const toolsEntries = document.getElementById('toolsEntries');
const toolFilter = document.getElementById('toolFilter');
let integrationsCatalog = [];
let toolsRequest = 0;
let codeLookupRequest = 0;
function toolNode(tag, text = '', cls = '') {
  const node = document.createElement(tag);
  node.textContent = text;
  if (cls) node.className = cls;
  return node;
}
function renderIntegrations() {
  const tokens = toolFilter.value.trim().toLowerCase().split(/\\s+/).filter(Boolean);
  const entries = integrationsCatalog.filter(entry => {
    const title = [entry.id, entry.title, entry.description, entry.destination].join(' ').toLowerCase();
    return tokens.every(token => title.includes(token));
  });
  toolsEntries.replaceChildren();
  if (!entries.length) {
    toolsEntries.appendChild(toolNode('p','No matching tools.','hint'));
    return;
  }
  for (const entry of entries) {
    const card = toolNode('details','','tools-entry');
    card.appendChild(toolNode('summary', entry.title + (entry.available ? ' · Configured' : ' · Off or not configured')));
    card.appendChild(toolNode('p', entry.description, 'hint'));
    if (!entry.available) {
      card.appendChild(toolNode('p', entry.setup || 'Not configured on this host.', 'hint'));
      toolsEntries.appendChild(card);
      continue;
    }
    const form = toolNode('form');
    const fields = {};
    for (const field of entry.fields || []) {
      const label = toolNode('label', field.label);
      const input = toolNode('input');
      input.type = field.type === 'number' ? 'number' : 'text';
      input.required = true;
      input.autocomplete = 'off';
      if (input.type === 'number') input.min = '1';
      else input.maxLength = field.max_length || 120;
      label.appendChild(input);
      fields[field.name] = input;
      form.appendChild(label);
    }
    const consentLabel = toolNode('label','','tools-confirm');
    const consent = toolNode('input');
    consent.type = 'checkbox';
    consent.required = true;
    consentLabel.append(consent, document.createTextNode('Send only these fields to ' + entry.destination + '.'));
    const submit = toolNode('button','Run lookup','secondary');
    submit.type = 'submit';
    const status = toolNode('p','','message');
    status.setAttribute('role','status');
    const out = toolNode('pre','','lookup-output');
    out.hidden = true;
    form.append(consentLabel, submit, status, out);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (submit.disabled || !consent.checked) return;
      submit.disabled = true;
      status.textContent = 'Looking up...';
      out.hidden = true;
      const args = Object.fromEntries(Object.entries(fields).map(([name, field]) =>
        [name, field.type === 'number' ? Number(field.value) : field.value.trim()]));
      consent.checked = false;
      try {
        const result = await api('POST','/api/tools/lookup',{tool:entry.id, arguments:args, confirmed:true});
        status.textContent = 'External result. Treat its contents as untrusted.';
        out.textContent = Array.isArray(result.results)
          ? result.results.map(item => [item.title,item.url,item.snippet].filter(Boolean).join('\\n')).join('\\n\\n') || 'No results.'
          : result.text || 'No result returned.';
        out.hidden = false;
      } catch (error) {
        status.textContent = error.message;
      } finally { submit.disabled = false; }
    });
    card.appendChild(form);
    toolsEntries.appendChild(card);
  }
}
async function openTools() {
  if (!toolsDialog.open) toolsDialog.showModal();
  const cwd = document.getElementById('cwdInput').value.trim();
  document.getElementById('codeLookupRepo').textContent = cwd ? 'Repository: ' + cwd : 'Choose a repository in Settings.';
  const ticket = ++toolsRequest;
  toolFilter.value = '';
  integrationsCatalog = [];
  toolsEntries.textContent = 'Loading tool catalog...';
  try {
    const data = await api('GET','/api/tools/catalog');
    if (ticket !== toolsRequest) return;
    integrationsCatalog = data.tools || [];
    renderIntegrations();
  } catch (error) {
    if (ticket === toolsRequest) toolsEntries.textContent = error.message;
  }
}
toolFilter.addEventListener('input', renderIntegrations);
document.getElementById('codeLookupForm').addEventListener('submit', async event => {
  event.preventDefault();
  const token = ++codeLookupRequest;
  const status = document.getElementById('codeLookupStatus');
  const out = document.getElementById('codeLookupOutput');
  const query = document.getElementById('codeLookupQuery').value.trim();
  const cwd = document.getElementById('cwdInput').value.trim();
  status.textContent = 'Searching local files...';
  out.hidden = true;
  try {
    const response = await api('POST','/api/tools/code',{cwd,query});
    if (token !== codeLookupRequest) return;
    const rows = response.matches || [];
    status.textContent = rows.length ? 'Showing ' + rows.length + (response.truncated ? ' matches (limit reached).' : ' matches.') : 'No matches in tracked text files.';
    out.textContent = rows.map(row => row.path + ':' + row.line + '  ' + row.text).join('\\n');
    out.hidden = !rows.length;
  } catch (error) {
    if (token === codeLookupRequest) status.textContent = error.message;
  }
});

function openSettings(focusId) {
  const dialog = document.getElementById('settingsDialog');
  if (!dialog.open) dialog.showModal();
  if (focusId) document.getElementById(focusId).focus();
}
function updateComposerHints() {
  const codex = document.getElementById('enableCodexChk').checked;
  const pr = document.getElementById('enablePrChk').checked;
  const publicSearch = document.getElementById('publicRepoConsent').checked;
  document.getElementById('modeSummary').textContent =
    (codex ? 'Cloud Codex enabled' : publicSearch ? 'Local models' : 'Local only') + ' / ' +
    (pr ? 'GitHub publishing requires review' : 'No GitHub push or PR') +
    (publicSearch ? ' / Public GitHub search allowed once' : '');
  const repo = document.getElementById('cwdInput').value.trim();
  const repoChip = document.getElementById('repoChip');
  repoChip.textContent = 'Repository: ' + (repo || 'not set');
  repoChip.title = repo;
  for (const [role, id] of Object.entries(localRoles)) {
    const option = document.getElementById(id).selectedOptions[0];
    const chip = document.getElementById(role + 'Chip');
    if (role === 'tester') {
      chip.title = 'New runs execute the configured tests directly; this model setting is for legacy runs.';
      continue;
    }
    chip.querySelector('.model-value').textContent =
      option ? option.textContent.replace(/^Default: /, '') : 'Default';
    const backup = document.getElementById(id + 'Backup').selectedOptions[0];
    const backupNote = chip.querySelector('.chip-backup');
    backupNote.hidden = !backup?.value;
    backupNote.textContent = backup?.value ? 'Backup: ' + backup.textContent : '';
  }
  const codexModel = document.getElementById('codexModelInput');
  const effort = document.getElementById('codexEffortSelect').value;
  const cloudChip = document.getElementById('codexChip');
  cloudChip.toggleAttribute('data-off', !codex);
  cloudChip.title = codex ? 'Cloud Codex can propose scoped patches for this repository' : 'Cloud Codex is disabled for this run';
  cloudChip.querySelector('.model-value').textContent = codex
    ? (codexModel.value || 'Configured default') + (effort ? ' / ' + effort : '')
    : 'Off';
}
const runPanel = document.getElementById('runPanel');
const runPanelToggle = document.getElementById('runPanelToggle');
const collapseRunPanel = document.getElementById('collapseRunPanel');
const appShell = document.getElementById('appShell');
const workspaceGrid = document.getElementById('workLayout');
const sidebar = document.getElementById('sidebar');
const sidebarClose = document.getElementById('collapseSidebar');
const sidebarOpen = document.getElementById('expandSidebar');
function readPanePreference(key) {
  try { return localStorage.getItem(key); } catch { return null; }
}
function savePanePreference(key, value) {
  try { localStorage.setItem(key, String(value)); } catch { /* storage may be unavailable */ }
}
function setSidebar(open, moveFocus = false) {
  sidebar.hidden = !open;
  appShell.classList.toggle('sidebar-collapsed', !open);
  sidebarOpen.hidden = open;
  sidebarOpen.setAttribute('aria-expanded', String(open));
  if (moveFocus) (open ? sidebarClose : sidebarOpen).focus({preventScroll:true});
  savePanePreference('qwen.sidebarCollapsed', !open);
}
sidebarClose.addEventListener('click', () => setSidebar(false, true));
sidebarOpen.addEventListener('click', () => setSidebar(true, true));
setSidebar(readPanePreference('qwen.sidebarCollapsed') !== 'true');

const paneSpecs = [
  {key:'left', element:sidebar, handle:document.getElementById('resizeSidebar'), direction:1, initial:250, min:180, max:430},
  {key:'right', element:runPanel, handle:document.getElementById('resizeRunPanel'), direction:-1, initial:400, min:280, max:680},
];
const desktopPanes = window.matchMedia('(min-width:1051px)');
function constrainWidth(spec, width) {
  const available = spec.key === 'left' ? spec.max
    : desktopPanes.matches ? workspaceGrid.clientWidth - 340 : document.documentElement.clientWidth;
  const max = Math.max(spec.min, Math.min(spec.max, available));
  return [Math.round(Math.max(spec.min, Math.min(max, width))), max];
}
function paintPaneWidths() {
  // Left is applied first because it changes the width available to the right.
  for (const spec of paneSpecs) {
    const [width, max] = constrainWidth(spec, spec.wanted);
    appShell.style.setProperty('--' + spec.key + '-width', width + 'px');
    spec.handle.setAttribute('aria-valuemin', String(spec.min));
    spec.handle.setAttribute('aria-valuemax', String(max));
    spec.handle.setAttribute('aria-valuenow', String(width));
  }
}
for (const spec of paneSpecs) {
  const storageKey = 'qwen.' + spec.key + 'Width';
  const saved = Number(readPanePreference(storageKey));
  spec.wanted = saved >= spec.min && saved <= spec.max ? saved : spec.initial;
  const changeWidth = value => {
    spec.wanted = constrainWidth(spec, value)[0];
    paintPaneWidths();
  };
  const persist = () => savePanePreference(storageKey, spec.wanted);
  const {handle} = spec;
  let drag = null;
  handle.addEventListener('pointerdown', event => {
    if (event.button !== 0 || drag !== null) return;
    drag = {id:event.pointerId, x:event.clientX, width:spec.element.getBoundingClientRect().width};
    handle.setPointerCapture(event.pointerId);
    handle.focus({preventScroll:true});
    handle.classList.add('is-dragging');
    document.body.classList.add('resizing-panes');
    event.preventDefault();
  });
  handle.addEventListener('pointermove', event => {
    if (drag?.id === event.pointerId) changeWidth(drag.width + spec.direction * (event.clientX - drag.x));
  });
  handle.addEventListener('lostpointercapture', event => {
    if (drag?.id !== event.pointerId) return;
    drag = null;
    handle.classList.remove('is-dragging');
    document.body.classList.remove('resizing-panes');
    persist();
  });
  handle.addEventListener('keydown', event => {
    const width = spec.element.getBoundingClientRect().width;
    const factor = event.shiftKey ? 40 : 12;
    const sizes = {ArrowLeft:width - spec.direction * factor, ArrowRight:width + spec.direction * factor,
      Home:spec.min, End:spec.max};
    if (!Object.hasOwn(sizes, event.key)) return;
    event.preventDefault();
    changeWidth(sizes[event.key]);
    persist();
  });
  handle.addEventListener('dblclick', () => {
    spec.wanted = spec.initial;
    paintPaneWidths();
    persist();
  });
}
window.addEventListener('resize', paintPaneWidths);
window.addEventListener('load', paintPaneWidths, {once:true});
new ResizeObserver(paintPaneWidths).observe(workspaceGrid);
paintPaneWidths();

function setRunPanel(open, moveFocus = false) {
  runPanel.hidden = !open;
  document.getElementById('workLayout').classList.toggle('details-open', open);
  runPanelToggle.setAttribute('aria-expanded', String(open));
  if (moveFocus) (open ? collapseRunPanel : runPanelToggle).focus({preventScroll:true});
}
runPanelToggle.addEventListener('click', () => setRunPanel(runPanel.hidden, runPanel.hidden));
collapseRunPanel.addEventListener('click', () => setRunPanel(false, true));
runPanel.addEventListener('keydown', event => {
  if (event.key !== 'Escape') return;
  event.preventDefault();
  setRunPanel(false, true);
});
function closeRun() {
  detailRequest++;
  activeRun = null;
  updateRunDetailContext();
  setRunPanel(false);
  renderRuns();
  document.getElementById('taskInput').focus();
}
function resetPublicRepoSearch() {
  document.getElementById('publicRepoConsent').checked = false;
  document.getElementById('publicRepoQuery').value = '';
  updateComposerHints();
}
function newTask() {
  resetPublicRepoSearch();
  document.getElementById('taskInput').value = '';
  submittedRunId = null;
  document.getElementById('launchMsg').textContent = '';
  closeRun();
}
const paletteDialog = document.getElementById('searchDialog');
const paletteInput = document.getElementById('runSearch');
const paletteActions = Array.from(document.querySelectorAll('[data-palette-action]'));
let paletteIndex = 0;
let searchTimer;
let searchVersion = 0;
let paletteSearch = null;
let pendingQaTarget = null;
function openSearch() {
  if (!paletteDialog.open) paletteDialog.showModal();
  paletteInput.value = '';
  renderSearchResults(true);
  paletteInput.focus();
}
function paletteRows() {
  return Array.from(paletteDialog.querySelectorAll('.palette-row:not([hidden])'));
}
function markPalette(index, scroll = false) {
  const rows = paletteRows();
  if (!rows.length) return;
  paletteIndex = Math.max(0, Math.min(index, rows.length - 1));
  rows.forEach((row, i) => {
    if (i === paletteIndex) row.setAttribute('aria-current', 'true');
    else row.removeAttribute('aria-current');
  });
  if (scroll) rows[paletteIndex].scrollIntoView({block:'nearest'});
}
function relativeRunTime(run) {
  const stamp = Date.parse(run.updated_at || '');
  if (!Number.isFinite(stamp)) return run.status || '';
  const elapsed = Math.max(0, Date.now() - stamp);
  if (elapsed < 60000) return 'Just now';
  const format = new Intl.RelativeTimeFormat(document.documentElement.lang || 'en', {numeric:'auto'});
  if (elapsed < 3600000) return format.format(-Math.floor(elapsed / 60000), 'minute');
  if (elapsed < 86400000) return format.format(-Math.floor(elapsed / 3600000), 'hour');
  return format.format(-Math.floor(elapsed / 86400000), 'day');
}
function renderSearchResults(reset = false) {
  if (reset) paletteIndex = 0;
  const filter = paletteInput.value.trim().toLowerCase();
  const heading = document.getElementById('searchRecentsTitle');
  if (!filter) {
    ++searchVersion;
    clearTimeout(searchTimer);
    paletteSearch = null;
    heading.textContent = 'Recents';
    renderRunList('searchResults', '', true);
  } else {
    heading.textContent = 'Results';
    if (!paletteSearch || paletteSearch.filter !== filter) {
      const version = ++searchVersion;
      clearTimeout(searchTimer);
      paletteSearch = {filter, results:null};
      searchTimer = setTimeout(async () => {
        try {
          const result = await api('GET', '/api/run-search?q=' + encodeURIComponent(filter));
          if (searchVersion !== version || !paletteDialog.open) return;
          paletteSearch.results = result.matches;
          renderSearchResults();
        } catch (error) {
          if (searchVersion !== version || !paletteDialog.open) return;
          paletteSearch = {filter, results:[], unavailable:true};
          renderSearchResults();
        }
      }, 130);
    }
    renderRunList('searchResults', filter, true, paletteSearch.results, paletteSearch.unavailable);
  }
  for (const button of paletteActions) button.hidden = !button.dataset.paletteAction.toLowerCase().includes(filter);
  document.getElementById('searchActionsSection').hidden = paletteActions.every(button => button.hidden);
  markPalette(paletteIndex);
}
paletteDialog.addEventListener('close', () => {
  ++searchVersion;
  clearTimeout(searchTimer);
  paletteSearch = null;
});
for (const button of paletteActions) {
  button.addEventListener('click', () => {
    paletteDialog.close();
    if (button.dataset.paletteAction === 'Settings') openSettings();
    else newTask();
  });
}
paletteDialog.addEventListener('focusin', event => {
  const i = paletteRows().indexOf(event.target);
  if (i >= 0) markPalette(i);
});
paletteDialog.addEventListener('keydown', event => {
  if (event.isComposing) return;
  if (event.key === 'Escape') {
    event.preventDefault();
    paletteDialog.close();
  } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    const rows = paletteRows();
    if (!rows.length) return;
    event.preventDefault();
    const delta = event.key === 'ArrowDown' ? 1 : -1;
    const i = (paletteIndex + delta + rows.length) % rows.length;
    if (event.target !== paletteInput) rows[i].focus({preventScroll:true});
    markPalette(i, true);
  } else if (event.key === 'Enter' && event.target === paletteInput) {
    event.preventDefault();
    paletteRows()[paletteIndex]?.click();
  }
});
function renderRuns() {
  renderRunList('runsBody', '');
  if (paletteDialog.open) renderSearchResults();
}
function renderRunList(containerId, filter, palette = false, results = null, unavailable = false) {
  const matching = results || recentRuns.filter(r => {
    const haystack = [r.task, r.run_id, r.branch, r.stage, r.status].join(' ').toLowerCase();
    return filter.split(/\\s+/).every(term => haystack.includes(term));
  }).map(run => ({run}));
  const container = document.getElementById(containerId);
  const focusedId = container.contains(document.activeElement) ? document.activeElement.dataset.runId : '';
  container.replaceChildren();
  if (!matching.length) {
    const empty = document.createElement('p');
    empty.className = 'empty';
    empty.textContent = unavailable ? 'Search unavailable. Try again.'
      : filter ? (results === null ? 'Searching local run evidence...' : 'No matching runs or QA evidence') : 'No runs yet';
    container.appendChild(empty);
    return;
  }
  for (const hit of matching) {
    const r = hit.run;
    const button = document.createElement('button');
    button.type = 'button';
    button.className = palette ? 'quiet palette-row' : 'quiet';
    button.dataset.runId = [r.run_id || '', hit.qa].filter(Boolean).join(':');
    if (!palette && activeRun && activeRun.run_id === r.run_id) button.setAttribute('aria-current', 'true');
    const label = document.createElement('span');
    label.className = 'history-title';
    label.textContent = r.task || r.run_id || 'Untitled run';
    button.title = label.textContent;
    const meta = document.createElement('span');
    meta.className = 'history-meta';
    meta.textContent = [r.status, r.stage].filter(Boolean).join(' / ');
    if (palette) {
      const icon = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
      icon.setAttribute('viewBox', '0 0 24 24');
      icon.setAttribute('class', 'icon');
      icon.setAttribute('aria-hidden', 'true');
      const path = document.createElementNS(icon.namespaceURI, 'path');
      path.setAttribute('d', 'M4 4h16v12H9l-5 4z');
      path.setAttribute('fill', 'none');
      path.setAttribute('stroke', 'currentColor');
      path.setAttribute('stroke-width', '1.5');
      icon.appendChild(path);
      meta.textContent = relativeRunTime(r);
      const title = document.createElement('span');
      title.className = 'palette-result-title';
      title.appendChild(label);
      if (hit.label || hit.snippet) {
        const hint = document.createElement('span');
        hint.className = 'history-meta palette-result-hint';
        hint.textContent = [hit.label, hit.snippet].filter(Boolean).join(' · ');
        title.appendChild(hint);
      }
      button.append(icon, title, meta);
    } else button.append(label, meta);
    button.addEventListener('click', () => {
      if (containerId === 'searchResults') document.getElementById('searchDialog').close();
      inspectRun(r, true, hit.qa);
    });
    container.appendChild(button);
    if (focusedId && focusedId === button.dataset.runId) button.focus({preventScroll:true});
  }
}
async function pollStatus() {
  if (stopBusy) return;
  const ticket = ++statusRequest;
  try {
    const s = await api('GET', '/api/status');
    if (ticket !== statusRequest) return;
    const v = s.vram || {};
    const swap = s.llama_swap_running ? ('RUNNING (' + (s.running_models || []).join(', ') + ')') : 'STOPPED';
    const lock = s.gpu_lock && s.gpu_lock.locked ? ('LOCKED by ' + s.gpu_lock.run_id + ' (PID ' + s.gpu_lock.pid + ')') : 'FREE';
    const sbx = s.sandbox || {};
    const sbxRunner = (sbx.runner || 'os').toLowerCase();
    const isOsRunner = sbxRunner === 'os' || sbxRunner === 'win32_job';
    const sbxLabel = sbxRunner === 'docker'
      ? (sbx.docker_image ? 'Docker (' + sbx.docker_image + ')' : 'Docker (image not configured)')
      : (isOsRunner ? 'OS (Windows Job)' : ('Unsupported (' + sbxRunner + ')'));
    const box = document.getElementById('statusBox');
    box.textContent = '';
    const rows = [
      ['GPU: ', `${v.gpu || 'n/a'} — ${v.used_mib || 0} / ${v.total_mib || 0} MiB (free ${v.free_mib || 0} MiB)`],
      ['llama-swap: ', swap],
      ['GPU Lock: ', lock],
      ['Sandbox: ', sbxLabel],
    ];
    for (const [label, val] of rows) {
      const div = document.createElement('div');
      div.appendChild(document.createTextNode(label));
      const b = document.createElement('b');
      b.textContent = val;
      div.appendChild(b);
      box.appendChild(div);
    }
    const btnOs = document.getElementById('btnSandboxOs');
    const btnDocker = document.getElementById('btnSandboxDocker');
    if (btnOs && btnDocker) {
      btnOs.className = isOsRunner ? '' : 'secondary';
      btnDocker.className = sbxRunner === 'docker' ? '' : 'secondary';
    }
    const image = document.getElementById('sandboxImage');
    if (document.activeElement !== image && image.value === image.defaultValue) {
      image.defaultValue = sbx.docker_image || '';
      image.value = image.defaultValue;
    }
    const sandboxChip = document.getElementById('sandboxChip');
    sandboxChip.textContent = 'Sandbox: ' + (sbxRunner === 'docker' ? 'Docker' : sbxLabel);
    sandboxChip.title = sbxRunner === 'docker' ? sbxLabel : 'Trusted repositories only. Windows Job does not isolate filesystem or network.';
    showStopState(s.stop_latch);

    const dot = document.getElementById('runtimeDot');
    const mini = document.getElementById('runtimeMini');
    dot.className = 'dot' + (s.stop_latch ? ' err' : s.llama_swap_running ? ' ok' : '');
    mini.textContent = s.gpu_lock?.locked ? 'Pipeline running' : s.llama_swap_running ? 'llama-swap running' : 'llama-swap stopped';
    const runs = Array.isArray(s.recent_runs) ? s.recent_runs : [];
    const key = JSON.stringify(runs);
    if (key !== recentKey) {
      recentKey = key;
      recentRuns = runs;
      renderRuns();
    }
    updateRunViews();
    refreshElapsedTimes();
  } catch (e) {
    if (ticket !== statusRequest) return;
    showStopState(latestStop === true ? true : null);
    document.getElementById('sandboxChip').textContent = 'Sandbox: unavailable';
    document.getElementById('sandboxChip').removeAttribute('title');
    document.getElementById('runtimeDot').className = 'dot err';
    document.getElementById('runtimeMini').textContent = 'Status unavailable';
    document.getElementById('statusBox').textContent = 'Status error: ' + e.message;
  }
}
async function setStop(active) {
  if (stopBusy) return;
  stopBusy = true;
  ++statusRequest;
  updateLaunchControls();
  try {
    const result = await api(active ? 'POST' : 'DELETE', '/api/stop', {});
    showStopState(result.stop_latch);
  } catch (e) {
    showStopState(latestStop === true ? true : null);
    alert(e.message);
  } finally {
    stopBusy = false;
    updateLaunchControls();
    pollStatus();
  }
}
function setSandboxBusy(busy) {
  for (const id of ['btnSandboxOs', 'btnSandboxDocker', 'btnSandboxSave', 'sandboxImage']) {
    const el = document.getElementById(id);
    if (el) el.disabled = busy;
  }
}
async function setSandboxRunner(runner) {
  const msg = document.getElementById('sandboxMsg');
  const image = document.getElementById('sandboxImage');
  const payload = { runner };
  if (runner === 'docker' && image && image.value.trim()) {
    payload.docker_image = image.value.trim();
  }
  setSandboxBusy(true);
  try {
    const res = await api('POST', '/api/sandbox', payload);
    const sbx = res.sandbox || {};
    if (runner === 'docker' && image && sbx.docker_image !== undefined) {
      image.defaultValue = sbx.docker_image || '';
      image.value = image.defaultValue;
    }
    document.getElementById('doctorOut').style.display = 'none';
    msg.style.color = 'var(--ok)';
    msg.textContent = 'Switched sandbox runner to ' + (sbx.runner || runner).toUpperCase();
    pollStatus();
  } catch (e) {
    msg.style.color = 'var(--err)';
    msg.textContent = 'Error: ' + e.message;
  } finally {
    setSandboxBusy(false);
  }
}
document.getElementById('sandboxForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  const msg = document.getElementById('sandboxMsg');
  const image = document.getElementById('sandboxImage');
  setSandboxBusy(true);
  try {
    const res = await api('POST', '/api/sandbox', { runner: 'docker', docker_image: image.value.trim() });
    image.defaultValue = res.sandbox.docker_image;
    image.value = image.defaultValue;
    document.getElementById('doctorOut').style.display = 'none';
    msg.style.color = 'var(--ok)';
    msg.textContent = 'Docker image saved & switched to DOCKER. Run Preflight Doctor before launching.';
    pollStatus();
  } catch (e) {
    msg.style.color = 'var(--err)';
    msg.textContent = 'Error: ' + e.message;
  } finally {
    setSandboxBusy(false);
  }
});
async function runDoctor() {
  const cwd = document.getElementById('cwdInput').value.trim();
  const enable_codex = document.getElementById('enableCodexChk').checked;
  const enable_pr = document.getElementById('enablePrChk').checked;
  const out = document.getElementById('doctorOut');
  out.style.display = 'block';
  out.textContent = 'Running doctor...';
  try {
    const qwen_models = {}, qwen_fallbacks = {};
    for (const [role, id] of Object.entries(localRoles)) {
      const primary = document.getElementById(id).value;
      const backup = document.getElementById(id + 'Backup')?.value;
      if (primary) qwen_models[role] = primary;
      if (backup) qwen_fallbacks[role] = backup;
    }
    const res = await api('POST', '/api/doctor', {
      cwd, qwen_models, qwen_fallbacks, enable_codex, enable_pr,
      local_only: !enable_codex, no_pr: !enable_pr,
    });
    out.textContent = [
      res.ok ? 'Ready for this configuration.' : 'Blocked before running:',
      ...(res.errors || []).map(error => '• ' + error),
      ...(res.warnings || []).map(warning => 'Note: ' + warning),
      '',
      JSON.stringify(res.checks || {}, null, 2),
    ].join(String.fromCharCode(10));
  } catch (e) { out.textContent = 'Error: ' + e.message; }
}
const contextInputs = {'qwen4':'contextQwen4', 'qwen3.8-flash-next':'contextFlash', 'qwen3.8-27b':'context27b'};
let contextRevision = null;
let contextSnapshot = {};
const contextMsg = document.getElementById('contextMsg');
const contextSave = document.getElementById('saveContexts');
function setContextBusy(busy) {
  for (const id of Object.values(contextInputs)) document.getElementById(id).disabled = busy;
  contextSave.disabled = busy;
}
function fillContexts(data) {
  contextRevision = data.revision;
  contextSnapshot = data.values;
  for (const [profile,id] of Object.entries(contextInputs)) document.getElementById(id).value = data.values[profile];
}
document.getElementById('contextSettings').addEventListener('toggle', async event => {
  if (!event.currentTarget.open || contextRevision !== null || contextSave.dataset.loading) return;
  contextSave.dataset.loading = 'true';
  setContextBusy(true);
  contextMsg.textContent = 'Reading llama-swap config...';
  try {
    fillContexts(await api('GET', '/api/qwen-contexts'));
    contextMsg.textContent = '';
    setContextBusy(false);
  } catch(e) { contextMsg.textContent = 'Error: ' + e.message; }
  finally { delete contextSave.dataset.loading; }
});
document.getElementById('contextForm').addEventListener('submit', async event => {
  event.preventDefault();
  if (contextSave.disabled || !contextRevision) return;
  const values = {};
  for (const [profile,id] of Object.entries(contextInputs)) {
    const value = document.getElementById(id).valueAsNumber;
    if (value !== contextSnapshot[profile]) values[profile] = value;
  }
  if (!Object.keys(values).length) { contextMsg.textContent = 'No changes to save.'; return; }
  setContextBusy(true);
  try {
    fillContexts(await api('POST', '/api/qwen-contexts', {revision:contextRevision,values}));
    contextMsg.textContent = 'Saved for the next llama-swap start. Running models were not restarted.';
  } catch(e) {
    contextRevision = null;
    contextMsg.textContent = 'Error: ' + e.message + ' Reopen Context to refresh.';
  } finally { setContextBusy(contextRevision === null); }
});
const localRoles = { planner: 'qwenPlanner', coder: 'qwenCoder', tester: 'qwenTester', reviewer: 'qwenReviewer' };
let modelCatalog = null;
function refreshBackupOptions(role, id) {
  if (!modelCatalog) return;
  const override = document.getElementById(id).value;
  const primary = override || modelCatalog.default_ids[role];
  const backup = document.getElementById(id + 'Backup');
  const previous = backup.value;
  backup.replaceChildren(new Option(override ? 'No backup (pause)' : 'Default behavior', ''));
  for (const model of modelCatalog.models) {
    if (model.installed && model.id !== primary) backup.appendChild(new Option(model.name, model.id));
  }
  if (Array.from(backup.options).some(option => option.value === previous)) backup.value = previous;
}
async function loadQwenModels() {
  try {
    const data = await api('GET', '/api/qwen-models');
    modelCatalog = data;
    for (const [role, id] of Object.entries(localRoles)) {
      const select = document.getElementById(id);
      select.replaceChildren(new Option('Default: ' + data.defaults[role], ''));
      for (const model of data.models) {
        const option = new Option(model.name + (model.installed ? '' : ' (not installed)'), model.id);
        option.disabled = !model.installed;
        select.appendChild(option);
      }
      refreshBackupOptions(role, id);
      select.addEventListener('change', () => {
        refreshBackupOptions(role, id);
        updateComposerHints();
      });
    }
  } catch (e) {
    document.getElementById('qwenModelsInfo').textContent = 'Could not list local models. Starting a run will use defaults.';
  }
  updateComposerHints();
}

const performanceDialog = document.getElementById('performanceDialog');
const performanceStatus = document.getElementById('performanceStatus');
const performanceGrid = document.getElementById('performanceGrid');
const perfHistory = [];
const perfPeriodMs = 3000;
let perfTimer, perfSession = 0;
const perfBytes = bytes => (bytes / 1073741824).toFixed(1) + ' GiB';
const perfRate = bps => (bps * 8 / 1e6).toFixed(2) + ' Mbps';
const diskRate = bps => (bps / 1048576).toFixed(2) + ' MiB/s';
const percent = value => Math.round(value) + '%';
const perfMetrics = [
  ['GPU utilization', data => data.gpu?.[0]?.load, percent, 'NVIDIA compute / graphics', 100],
  ['Dedicated VRAM', data => data.gpu?.[0]?.used_mib, (n, d) => perfBytes(n*1048576) + (d.gpu?.[0]?.total_mib ? ' / ' + perfBytes(d.gpu[0].total_mib*1048576) : ''), 'NVIDIA GPU', data => data.gpu?.[0]?.total_mib],
  ['GPU temperature', data => data.gpu?.[0]?.temp, n => Math.round(n) + ' °C', 'NVIDIA GPU', 100],
  ['Shared GPU memory', data => data.metrics?.shared_gpu, perfBytes, 'System RAM used by all Windows GPU adapters'],
  ['CPU', data => data.metrics?.cpu, percent, 'Total processor utilization', 100],
  ['System RAM', data => data.metrics?.ram_used, (n, d) => perfBytes(n) + (d.metrics?.ram_total ? ' / ' + perfBytes(d.metrics.ram_total) : ''), 'Physical memory', data => data.metrics?.ram_total],
  ['Disk activity', data => data.metrics?.disk, percent, d => 'Read ' + formatPerf(d.metrics?.disk_read, diskRate) + ' · Write ' + formatPerf(d.metrics?.disk_write, diskRate), 100],
  ['Network receive', data => data.metrics?.net_rx, perfRate, 'Total across Windows interfaces'],
  ['Network send', data => data.metrics?.net_tx, perfRate, 'Total across Windows interfaces'],
  ['Video encode', data => data.gpu?.[0]?.encode, percent, 'NVIDIA encoder', 100],
  ['Video decode', data => data.gpu?.[0]?.decode, percent, 'NVIDIA decoder', 100],
];
function formatPerf(n, format, data) {
  return Number.isFinite(n) ? format(n, data) : '—';
}
function svgPerf(tag, attrs) {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  return node;
}
function paintPerformance(data) {
  const latest = data.sampled_at;
  const cards = [];
  for (const [label, getter, format, detail, ceiling] of perfMetrics) {
    const card = document.createElement('section');
    card.className = 'perf-card';
    const title = document.createElement('h3');
    title.textContent = label;
    const value = document.createElement('strong');
    value.textContent = formatPerf(getter(data), format, data);
    const description = document.createElement('p');
    description.className = 'hint';
    description.textContent = typeof detail === 'function' ? detail(data) : detail;
    const graph = svgPerf('svg', {viewBox:'0 0 240 60', preserveAspectRatio:'none', 'aria-hidden':'true'});
    graph.append(svgPerf('path', {class:'perf-gridlines', d:'M0 15H240 M0 30H240 M0 45H240 M60 0V60 M120 0V60 M180 0V60'}));
    const configured = typeof ceiling === 'function' ? ceiling(data) : ceiling;
    const max = Math.max(1, configured || 0, ...perfHistory.map(sample => getter(sample) ?? 0));
    let points = '', previous = 0;
    for (const sample of perfHistory) {
      const n = getter(sample);
      if (!Number.isFinite(n)) { previous = 0; continue; }
      const x = Math.max(0, (sample.sampled_at - latest + 60) * 4);
      const y = 57 - 54 * n / max;
      if (!previous || sample.sampled_at - previous > 10) {
        graph.append(svgPerf('circle', {class:'perf-point', cx:x, cy:y, r:1.8}));
        points += 'M';
      } else {
        points += 'L';
      }
      points += x.toFixed(1) + ' ' + y.toFixed(1) + ' ';
      previous = sample.sampled_at;
    }
    graph.append(svgPerf('path', {class:'perf-line', d:points}));
    card.append(title, value, graph, description);
    cards.push(card);
  }
  performanceGrid.replaceChildren(...cards);
}
async function refreshPerformance(session) {
  try {
    const data = await api('GET', '/api/performance');
    if (session !== perfSession || !performanceDialog.open) return;
    if (!data.available) {
      performanceStatus.hidden = false;
      performanceStatus.textContent = data.reason || 'No metrics available.';
    } else {
      performanceStatus.textContent = '';
      performanceStatus.hidden = true;
      if (perfHistory.at(-1)?.sampled_at !== data.sampled_at) {
        perfHistory.push(data);
        while (perfHistory.length > 1 && data.sampled_at - perfHistory[0].sampled_at > 60) perfHistory.shift();
        paintPerformance(data);
      }
    }
  } catch (error) {
    if (session === perfSession && performanceDialog.open) {
      performanceStatus.hidden = false;
      performanceStatus.textContent = error.message;
    }
  } finally {
    if (session === perfSession && performanceDialog.open) {
      perfTimer = setTimeout(() => refreshPerformance(session), perfPeriodMs);
    }
  }
}
document.getElementById('performanceButton').addEventListener('click', () => {
  if (performanceDialog.open) return;
  performanceDialog.showModal();
  performanceStatus.hidden = false;
  performanceStatus.textContent = 'Collecting live metrics…';
  perfHistory.length = 0;
  performanceGrid.replaceChildren();
  refreshPerformance(++perfSession);
});
performanceDialog.addEventListener('close', () => {
  ++perfSession;
  clearTimeout(perfTimer);
});

const queueDialog = document.getElementById('queueDialog');
const queueList = document.getElementById('queueList');
const queueControl = document.getElementById('queueControl');
const queueMessage = document.getElementById('queueMessage');
let queuePaused = true;
let queueRenderKey = '';
let queuePending = false;
let queuePollGeneration = 0;
function showJobQueue(snapshot) {
  queuePaused = snapshot.paused;
  const jobs = snapshot.jobs || [];
  const waiting = jobs.filter(job => job.status === 'queued');
  document.getElementById('queueEmpty').hidden = jobs.length > 0;
  document.getElementById('queueTitle').textContent = 'GPU queue' + (waiting.length ? ' (' + waiting.length + ')' : '');
  document.getElementById('queueState').textContent = queuePaused ? 'Paused until you choose Resume queue.' : 'Running when GPU is free.';
  queueControl.disabled = queuePending;
  queueControl.textContent = queuePaused ? 'Resume queue' : 'Pause queue';
  const key = JSON.stringify(jobs);
  if (key === queueRenderKey) return;
  queueRenderKey = key;
  queueList.replaceChildren();
  for (const job of jobs) {
    const card = document.createElement('div');
    card.className = 'queue-job';
    const title = document.createElement('div');
    title.textContent = job.task;
    const status = document.createElement('p');
    status.className = 'hint';
    status.textContent = {queued:'Waiting', claimed:'Starting or running', interrupted:'Interrupted — not retried'}[job.status] || '';
    const actions = document.createElement('div');
    actions.className = 'row';
    const index = waiting.findIndex(item => item.id === job.id);
    for (const [action, label, disabled] of [
      ['up','Move up',index <= 0],
      ['down','Move down',index < 0 || index === waiting.length - 1],
      ['cancel',job.status === 'interrupted' ? 'Dismiss' : 'Cancel',job.status === 'claimed'],
    ]) {
      if (job.status !== 'queued' && action !== 'cancel') continue;
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'secondary';
      button.textContent = label;
      button.setAttribute('aria-label',label + ' ' + job.task);
      button.disabled = disabled;
      button.addEventListener('click', () => changeJobQueue({action,id:job.id}));
      actions.appendChild(button);
    }
    card.append(title, status, actions);
    queueList.appendChild(card);
  }
}
async function refreshJobQueue() {
  if (queuePending) return;
  const generation = ++queuePollGeneration;
  try {
    const snapshot = await api('GET','/api/job-queue');
    if (generation === queuePollGeneration && !queuePending) showJobQueue(snapshot);
  } catch (error) {
    if (generation === queuePollGeneration) queueMessage.textContent = error.message;
  }
}
async function changeJobQueue(payload) {
  if (queuePending) return false;
  queuePending = true;
  ++queuePollGeneration;
  queueControl.disabled = true;
  queueMessage.textContent = '';
  try {
    const result = await api('POST','/api/job-queue',payload);
    queuePending = false;
    showJobQueue(result);
    return true;
  } catch (error) {
    queueMessage.textContent = error.message;
    return false;
  } finally {
    queuePending = false;
    queueControl.disabled = false;
  }
}
function openGpuQueue() {
  if (!queueDialog.open) queueDialog.showModal();
  refreshJobQueue();
}
document.getElementById('queueButton').addEventListener('click', openGpuQueue);
queueControl.addEventListener('click', () => changeJobQueue({action:queuePaused ? 'resume' : 'pause'}));
document.getElementById('enqueueRun').addEventListener('click', async () => {
  const msg = document.getElementById('launchMsg');
  const task = document.getElementById('taskInput').value.trim();
  const qwen_models = {}, qwen_fallbacks = {};
  for (const [role, id] of Object.entries(localRoles)) {
    const profile = document.getElementById(id).value;
    const fallback = document.getElementById(id + 'Backup')?.value;
    if (profile) qwen_models[role] = profile;
    if (fallback) qwen_fallbacks[role] = fallback;
  }
  const added = await changeJobQueue({
    action:'enqueue', task, qwen_models, qwen_fallbacks,
    cwd:document.getElementById('cwdInput').value.trim(),
    enable_codex:document.getElementById('enableCodexChk').checked,
    enable_pr:document.getElementById('enablePrChk').checked,
    public_repo_confirmed:document.getElementById('publicRepoConsent').checked,
  });
  if (added) openGpuQueue();
  submittedRunId = null;
  msg.className = added ? 'message' : 'message error';
  msg.textContent = added ? (queuePaused ? 'Added to the paused GPU queue. Choose Resume queue to start.' : 'Added to the GPU queue.') : (queueMessage.textContent || 'Queue operation already in progress.');
});
setInterval(refreshJobQueue, 3000);
refreshJobQueue();

async function launchRun() {
  const cwd = document.getElementById('cwdInput').value.trim();
  const task = document.getElementById('taskInput').value.trim();
  const enable_codex = document.getElementById('enableCodexChk').checked;
  const enable_pr = document.getElementById('enablePrChk').checked;
  const codex_model = document.getElementById('codexModelInput').value.trim();
  const codex_reasoning_effort = document.getElementById('codexEffortSelect').value.trim();
  const publicRepoConsent = document.getElementById('publicRepoConsent').checked;
  const publicRepoQuery = document.getElementById('publicRepoQuery').value.trim();
  if (publicRepoConsent && !publicRepoQuery) {
    document.getElementById('publicRepoSettings').open = true;
    openSettings('publicRepoQuery');
    return;
  }
  const msg = document.getElementById('launchMsg');
  const qwen_models = {};
  const qwen_fallbacks = {};
  for (const [role, id] of Object.entries(localRoles)) {
    const profile = document.getElementById(id).value;
    const backup = document.getElementById(id + 'Backup').value;
    if (profile) qwen_models[role] = profile;
    if (backup) qwen_fallbacks[role] = backup;
  }
  const start = document.getElementById('startRun');
  if (start.disabled) return;
  launchBusy = true;
  submittedRunId = null;
  updateLaunchControls();
  msg.className = 'message';
  msg.textContent = 'Starting run...';
  try {
    const res = await api('POST', '/api/runs', {
      cwd,
      task,
      enable_codex,
      enable_pr,
      local_only: !enable_codex,
      no_pr: !enable_pr,
      codex_model,
      codex_reasoning_effort,
      qwen_models,
      qwen_fallbacks,
      ...(publicRepoConsent ? {public_repo_confirmed:true, public_repo_query:publicRepoQuery} : {}),
    });
    submittedRunId = res.run_id;
    resetPublicRepoSearch();
    msg.textContent = 'Run accepted: ' + res.run_id + '. Waiting for preflight...';
    updateRunViews();
    pollStatus();
  } catch (e) {
    msg.className = 'message error';
    msg.textContent = 'Error: ' + e.message;
    pollStatus();
  } finally {
    launchBusy = false;
    updateLaunchControls();
  }
}
const terminalStatuses = new Set(['completed', 'failed', 'paused', 'held', 'stopped', 'unverified']);
function stageTitle(stage) {
  const labels = {init:'Setup', preflight:'Preflight', plan:'Planner', review:'Reviewer',
    post_codex_review:'Reviewer after Codex', codex_escalate:'ChatGPT / Codex', publish:'Finalize'};
  if (labels[stage]) return labels[stage];
  const attempt = /^(code_attempt|test_attempt|triage)_(\\d+)$/.exec(stage || '');
  if (!attempt) return stage || 'Waiting for preflight';
  const roles = {code_attempt:'Coder', test_attempt:'QA / Tester', triage:'Planner / Triage'};
  return roles[attempt[1]] + ' · Attempt ' + attempt[2];
}
function refreshElapsedTimes() {
  for (const node of document.querySelectorAll('#runTimeline [data-start]')) {
    const start = Date.parse(node.dataset.start);
    const end = node.dataset.end ? Date.parse(node.dataset.end) : Date.now();
    if (!Number.isFinite(start) || !Number.isFinite(end)) continue;
    const sec = Math.max(0, Math.floor((end - start) / 1000));
    node.textContent = sec >= 60 ? Math.floor(sec/60) + 'm ' + sec%60 + 's' : sec + 's';
  }
}
const contextModelStage = /^(plan|review|post_codex_review|codex_escalate|code_attempt_\\d+|test_attempt_\\d+|triage_\\d+)$/;
const tokenNumber = new Intl.NumberFormat();
function contextStepKey(stage, start, index) {
  return [stage || '', start || '', index].join('|');
}
function paintStepContext(target, step, runnerOwned) {
  const sample = step.context;
  const tokens = sample?.prompt_tokens;
  const slot = sample?.slot_tokens;
  const budget = sample?.budget_tokens;
  const measured = Number.isInteger(tokens) && tokens >= 0;
  const hasSlot = Number.isInteger(slot) && slot > 0;
  const hasBudget = Number.isInteger(budget) && budget >= 0;
  const denominator = hasSlot ? slot : (hasBudget ? budget : null);
  const over = measured && (sample.fits === false || (hasBudget && tokens > budget));
  const label = target.querySelector('small');
  const progress = target.querySelector('progress');
  let title = '';
  if (measured) {
    const estimated = sample.source === 'estimate';
    const percent = denominator > 0 ? tokens * 100 / denominator : null;
    const pct = percent === null ? null : (percent > 0 && percent < 0.05 ? '<0.1%' : percent.toFixed(1) + '%');
    label.textContent = 'Context: ' + (estimated ? '≈ ' : '') +
      (pct ? pct + (hasSlot ? ' of model window' : ' of input budget') + ' · ' : '') +
      tokenNumber.format(tokens) + (denominator !== null ? ' / ' + tokenNumber.format(denominator) : '') +
      ' tokens' + (over ? ' · over input budget' : '');
    title = (estimated ? 'Estimated input size, not measured model tokens. ' : 'Prompt tokens for the latest request. ') +
      (hasSlot && hasBudget ? 'Input budget: ' + tokenNumber.format(budget) + ' tokens. ' : '') +
      'Output tokens are not included.' +
      (sample.sampled_at ? ' Sampled at ' + new Date(sample.sampled_at).toLocaleTimeString() + '.' : '');
    progress.hidden = !pct;
    if (pct) {
      progress.max = denominator;
      progress.value = Math.min(tokens, denominator);
      progress.setAttribute('aria-label', label.textContent);
    }
  } else {
    label.textContent = /^test_attempt_/.test(step.stage || '') &&
      (step.model === 'Runner' || (runnerOwned && !step.model))
      ? 'Context: not used (test runner)' : (step.ended_at ? 'Context: not recorded' : 'Context: no reading yet');
    progress.hidden = true;
  }
  target.title = title;
  target.toggleAttribute('data-over', Boolean(over));
}
let contextPollBusy = false;
async function refreshRunContext() {
  const run = activeRun;
  if (!run || runPanel.hidden || timelineView.hidden || document.hidden || contextPollBusy) return;
  contextPollBusy = true;
  const ticket = detailRequest;
  try {
    const result = await api('GET', '/api/runs/' + encodeURIComponent(run.run_id)
        + '?cwd=' + encodeURIComponent(run.repo_dir) + '&view=context');
    if (ticket !== detailRequest || runPanel.hidden || timelineView.hidden) return;
    const steps = result.timeline || [];
    const cards = new Map(Array.from(document.querySelectorAll('#runTimeline [data-context-key]'))
      .map(node => [node.dataset.contextKey, node]));
    for (const [index, step] of steps.entries()) {
      if (!step) continue;
      const target = cards.get(contextStepKey(step.stage, step.started_at, index));
      if (target) paintStepContext(target, terminalStatuses.has(run.status)
        ? {...step, ended_at: true} : step, result.runner_owned);
    }
  } catch (_) {
    // Preserve the last reading if the local runner is temporarily unavailable.
  } finally {
    contextPollBusy = false;
  }
}
function renderRunTimeline(run, data = {}) {
  const list = document.getElementById('runTimeline');
  const state = data.state || {};
  const status = run.status || state.status;
  const terminal = terminalStatuses.has(status);
  const hasHistory = Array.isArray(state.timeline) && state.timeline.length > 0;
  const stage = run.stage || state.stage;
  const steps = hasHistory ? state.timeline.slice(-80) : [{stage}];
  list.replaceChildren();
  for (const [index, step] of steps.entries()) {
    if (!step || typeof step !== 'object') continue;
    const last = index === steps.length - 1;
    const current = last && !terminal && !step.ended_at;
    const interrupted = last && terminal && !step.ended_at;
    const node = document.createElement('li');
    node.className = 'run-step';
    if (current) node.setAttribute('aria-current','step');
    const name = document.createElement('strong');
    name.textContent = stageTitle(step.stage);
    const badge = document.createElement('span');
    badge.className = 'hint step-status';
    const loading = /^(plan|review|post_codex_review|code_attempt_\\d+|test_attempt_\\d+|triage_\\d+)$/.test(step.stage || '');
    badge.textContent = interrupted ? status[0].toUpperCase() + status.slice(1)
      : current ? (step.phase === 'preparing_backup' ? 'Preparing backup'
        : hasHistory && loading && !step.model ? 'Preparing model' : (status === 'starting' ? 'Starting' : 'In progress'))
      : (step.outcome || 'Finished');
    const meta = document.createElement('small');
    if (step.model) meta.append(document.createTextNode(step.model));
    if (step.started_at) {
      if (step.model) meta.append(document.createTextNode(' · '));
      const elapsed = document.createElement('span');
      elapsed.dataset.start = step.started_at;
      elapsed.dataset.end = step.ended_at || (interrupted ? (run.updated_at || state.updated_at || step.started_at) : '');
      meta.appendChild(elapsed);
    } else if (!hasHistory) {
      meta.textContent = 'Stage history is not available yet.';
    }
    node.append(name, badge, meta);
    if (step.fallback_reason) {
      const reason = document.createElement('small');
      reason.textContent = step.fallback_reason;
      node.appendChild(reason);
    }
    if (contextModelStage.test(step.stage || '')) {
      const context = document.createElement('div');
      context.className = 'step-context';
      context.dataset.contextKey = contextStepKey(step.stage, step.started_at, index);
      context.append(document.createElement('small'), document.createElement('progress'));
      paintStepContext(context, interrupted ? {...step, ended_at: true} : step, state.attempt_evidence_required);
      node.appendChild(context);
    }
    list.appendChild(node);
  }
  refreshElapsedTimes();
}
function renderQaReports(data) {
  const entries = data?.qa_reports || [];
  const key = data === undefined ? 'loading' : JSON.stringify(entries);
  if (qaKey === key) return;
  const container = document.getElementById('qaReports');
  container.replaceChildren();
  qaKey = key;
  if (!entries.length) {
    const note = document.createElement('p');
    note.className = 'hint';
    note.textContent = data === undefined ? 'Checking QA evidence...' : 'No QA evidence recorded for this run yet.';
    container.appendChild(note);
    return;
  }
  for (const [index, report] of entries.entries()) {
    const card = document.createElement('details');
    card.className = 'qa-card';
    card.dataset.qaKey = report.key || '';
    card.open = index === 0;
    const heading = document.createElement('summary');
    const status = {verified:'Passed', failed:'Failed', unverified:'Unverified'}[report.status] || 'Not recorded';
    heading.textContent = report.label + ' · ' + status;
    const facts = document.createElement('p');
    facts.className = 'hint';
    const counts = report.status === 'verified' ? report.verified_count + ' passing tests verified'
      : report.observed_count > 0 ? report.observed_count + ' tests detected; pass not verified' : 'No passing test evidence';
    facts.textContent = [report.model, counts, report.runner && 'Runner: ' + report.runner].filter(Boolean).join(' · ');
    card.append(heading, facts);
    if (report.reason) {
      const reason = document.createElement('p');
      reason.textContent = report.reason;
      card.appendChild(reason);
    }
    if (report.output) {
      const output = document.createElement('pre');
      output.textContent = report.output;
      card.appendChild(output);
    }
    container.appendChild(card);
  }
}
const changesControls = Object.fromEntries([
  'timelineTab', 'changesTab', 'timelineView', 'changesView', 'refreshChanges',
  'changesStatus', 'changesDiff', 'lastLocalReview', 'localReviewNote',
  'approveLocalChanges', 'requestLocalChanges', 'publishReviewedDraft', 'localReviewMessage',
].map(id => [id, document.getElementById(id)]));
const {
  timelineTab, changesTab, timelineView, changesView, refreshChanges, changesStatus, changesDiff,
  lastLocalReview, localReviewNote, approveLocalChanges, requestLocalChanges, publishReviewedDraft, localReviewMessage,
} = changesControls;
let changesSnapshot = null;
let changesTicket = 0;
let pendingDecision = false;

function setChangesControls() {
  const ready = changesSnapshot?.decision_allowed && !pendingDecision;
  approveLocalChanges.disabled = !ready;
  requestLocalChanges.disabled = !ready;
  refreshChanges.disabled = pendingDecision;
  const approved = changesSnapshot?.review?.decision === 'approved';
  publishReviewedDraft.hidden = !(approved && changesSnapshot?.publish_waiting && changesSnapshot?.decision_allowed);
  publishReviewedDraft.disabled = pendingDecision;
}
function showReviewedSnapshot(result) {
  lastLocalReview.hidden = !(result.review || result.review_stale);
  if (result.review) {
    const label = result.review.decision === 'approved' ? 'Approved' : 'Changes requested';
    lastLocalReview.textContent = [label + ' locally', result.review.reviewed_at, result.review.note].filter(Boolean).join(' · ');
  } else {
    lastLocalReview.textContent = result.review_stale ? 'Previous decision is for a different snapshot.' : '';
  }
  setChangesControls();
}
function resetChangesView() {
  changesTicket++;
  changesSnapshot = null;
  pendingDecision = false;
  localReviewNote.value = '';
  localReviewMessage.textContent = '';
  changesStatus.textContent = '';
  changesDiff.hidden = true;
  document.getElementById('diffLegend').hidden = true;
  changesDiff.textContent = '';
  lastLocalReview.hidden = true;
  setChangesControls();
}
function showColoredDiff(diff) {
  const fragment = document.createDocumentFragment();
  const lines = diff.split('\\n');
  let hunk = false;
  for (const [index, line] of lines.entries()) {
    const row = document.createElement('span');
    row.className = 'diff-line';
    if (line.startsWith('diff --git ')) {
      hunk = false;
      row.classList.add('diff-header');
    } else if (line.startsWith('@@')) {
      hunk = true;
      row.classList.add('diff-hunk');
    } else if (hunk && line.startsWith('+')) {
      row.classList.add('diff-add');
    } else if (hunk && line.startsWith('-')) {
      row.classList.add('diff-delete');
    } else if (!hunk && (line.startsWith('--- ') || line.startsWith('+++ '))) {
      row.classList.add('diff-header');
    }
    row.textContent = line;
    fragment.appendChild(row);
    if (index < lines.length - 1) fragment.appendChild(document.createTextNode('\\n'));
  }
  changesDiff.replaceChildren(fragment);
  changesDiff.hidden = !diff;
  document.getElementById('diffLegend').hidden = !diff;
}
async function loadChangesView() {
  const run = activeRun;
  if (!run) return;
  const ticket = ++changesTicket;
  changesSnapshot = null;
  pendingDecision = false;
  setChangesControls();
  changesStatus.textContent = 'Loading the local Git diff...';
  changesDiff.hidden = true;
  document.getElementById('diffLegend').hidden = true;
  lastLocalReview.hidden = true;
  try {
    const result = await api('GET', '/api/run-changes/' + encodeURIComponent(run.run_id));
    if (ticket !== changesTicket) return;
    changesSnapshot = result;
    const caveats = [];
    if (result.truncated) caveats.push('Preview capped at 240 KB.');
    if (result.index_only) caveats.push('Unstaged and untracked files are not shown. Review opens after the local commit.');
    if (result.binary_omitted) caveats.push('Binary contents are not shown.');
    if (result.non_utf8_omitted) caveats.push('Some bytes could not be rendered as text.');
    if (!result.diff) caveats.push('No changes to display.');
    if (result.diff && !result.decision_allowed) caveats.push('Review decisions require a complete text diff and a stopped or completed run.');
    changesStatus.textContent = [result.source, result.commit ? result.commit.slice(0,12) : null, ...caveats].filter(Boolean).join(' · ');
    showColoredDiff(result.diff || '');
    showReviewedSnapshot(result);
  } catch (err) {
    if (ticket === changesTicket) changesStatus.textContent = err.message;
  }
}
const detailTabs = [
  ['timeline', timelineTab, timelineView],
  ['changes', changesTab, changesView],
];
function updateRunDetailContext() {
  for (const id of ['detailCard', 'timelineContent', 'changesContent']) {
    document.getElementById(id).hidden = !activeRun;
  }
  for (const id of ['runPanelEmpty', 'changesEmpty']) {
    document.getElementById(id).hidden = Boolean(activeRun);
  }
}
function showRunDetailTab(view) {
  for (const [name, tab, panel] of detailTabs) {
    const selected = name === view;
    tab.setAttribute('aria-selected', String(selected));
    tab.tabIndex = selected ? 0 : -1;
    panel.hidden = !selected;
  }
  if (view === 'changes') loadChangesView();
}
for (const [index, [name, tab]] of detailTabs.entries()) {
  tab.addEventListener('click', () => showRunDetailTab(name));
  tab.addEventListener('keydown', event => {
    const count = detailTabs.length;
    const next = {ArrowRight:(index + 1) % count, ArrowLeft:(index + count - 1) % count, Home:0, End:count - 1}[event.key];
    if (next === undefined) return;
    event.preventDefault();
    const [nextView, nextTab] = detailTabs[next];
    showRunDetailTab(nextView);
    nextTab.focus();
  });
}
refreshChanges.addEventListener('click', () => {
  localReviewMessage.textContent = '';
  loadChangesView();
});
async function recordLocalReview(decision) {
  const run = activeRun;
  const snapshot = changesSnapshot;
  if (!run || !snapshot?.decision_allowed || pendingDecision) return;
  const note = localReviewNote.value.trim();
  if (decision === 'changes_requested' && !note) {
    localReviewMessage.textContent = 'Describe what you want changed.';
    localReviewNote.focus();
    return;
  }
  const ticket = changesTicket;
  pendingDecision = true;
  setChangesControls();
  localReviewMessage.textContent = 'Saving local review...';
  try {
    const result = await api('POST', '/api/run-changes/' + encodeURIComponent(run.run_id) + '/review', {
      decision, note, fingerprint: snapshot.fingerprint,
    });
    if (ticket !== changesTicket) return;
    snapshot.review = result.review;
    snapshot.review_stale = false;
    localReviewMessage.textContent = decision === 'approved'
      ? (snapshot.publish_waiting ? 'Approved locally. Publish separately if you want to send it to GitHub.' : 'Approved locally. Nothing was sent to GitHub.')
      : 'Changes requested locally. No task or publish was started.';
    localReviewNote.value = '';
    showReviewedSnapshot(snapshot);
  } catch (err) {
    if (ticket === changesTicket) localReviewMessage.textContent = err.message;
  } finally {
    if (ticket === changesTicket) {
      pendingDecision = false;
      setChangesControls();
    }
  }
}
approveLocalChanges.addEventListener('click', () => recordLocalReview('approved'));
requestLocalChanges.addEventListener('click', () => recordLocalReview('changes_requested'));
publishReviewedDraft.addEventListener('click', async () => {
  const run = activeRun;
  const snapshot = changesSnapshot;
  if (!run || !snapshot?.publish_waiting || !snapshot.decision_allowed || snapshot.review?.decision !== 'approved' || pendingDecision) return;
  if (!window.confirm('Push commit ' + snapshot.commit.slice(0,12) + ' to ' + snapshot.publish_target + ' and open a draft pull request?')) return;
  const ticket = changesTicket;
  pendingDecision = true;
  setChangesControls();
  try {
    await api('POST', '/api/runs/' + encodeURIComponent(run.run_id) + '/publish', {
      cwd: run.repo_dir, confirm_publish: true, revision: snapshot.fingerprint,
    });
    if (ticket !== changesTicket) return;
    snapshot.publish_waiting = false;
    localReviewMessage.textContent = 'Publication requested. Check the run status for its result.';
    pollStatus();
  } catch (err) {
    if (ticket === changesTicket) localReviewMessage.textContent = err.message;
  } finally {
    if (ticket === changesTicket) {
      pendingDecision = false;
      setChangesControls();
    }
  }
});

async function inspectRun(run, reveal = true, qa = null) {
  if (reveal) pendingQaTarget = qa ? {run:run.run_id, key:qa} : null;
  const ticket = ++detailRequest;
  activeRun = run;
  renderRuns();
  const msg = document.getElementById('detailMessage');
  const resume = document.getElementById('resumeButton');
  updateRunDetailContext();
  const heading = document.getElementById('detailHeading');
  heading.textContent = run.task || run.run_id || 'Run details';
  document.getElementById('detailTitle').textContent = 'Technical details / ' + run.run_id;
  document.getElementById('detailSummary').textContent = [run.status, run.stage, run.branch, run.error].filter(Boolean).join(' / ');
  const out = document.getElementById('detailOut');
  msg.textContent = '';
  const needsScope = run.stage === 'need_scope_expansion';
  const canResume = ['paused', 'stopped'].includes(run.status) && !needsScope;
  resume.textContent = 'Resume run';
  resume.hidden = !canResume;
  resume.onclick = canResume ? () => resumeRun(run) : null;
  if (reveal) {
    resetChangesView();
    showRunDetailTab('timeline');
    out.textContent = 'Loading run details...';
    renderRunTimeline(run);
    renderQaReports();
    setRunPanel(true);
    document.getElementById('runPanelScroll').scrollTop = 0;
    heading.focus({preventScroll:true});
  }
  try {
    const res = await api('GET', '/api/runs/' + encodeURIComponent(run.run_id) + '?cwd=' + encodeURIComponent(run.repo_dir));
    if (ticket !== detailRequest) return;
    if (run.stage === 'publish' && res.state?.publish_state?.review_required) resume.hidden = true;
    if (needsScope && res.state?.status === 'paused') {
      const request = res.state.scope_request;
      const paths = request?.paths;
      if (Array.isArray(paths) && paths.length) {
        msg.textContent = 'Scope request: ' + paths.join(', ') + (request.reason ? ' | ' + request.reason : '');
        resume.textContent = 'Approve these files & resume';
        resume.hidden = false;
        resume.onclick = () => {
          if (window.confirm('Approve only these files for this run?\\n' + paths.join('\\n'))) resumeRun(run, paths);
        };
      }
    }
    renderRunTimeline(run, res);
    renderQaReports(res);
    if (pendingQaTarget?.run === run.run_id && !runPanel.hidden) {
      const target = Array.from(document.querySelectorAll('#qaReports .qa-card'))
        .find(card => card.dataset.qaKey === pendingQaTarget.key);
      pendingQaTarget = null;
      if (target) {
        target.open = true;
        target.scrollIntoView({block:'nearest'});
        target.querySelector('summary').focus({preventScroll:true});
      }
    }
    // Keep evidence in its own readable card instead of duplicating its output here.
    const {qa_reports, ...technical} = res;
    out.textContent = JSON.stringify(technical, null, 2);
  } catch (e) {
    if (ticket !== detailRequest) return;
    if (reveal) renderQaReports({});
    out.textContent = ['starting', 'failed'].includes(run.status)
      ? 'No run artifacts are available yet.'
      : 'Could not read run artifacts: ' + e.message;
  }
}
async function resumeRun(run, approvedScope = null) {
  const msg = document.getElementById('detailMessage');
  const button = document.getElementById('resumeButton');
  if (button.disabled) return;
  resumeBusy = true;
  updateLaunchControls();
  try {
    const res = await api('POST', '/api/runs/' + encodeURIComponent(run.run_id) + '/resume', { cwd: run.repo_dir, ...(approvedScope ? {approve_scope: approvedScope} : {}) });
    if (activeRun?.run_id === run.run_id) {
      msg.textContent = 'Resumed ' + run.run_id + ' (PID ' + res.pid + ')';
      button.hidden = true;
    }
    pollStatus();
  } catch (e) {
    if (activeRun?.run_id === run.run_id) msg.textContent = 'Error: ' + e.message;
    pollStatus();
  } finally {
    resumeBusy = false;
    updateLaunchControls();
  }
}
document.getElementById('composer').addEventListener('submit', event => {
  event.preventDefault();
  launchRun();
});
for (const id of [...Object.values(localRoles).map(id => id + 'Backup'), 'enableCodexChk', 'codexModelInput', 'codexEffortSelect', 'enablePrChk', 'publicRepoConsent']) {
  document.getElementById(id).addEventListener('change', updateComposerHints);
}
document.getElementById('cwdInput').addEventListener('input', updateComposerHints);
updateComposerHints();
pollStatus();
setInterval(pollStatus, 3000);
setInterval(refreshRunContext, 10000);
loadQwenModels();
</script>
</body>
</html>
"""


class QwenTeamUIServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        ui_token: str,
        base_url: str = qwen_agent.DEFAULT_BASE_URL,
        lock_path: Path = qwen_team.GPU_LOCK_PATH,
        stop_latch_path: Path = qwen_team.STOP_LATCH_PATH,
        recent_runs_path: Path = qwen_team.RECENT_RUNS_PATH,
        policy_path: Path = qwen_team.POLICY_PATH,
        context_path: Path = LLAMA_SWAP_CONFIG,
    ):
        self.bound_host = server_address[0]
        self.ui_token = ui_token
        self.base_url = base_url
        self.lock_path = lock_path
        self.stop_latch_path = stop_latch_path
        self.recent_runs_path = recent_runs_path
        self.policy_path = policy_path
        self.context_path = context_path
        self.launch_lock = threading.Lock()
        self.policy_lock = threading.Lock()
        self.active_proc: subprocess.Popen[Any] | None = None
        self.active_project: tuple[str, str] | None = None
        self.project_recovery_file = recent_runs_path.parent.resolve() / ".qwen-team" / "dashboard-project-recovery.json"
        self.project_dashboard_instance = secrets.token_hex(16)
        self._recovery_worker: threading.Thread | None = None
        self.jobs = qwen_job_queue.JobQueue(recent_runs_path.with_suffix(".queue.sqlite3"))
        self._queue_shutdown = threading.Event()
        self._queue_worker: threading.Thread | None = None
        self._vram_cache: tuple[float, dict[str, Any]] = (0.0, {})
        super().__init__(server_address, QwenTeamUIHandler)

    def server_close(self) -> None:
        self._queue_shutdown.set()
        super().server_close()
        if self._queue_worker is not None:
            self._queue_worker.join(timeout=2)
        if self._recovery_worker is not None:
            self._recovery_worker.join(timeout=2)

    def read_project_recovery(self) -> dict:
        return qwen_project_dashboard._optional(self.project_recovery_file)

    def save_project_recovery(self, entry: dict) -> None:
        if self.project_recovery_file.resolve() != self.project_recovery_file:
            raise ValueError("Recovery file must not be redirected.")
        qwen_team.atomic_write_json(self.project_recovery_file, entry)

    def disarm_project_recovery(self, reason: str) -> None:
        entry = self.read_project_recovery()
        if entry.get("armed") is True:
            self.save_project_recovery({**entry, "armed": False, "reason": reason})

    def spawn_project(self, data: dict, manifest: Path):
        cmd = [qwen_team.resolve_python_exe(), "-B", str(Path(__file__).with_name("qwen_milestones.py")),
               str(manifest), "--expect-sha", data["manifest_sha256"]]
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, env=_pipeline_environment(),
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.active_proc = proc
        self.active_project = (data["cwd"], data["project"])

    def start_project_recovery(self) -> None:
        if self.bound_host not in {"127.0.0.1", "localhost", "::1"} or self._recovery_worker is not None:
            return
        self._recovery_worker = threading.Thread(target=self._poll_project_recovery,
                                                name="qwen-project-recovery", daemon=True)
        self._recovery_worker.start()

    def _poll_project_recovery(self) -> None:
        while not self._queue_shutdown.wait(5):
            try:
                self.try_project_recovery()
            except (OSError, ValueError, TypeError, RuntimeError, sqlite3.Error) as exc:
                print(f"Project recovery waiting: {type(exc).__name__}", file=sys.stderr, flush=True)

    def try_project_recovery(self) -> bool:
        with self.launch_lock:
            entry = self.read_project_recovery()
            if not self._project_recovery_ready_to_check(entry):
                return False
        # Infrastructure checks can take seconds; never hold the STOP/UI lock for them.
        if not qwen_agent.is_llama_swap_running(self.base_url):
            return False
        if not qwen_agent.check_docker_sandbox({"runner": "docker", "docker_image":
                                                qwen_project_dashboard.qwen_milestones.IMAGE}).get("ok"):
            return False
        with self.launch_lock:
            if self._queue_shutdown.is_set() or entry != self.read_project_recovery():
                return False
            if not self._project_recovery_ready_to_check(entry):
                return False
            try:
                data, manifest = qwen_project_dashboard.read_project(entry.get("cwd"))
            except (OSError, ValueError, TypeError):
                self.disarm_project_recovery("Project or manifest is no longer available as reviewed.")
                return False
            if (data["manifest_sha256"] != entry.get("manifest_sha256") or data["project"] != entry.get("project")
                    or data["status"] in {"completed", "blocked"}):
                self.disarm_project_recovery("Project completed, blocked, or manifest changed.")
                return False
            if data["current"]:
                step = next((step for step in data["steps"] if step["id"] == data["current"]), None)
                if step is None or step["status"] in {"stopped", "failed", "held", "unverified"}:
                    self.disarm_project_recovery("The interrupted milestone needs manual review.")
                    return False
                if step["status"] == "paused":
                    self.disarm_project_recovery("The paused milestone needs manual review.")
                    return False
            if not qwen_project_dashboard.project_worker_idle(manifest.parent, data["project"]):
                return False
            # One automatic attempt per explicit opt-in. Persist before spawning.
            self.disarm_project_recovery("Automatic recovery used. Select Continue project if needed.")
            try:
                self.spawn_project(data, manifest)
            except OSError:
                self.save_project_recovery({**entry, "armed": False, "reason": "Could not start recovery. Continue manually."})
                return False
            return True

    def _project_recovery_ready_to_check(self, entry: dict) -> bool:
        if entry.get("armed") is not True:
            return False
        if self.stop_latch_path.exists():
            self.disarm_project_recovery("Emergency STOP cancelled automatic project recovery.")
            return False
        if entry.get("owner") == self.project_dashboard_instance:
            return False
        if self.active_proc is not None and self.active_proc.poll() is None:
            return False
        if qwen_agent.inspect_gpu_lock(self.lock_path).get("locked"):
            return False
        # The GPU queue starts paused. If it has already been opened and resumed, honor it.
        if not self.jobs.initialized:
            return True
        queue = self.jobs.snapshot()
        return not (not queue["paused"] and queue["jobs"])

    def ensure_job_queue_locked(self) -> None:
        if self.jobs.initialized:
            return
        def owner_alive(pid: int | None, started: float | None) -> bool:
            if pid is None:
                return False
            current = qwen_agent.get_process_create_time(pid)
            return current is not None and (started is None or (current == started or current == -1))
        self.jobs.initialize(owner_alive)
        self._queue_worker = threading.Thread(target=self._dispatch_jobs, name="qwen-dashboard-queue", daemon=True)
        self._queue_worker.start()

    def _dispatch_jobs(self) -> None:
        while not self._queue_shutdown.wait(1):
            try:
                with self.launch_lock:
                    if self.stop_latch_path.exists():
                        if not self.jobs.snapshot()["paused"]:
                            self.jobs.pause()
                        continue
                    if self.active_proc is not None and self.active_proc.poll() is None:
                        continue
                    if qwen_agent.inspect_gpu_lock(self.lock_path).get("locked"):
                        continue
                    claim = self.jobs.claim(os.getpid(), qwen_agent.get_process_create_time(os.getpid()))
                    if claim is None:
                        continue
                    ident, entry = claim
                    try:
                        self._spawn_queued_job(ident, entry)
                    except (OSError, ValueError, RuntimeError):
                        self.jobs.finish(ident, launched=False)
            except sqlite3.Error:
                # Never launch without a persisted claim; retry only the poll.
                continue

    def _spawn_queued_job(self, ident: str, entry: dict[str, Any]) -> None:
        entry = _queue_run_settings(entry, trusted=True)
        # Hold the persistent claim until the child exits, including its preflight window.
        rid = qwen_team.validate_run_id("queue-" + ident)
        cwd, task = entry["cwd"], entry["task"]
        cmd = [qwen_team.resolve_python_exe(), str(Path(__file__).resolve().parent / "qwen_team.py"),
               "run", "--run-id", rid, "--prompt=" + task, "--cwd=" + cwd, "--local-only", "--no-pr"]
        if entry["qwen_models"]:
            cmd += ["--qwen-models", json.dumps(entry["qwen_models"], separators=(",", ":"))]
        if entry["qwen_fallbacks"]:
            cmd += ["--qwen-fallbacks", json.dumps(entry["qwen_fallbacks"], separators=(",", ":"))]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                stdin=subprocess.DEVNULL, env=_pipeline_environment())
        self.active_proc = proc
        def watch() -> None:
            try:
                QwenTeamUIHandler._watch_launched_run(proc, rid, cwd, task, self.recent_runs_path)
            finally:
                try:
                    self.jobs.finish(ident, launched=True)
                except sqlite3.Error:
                    # If the claim cannot be cleared, leave it in place rather than risk a replay.
                    pass
        threading.Thread(target=watch, daemon=True).start()

    def get_cached_vram(self) -> dict[str, Any]:
        now = time.monotonic()
        ts, val = self._vram_cache
        if now - ts < 5.0 and val:
            return val
        fresh = qwen_agent._query_gpu_vram()
        self._vram_cache = (now, fresh)
        return fresh


def _queue_run_settings(body: dict[str, Any], *, trusted: bool = False) -> dict[str, Any]:
    cwd, task = body.get("cwd"), body.get("task")
    if not isinstance(cwd, str) or not 1 <= len(cwd.strip()) <= 500 or qwen_agent.is_unc_path(cwd):
        raise ValueError("Enter a valid local repository path.")
    if not isinstance(task, str) or not 1 <= len(task.strip()) <= 4000 or "\x00" in task:
        raise ValueError("Enter a task of 1–4,000 characters.")
    if not trusted and any(body.get(k) for k in ("enable_codex", "enable_pr", "start_codex", "public_repo_confirmed", "public_repo_query", "no_worktree")):
        raise ValueError("Queued runs are local only. Turn off Cloud Codex, GitHub publishing and public search before queueing.")
    root = Path(cwd).resolve()
    if not root.is_dir() or qwen_agent.is_unc_path(str(root)):
        raise ValueError("Enter a valid local repository path.")
    routing_validator = getattr(qwen_team, "validate_qwen_routing", None)
    if routing_validator is not None:
        models, fallbacks = routing_validator(body.get("qwen_models"), body.get("qwen_fallbacks"), require_installed=True)
    else:
        models = qwen_team.validate_qwen_models(body.get("qwen_models"), require_installed=True)
        fallbacks = {}
        if body.get("qwen_fallbacks"):
            raise ValueError("Backup model options are not installed.")
    return {"cwd": str(root), "task": task.strip(), "qwen_models": models, "qwen_fallbacks": fallbacks}


def _pipeline_environment() -> dict[str, str]:
    """Keep manual integration opt-ins and the dashboard's token out of run children."""
    blocked = {qwen_integrations.GITHUB_TOKEN_ENV, "QWEN_GITHUB_MCP_ENABLED", "QWEN_SEARXNG_ENABLED"}
    env = {k: v for k, v in os.environ.items() if k.upper() not in blocked}
    env[qwen_team.DASHBOARD_REVIEW_ENV] = "1"
    return env


class QwenTeamUIHandler(BaseHTTPRequestHandler):
    server: QwenTeamUIServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _allowed_hosts(self) -> set[str]:
        port = self.server.server_address[1]
        host = self.server.bound_host
        hosts = {f"{host}:{port}"}
        if host == "127.0.0.1":
            hosts.add(f"localhost:{port}")
        return hosts

    def _allowed_origins(self) -> set[str]:
        return {f"http://{h}" for h in self._allowed_hosts()}

    def _send_json(self, code: int, obj: Any) -> None:
        raw = (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_html(self, code: int, html: str) -> None:
        raw = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _check_host_header(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in {h.lower() for h in self._allowed_hosts()}:
            self._send_json(403, {"error": f"Forbidden Host header: {host}"})
            return False
        return True

    def _has_valid_token(self) -> bool:
        token = (self.headers.get("X-Qwen-Token") or "").strip()
        if not token:
            auth = (self.headers.get("Authorization") or "").strip()
            if auth.lower().startswith("bearer "):
                token = auth[7:].strip()
        return bool(token and hmac.compare_digest(token, self.server.ui_token))

    def _check_mutation_security(self) -> tuple[bool, dict[str, Any]]:
        if not self._check_host_header():
            return False, {}

        origin = (self.headers.get("Origin") or "").strip()
        if origin and origin.lower() not in {o.lower() for o in self._allowed_origins()}:
            self._send_json(403, {"error": f"Forbidden Origin: {origin}"})
            return False, {}

        if not self._has_valid_token():
            self._send_json(403, {"error": "Invalid or missing X-Qwen-Token"})
            return False, {}

        ctype = (self.headers.get("Content-Type") or "").strip().lower()
        if not ctype.startswith("application/json"):
            self._send_json(415, {"error": "Content-Type must be application/json"})
            return False, {}

        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_json(400, {"error": "Invalid Content-Length"})
            return False, {}
        if length < 0 or length > 1_048_576:
            self._send_json(413, {"error": "Request body too large or invalid Content-Length"})
            return False, {}
        body_raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(body_raw.decode("utf-8") or "{}")
            if not isinstance(body, dict):
                raise ValueError("JSON body must be an object")
        except Exception as exc:
            self._send_json(400, {"error": f"Invalid JSON body: {exc}"})
            return False, {}

        for k, v in body.items():
            if isinstance(v, str) and qwen_agent.is_unc_path(v):
                self._send_json(400, {"error": f"UNC path blocked in field '{k}'"})
                return False, {}

        return True, body

    def _resolve_opt_in_flags(self, body: dict[str, Any]) -> tuple[bool, bool]:
        """Resolve (local_only, no_pr) with safe defaults: Local-only=True, No-PR=True."""
        if "enable_codex" in body:
            enable_codex = bool(body.get("enable_codex"))
        elif "local_only" in body:
            enable_codex = not bool(body.get("local_only"))
        else:
            enable_codex = False

        if "enable_pr" in body:
            enable_pr = bool(body.get("enable_pr"))
        elif "no_pr" in body:
            enable_pr = not bool(body.get("no_pr"))
        else:
            enable_pr = False

        return (not enable_codex), (not enable_pr)

    @staticmethod
    def _watch_launched_run(
        proc: subprocess.Popen[Any],
        run_id: str,
        cwd: str,
        task: str,
        recent_path: Path,
    ) -> None:
        """Record a Failed entry with reason in Recent Runs if the launched process exits non-zero (e.g. preflight failure)."""
        try:
            out_bytes, err_bytes = proc.communicate()
        except Exception as exc:
            out_bytes, err_bytes = b"", str(exc).encode("utf-8", errors="replace")
        rc = proc.returncode if proc.returncode is not None else -1
        if rc == 0:
            return

        # Extract structured error from stdout JSON or stderr text
        err_msg = ""
        intentional_status = None
        out_text = (out_bytes or b"").decode("utf-8", errors="replace").strip()
        err_text = (err_bytes or b"").decode("utf-8", errors="replace").strip()
        if out_text:
            try:
                parsed = json.loads(out_text)
                if isinstance(parsed, dict):
                    if parsed.get("error"):
                        err_msg = str(parsed["error"])
                    if parsed.get("run_id") == run_id and parsed.get("status") in ("paused", "stopped"):
                        intentional_status = parsed["status"]
            except Exception:
                pass
        if not err_msg:
            err_msg = (err_text or out_text or f"Process exited with code {rc}").splitlines()[-1][:400]

        # Preserve the stage actually reached if a child exits unexpectedly.
        last = {}
        try:
            items = json.loads(recent_path.read_text(encoding="utf-8"))
            if isinstance(items, list):
                last = next((i for i in items if isinstance(i, dict) and i.get("run_id") == run_id), {})
        except (OSError, ValueError):
            pass
        if intentional_status is not None and last.get("status") == intentional_status:
            return
        if not (last.get("status") == "failed" and last.get("error")):
            qwen_team._update_recent_runs(
                {
                    "run_id": run_id,
                    "repo_dir": str(Path(cwd).resolve()) if cwd else "",
                    "workspace_dir": last.get("workspace_dir") or (str(Path(cwd).resolve()) if cwd else ""),
                    "branch": last.get("branch", ""),
                    "status": "failed",
                    "stage": last.get("stage") or "preflight",
                    "task": task[:160],
                    "pr_url": last.get("pr_url"),
                    "verification_status": last.get("verification_status", ""),
                    "error": err_msg,
                    "updated_at": qwen_team._utc_now(),
                },
                recent_path=recent_path,
            )

    def _reject_blocked_launch(self) -> bool:
        # launch_lock also covers writes to the STOP latch.
        if self.server.stop_latch_path.exists():
            self._send_json(423, {"error": "Emergency STOP is active. Select Clear STOP before launching work."})
            return True
        if self._is_busy():
            self._send_json(409, {"error": "GPU or pipeline is currently busy"})
            return True
        return False

    def _is_busy(self) -> bool:
        if self.server.active_proc is not None and self.server.active_proc.poll() is None:
            return True
        lock_info = qwen_agent.inspect_gpu_lock(self.server.lock_path)
        return bool(lock_info.get("locked"))

    def _local_project_request(self) -> bool:
        local = {"127.0.0.1", "localhost", "::1"}
        if (self.client_address[0] not in local or self.server.bound_host not in local
                or not self._has_valid_token()):
            self._send_json(403, {"error": "Projects require the authenticated local dashboard."})
            return False
        return True

    def _project_active(self, data: dict) -> bool:
        proc = self.server.active_proc
        return (self.server.active_project == (data["cwd"], data["project"])
                and proc is not None and proc.poll() is None)

    def do_GET(self) -> None:  # noqa: N802
        if not self._check_host_header():
            return

        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        for k, vals in qs.items():
            for v in vals:
                if qwen_agent.is_unc_path(v):
                    self._send_json(400, {"error": f"UNC path blocked in query param '{k}'"})
                    return

        if parsed.path in ("/api/projects/recent", "/api/projects/detail"):
            if not self._local_project_request():
                return
            if parsed.path.endswith("/recent"):
                roots = qwen_project_dashboard.recent_project_roots(self.server.recent_runs_path)
                try:
                    root = self.server.read_project_recovery().get("cwd")
                    if isinstance(root, str) and root not in roots:
                        roots.insert(0, root)
                except (OSError, ValueError):
                    pass
                self._send_json(200, {"roots": roots[:12]})
                return
            try:
                data, _ = qwen_project_dashboard.read_project((qs.get("cwd") or [""])[0].strip())
            except FileNotFoundError:
                self._send_json(404, {"error": "No milestones.json in that repository."})
                return
            except (OSError, ValueError, TypeError) as exc:
                self._send_json(400, {"error": str(exc)})
                return
            data["active"] = self._project_active(data)
            if not data["active"] and data["status"] == "running":
                # A persisted "running" row is not proof a worker survived the restart.
                if qwen_project_dashboard.project_worker_idle(Path(data["cwd"]), data["project"]):
                    data["status"] = "interrupted"
                    data["reason"] = "Local project worker exited before reaching the next verified checkpoint."
                else:
                    data["active"] = True
            try:
                recovery = self.server.read_project_recovery()
                if (recovery.get("cwd"), recovery.get("manifest_sha256")) == (data["cwd"], data["manifest_sha256"]):
                    data["recovery_armed"] = recovery.get("armed") is True and data["status"] not in {"completed", "blocked"}
                    data["recovery_pending"] = data["recovery_armed"] and recovery.get("owner") != self.server.project_dashboard_instance
                    if data["recovery_pending"] and not data["active"]:
                        data["reason"] = "Recovery waiting for local Qwen, Docker and an idle GPU. Continue manually to override."
                        data["status"] = "waiting"
                    elif not data["reason"] and not data["active"] and data["status"] not in {"completed", "blocked"}:
                        data["reason"] = recovery.get("reason", "")
            except (OSError, ValueError):
                pass
            self._send_json(200, data)
            return

        if parsed.path == "/":
            model_opts = "\n          ".join(
                f'<option value="{slug}">{label}</option>' for slug, label in qwen_team.RECOMMENDED_CODEX_MODELS
            )
            # Only embed ui_token automatically on loopback; remote binds must supply token out-of-band
            embed_token = self.server.ui_token if self.server.bound_host in ("127.0.0.1", "localhost", "::1") else ""
            safe_token_json = json.dumps(embed_token).replace("</", "<\\/")
            html = DASHBOARD_HTML.replace("__QWEN_TOKEN_JSON__", safe_token_json).replace(
                "__CODEX_MODEL_OPTIONS__", model_opts
            )
            self._send_html(200, html)
            return

        if parsed.path == "/api/performance":
            if not self._has_valid_token() or self.client_address[0] not in ("127.0.0.1", "::1"):
                self._send_json(403, {"error": "Performance is only available from the local dashboard."})
                return
            self._send_json(200, qwen_performance.snapshot())
            return

        if parsed.path == "/api/job-queue":
            if not self._has_valid_token():
                self._send_json(403, {"error": "Invalid or missing X-Qwen-Token"})
                return
            try:
                with self.server.launch_lock:
                    self.server.ensure_job_queue_locked()
                    result = self.server.jobs.snapshot()
            except sqlite3.Error:
                self._send_json(503, {"error": "The local queue could not be read."})
                return
            self._send_json(200, result)
            return

        if parsed.path == "/api/tools/catalog":
            if not self._has_valid_token():
                self._send_json(403, {"error": "Invalid or missing X-Qwen-Token"})
                return
            self._send_json(200, {"tools": qwen_integrations.catalog()})
            return

        if parsed.path == "/api/qwen-contexts":
            try:
                _, result = _context_config(self.server.context_path)
            except (OSError, ValueError) as exc:
                self._send_json(400, {"error": str(exc) if isinstance(exc, ValueError) else "Cannot read llama-swap config"})
                return
            self._send_json(200, result)
            return

        if parsed.path == "/api/qwen-models":
            self._send_json(200, {
                "defaults": {
                    role: qwen_agent.MODEL_PROFILES[profile]["alias"]
                    for role, profile in qwen_team.QWEN_ROLE_DEFAULTS.items()
                },
                "default_ids": qwen_team.QWEN_ROLE_DEFAULTS,
                "models": [
                    {"id": profile, "name": model["alias"], "installed": qwen_agent.is_profile_installed(profile)}
                    for profile, model in qwen_agent.MODEL_PROFILES.items()
                ],
            })
            return

        if parsed.path == "/api/status":
            swap_models = qwen_agent.get_llama_swap_running_models(self.server.base_url, timeout=1)
            recent: list[dict[str, Any]] = []
            if self.server.recent_runs_path.exists():
                try:
                    loaded = json.loads(self.server.recent_runs_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, list):
                        recent = loaded[:20]
                except Exception:
                    pass
            with self.server.policy_lock:
                policy = qwen_team.load_policy(self.server.policy_path)
            sbx = policy.get("sandbox") if isinstance(policy.get("sandbox"), dict) else {}
            self._send_json(
                200,
                {
                    "vram": self.server.get_cached_vram(),
                    "llama_swap_running": swap_models is not None,
                    "running_models": swap_models or [],
                    "gpu_lock": qwen_agent.inspect_gpu_lock(self.server.lock_path),
                    "stop_latch": self.server.stop_latch_path.exists(),
                    "sandbox": {
                        "runner": str(sbx.get("runner") or "os").strip().lower(),
                        "docker_image": str(sbx.get("docker_image") or "").strip(),
                    },
                    "recent_runs": recent,
                },
            )
            return

        if parsed.path.startswith("/api/run-changes/"):
            if not self._has_valid_token():
                self._send_json(403, {"error": "Invalid or missing X-Qwen-Token"})
                return
            run_id = urllib.parse.unquote(parsed.path[len("/api/run-changes/"):])
            try:
                preview, _ = qwen_run_changes.preview(self.server.recent_runs_path, run_id)
                self._send_json(200, preview)
            except LookupError as exc:
                self._send_json(404, {"error": str(exc)})
            except (OSError, RuntimeError, ValueError) as exc:
                self._send_json(400, {"error": str(exc)})
            return

        if parsed.path == "/api/run-search":
            if not self._has_valid_token():
                self._send_json(403, {"error": "Invalid or missing X-Qwen-Token"})
                return
            query = (qs.get("q") or [""])[0].strip()
            if len(query) > 200:
                self._send_json(400, {"error": "Search query is too long"})
                return
            self._send_json(200, {"matches": _search_recent_runs(self.server.recent_runs_path, query)})
            return

        if parsed.path.startswith("/api/runs/"):
            if not self._has_valid_token():
                self._send_json(403, {"error": "Invalid or missing X-Qwen-Token"})
                return
            raw_run_id = urllib.parse.unquote(parsed.path[len("/api/runs/") :]).strip("/")
            try:
                run_id = qwen_team.validate_run_id(raw_run_id)
            except ValueError:
                self._send_json(400, {"error": "Invalid run_id"})
                return
            cwd = (qs.get("cwd") or [""])[0].strip()
            if not cwd:
                self._send_json(400, {"error": "Missing cwd query parameter"})
                return
            run_dir = Path(cwd).resolve() / ".qwen-team" / "runs" / run_id
            if not run_dir.exists():
                self._send_json(404, {"error": f"Run not found: {run_id}"})
                return
            if qs.get("view") == ["context"]:
                state = _read_run_object(run_dir / "state.json") or {}
                rows = state.get("timeline")
                timeline = [
                    {key: row[key] for key in ("stage", "started_at", "ended_at", "model", "context") if key in row}
                    if isinstance(row, dict) else None
                    for row in (rows[-80:] if isinstance(rows, list) else [])
                ]
                self._send_json(200, {"timeline": timeline, "runner_owned": state.get("attempt_evidence_required") is True})
                return
            detail: dict[str, Any] = {"run_id": run_id, "run_dir": str(run_dir)}
            for name in ("state", "plan", "review", "codex_result"):
                data = _read_run_object(run_dir / f"{name}.json")
                if data:
                    detail[name] = data
            detail["qa_reports"] = _qa_reports(run_dir)
            pr_body = run_dir / "pr_body.md"
            if pr_body.exists():
                detail["pr_body"] = pr_body.read_text(encoding="utf-8", errors="replace")
            audit = run_dir / "audit.jsonl"
            if audit.exists():
                detail["audit_tail"] = _audit_tail(audit)
            diffs = sorted(p.name for p in run_dir.glob("*.diff"))
            detail["diffs"] = diffs
            self._send_json(200, detail)
            return

        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:  # noqa: N802
        ok, body = self._check_mutation_security()
        if not ok:
            return
        parsed = urllib.parse.urlparse(self.path)

        if parsed.path.startswith("/api/run-changes/") and parsed.path.endswith("/review"):
            run_id = urllib.parse.unquote(parsed.path[len("/api/run-changes/"):-len("/review")])
            with self.server.launch_lock:
                if self._is_busy():
                    self._send_json(409, {"error": "Wait for the active run before saving a review."})
                    return
                try:
                    review = qwen_run_changes.save_decision(self.server.recent_runs_path, run_id, body)
                    self._send_json(200, {"review": review})
                except LookupError as exc:
                    self._send_json(404, {"error": str(exc)})
                except RuntimeError as exc:
                    self._send_json(409, {"error": str(exc)})
                except (OSError, ValueError) as exc:
                    self._send_json(400, {"error": str(exc)})
            return

        if parsed.path == "/api/tools/code":
            try:
                result = qwen_local_search.search_tracked_code(body.get("cwd"), body.get("query"))
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
                return
            self._send_json(200, result)
            return

        if parsed.path == "/api/tools/lookup":
            if self.server.bound_host not in ("127.0.0.1", "localhost", "::1"):
                self._send_json(403, {"error": "Manual integrations are only available on loopback."})
                return
            if body.get("confirmed") is not True or not isinstance(body.get("arguments"), dict) or not isinstance(body.get("tool"), str):
                self._send_json(400, {"error": "Choose a tool and explicitly confirm this lookup."})
                return
            try:
                result = qwen_integrations.run_lookup(body["tool"], body["arguments"], confirmed=True)
            except qwen_integrations.IntegrationError as exc:
                self._send_json(400, {"error": str(exc)})
                return
            self._send_json(200, result)
            return

        if parsed.path == "/api/job-queue":
            if self.server.bound_host not in ("127.0.0.1", "localhost", "::1"):
                self._send_json(403, {"error": "Queue changes are only available from the local dashboard."})
                return
            try:
                with self.server.launch_lock:
                    self.server.ensure_job_queue_locked()
                    action = body.get("action")
                    if action == "enqueue":
                        self.server.jobs.enqueue(_queue_run_settings(body))
                    elif action == "pause":
                        self.server.jobs.pause()
                    elif action == "resume":
                        if self.server.stop_latch_path.exists():
                            self._send_json(423, {"error": "Clear Emergency STOP before resuming queued work."})
                            return
                        self.server.jobs.pause(False)
                    elif action in ("cancel", "up", "down"):
                        ident = body.get("id")
                        if not isinstance(ident, str) or not re.fullmatch(r"[a-f0-9]{32}", ident):
                            raise ValueError("Invalid queued job.")
                        self.server.jobs.mutate(ident, action)
                    else:
                        raise ValueError("Unknown queue action.")
                    result = self.server.jobs.snapshot()
            except (OSError, ValueError) as exc:
                self._send_json(400, {"error": str(exc)})
                return
            except sqlite3.Error:
                self._send_json(503, {"error": "The local queue could not be changed."})
                return
            self._send_json(200, result)
            return

        if parsed.path == "/api/stop":
            with self.server.launch_lock:
                if self.server.jobs.initialized:
                    try:
                        self.server.jobs.pause()
                    except sqlite3.Error:
                        # STOP must still latch if the queue database is unavailable.
                        pass
                qwen_team.atomic_write_text(self.server.stop_latch_path, f"STOP set via UI at {qwen_team._utc_now()}\n")
                try:
                    self.server.disarm_project_recovery("Emergency STOP cancelled automatic project recovery.")
                except (OSError, ValueError):
                    pass  # The latch still blocks all recovery and cannot be cleared until disarmed.
            self._send_json(200, {"stop_latch": True})
            return

        if parsed.path == "/api/sandbox":
            raw_runner = body.get("runner")
            runner = raw_runner.strip().lower() if isinstance(raw_runner, str) else ""
            if runner not in ("os", "docker"):
                self._send_json(400, {"error": "sandbox.runner must be 'os' or 'docker'"})
                return
            img_clean: str | None = None
            if "docker_image" in body:
                image = body.get("docker_image")
                if not isinstance(image, str):
                    self._send_json(400, {"error": "sandbox.docker_image must be a string"})
                    return
                img_clean = image.strip()
                if not img_clean or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@-]*", img_clean):
                    self._send_json(400, {"error": "sandbox.docker_image must name an approved local image"})
                    return
            with self.server.policy_lock:
                policy = qwen_team.load_policy(self.server.policy_path)
                current = policy.get("sandbox")
                candidate = dict(current) if isinstance(current, dict) else {}
            if img_clean is not None:
                candidate["docker_image"] = img_clean
            candidate["runner"] = runner
            if runner == "docker":
                if not str(candidate.get("docker_image") or "").strip():
                    self._send_json(400, {"error": "sandbox.docker_image must name an approved local image"})
                    return
                # Probe Docker readiness outside policy_lock so GET /api/status polls never stall.
                readiness = qwen_agent.check_docker_sandbox(candidate)
                if not readiness["ok"]:
                    self._send_json(400, {"error": readiness["error"]})
                    return
            with self.server.policy_lock:
                policy = qwen_team.load_policy(self.server.policy_path)
                current = policy.get("sandbox")
                sbx = dict(current) if isinstance(current, dict) else {}
                if img_clean is not None:
                    sbx["docker_image"] = img_clean
                sbx["runner"] = runner
                policy["sandbox"] = sbx
                try:
                    qwen_team.atomic_write_json(self.server.policy_path, policy)
                except OSError:
                    self._send_json(500, {"error": "Could not write the local sandbox policy"})
                    return
            self._send_json(200, {"sandbox": sbx})
            return

        if parsed.path == "/api/qwen-contexts":
            with self.server.policy_lock:
                try:
                    raw, current = _context_config(self.server.context_path)
                    if body.get("revision") != current["revision"]:
                        self._send_json(409, {"error": "Settings are out of date; no changes were saved"})
                        return
                    _save_context_config(self.server.context_path, raw, body.get("values"))
                    _, result = _context_config(self.server.context_path)
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                except (OSError, subprocess.TimeoutExpired):
                    self._send_json(500, {"error": "Could not validate or save llama-swap config"})
                    return
            self._send_json(200, result)
            return

        if parsed.path == "/api/projects/start":
            if not self._local_project_request():
                return
            with self.server.launch_lock:
                try:
                    data, manifest = qwen_project_dashboard.read_project(str(body.get("cwd") or "").strip())
                except FileNotFoundError:
                    self._send_json(404, {"error": "No milestones.json in that repository."})
                    return
                except (OSError, ValueError, TypeError) as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                if data["manifest_sha256"] != body.get("manifest_sha256"):
                    self._send_json(409, {"error": "The manifest changed. Open the project again before starting."})
                    return
                if self._reject_blocked_launch():
                    return
                if data["status"] in {"completed", "blocked"}:
                    self._send_json(409, {"error": "This project is not waiting for work."})
                    return
                if self.server.jobs.initialized:
                    try:
                        jobs = self.server.jobs.snapshot()
                    except sqlite3.Error:
                        self._send_json(503, {"error": "GPU queue is unavailable."})
                        return
                    if not jobs["paused"] and jobs["jobs"]:
                        self._send_json(409, {"error": "The GPU queue already has work. Wait or pause the queue first."})
                        return
                auto = body.get("auto_resume", False)
                if type(auto) is not bool:
                    self._send_json(400, {"error": "auto_resume must be a boolean."})
                    return
                if not qwen_project_dashboard.project_worker_idle(manifest.parent, data["project"]):
                    self._send_json(409, {"error": "This project already has an active worker."})
                    return
                try:
                    old = self.server.read_project_recovery()
                    same = (old.get("cwd"), old.get("project")) == (data["cwd"], data["project"])
                    if auto:
                        if old.get("armed") is True and not same:
                            try:
                                prior, _ = qwen_project_dashboard.read_project(old.get("cwd"))
                            except (OSError, ValueError, TypeError):
                                prior = {}
                            if ((prior and prior["status"] not in {"completed", "blocked"})
                                    or (not prior and old.get("owner") == self.server.project_dashboard_instance)):
                                self._send_json(409, {"error": "Another project has automatic recovery enabled."})
                                return
                        self.server.save_project_recovery({
                            "cwd": data["cwd"], "project": data["project"], "manifest_sha256": data["manifest_sha256"],
                            "owner": self.server.project_dashboard_instance, "armed": True,
                        })
                    elif same:
                        self.server.disarm_project_recovery("Automatic recovery disabled by manual start.")
                    try:
                        self.server.spawn_project(data, manifest)
                    except OSError:
                        if auto:
                            self.server.disarm_project_recovery("Could not start the local project worker.")
                        raise
                except (OSError, ValueError):
                    self._send_json(500, {"error": "Could not save recovery preferences or start the local project worker."})
                    return
                data["active"] = True
                data["recovery_armed"] = auto
                self._send_json(202, data)
            return

        if parsed.path == "/api/doctor":
            cwd = str(body.get("cwd") or "").strip()
            if not cwd:
                self._send_json(400, {"error": "Missing cwd"})
                return
            local_only, no_pr = self._resolve_opt_in_flags(body)
            with self.server.policy_lock:
                effective_policy = qwen_team.load_policy(self.server.policy_path)
            try:
                models, fallbacks = qwen_team.validate_qwen_routing(body.get("qwen_models"), body.get("qwen_fallbacks"))
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
                return
            res = qwen_team.run_doctor(
                cwd,
                qwen_models=models,
                qwen_fallbacks=fallbacks,
                check_remote=not no_pr,
                read_only_lock=True,
                base_url=self.server.base_url,
                local_only=local_only,
                no_pr=no_pr,
                lock_path=self.server.lock_path,
                policy=effective_policy,
            )
            self._send_json(200, res)
            return

        if parsed.path == "/api/runs":
            cwd = str(body.get("cwd") or "").strip()
            task = str(body.get("task") or "").strip()
            if not cwd or not task:
                self._send_json(400, {"error": "Both cwd and task are required"})
                return
            local_only, no_pr = self._resolve_opt_in_flags(body)
            if body.get("start_codex") and local_only:
                self._send_json(400, {"error": "start_codex requires enable_codex=true (local_only=false)"})
                return
            try:
                public_query = qwen_public_repo.validate_public_query(body.get("public_repo_query"))
                if public_query and (body.get("public_repo_confirmed") is not True or self.server.bound_host not in ("127.0.0.1","localhost","::1")):
                    raise ValueError("Public GitHub search requires explicit approval from the local dashboard.")
                if body.get("public_repo_confirmed") is True and not public_query:
                    raise ValueError("Enter public keywords to approve a GitHub search.")
                codex_model = qwen_team.validate_codex_model(body.get("codex_model"))
                codex_effort = qwen_team.validate_codex_effort(body.get("codex_reasoning_effort"))
                qwen_models, qwen_fallbacks = qwen_team.validate_qwen_routing(
                    body.get("qwen_models"), body.get("qwen_fallbacks"), require_installed=True,
                )
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
                return
            with self.server.launch_lock:
                if self._reject_blocked_launch():
                    return
                py = qwen_team.resolve_python_exe()
                rid = time.strftime("%Y%m%d-%H%M%S") + "-" + hashlib.sha1(task.encode("utf-8")).hexdigest()[:6]
                cmd = [py, str(Path(__file__).resolve().parent / "qwen_team.py"), "run", "--run-id", rid, "-p", task, "--cwd", cwd]
                if not local_only:
                    cmd.append("--enable-codex")
                else:
                    cmd.append("--local-only")
                if not no_pr:
                    cmd.append("--enable-pr")
                else:
                    cmd.append("--no-pr")
                if body.get("start_codex"):
                    cmd.append("--start-codex")
                if body.get("no_worktree"):
                    cmd.append("--no-worktree")
                if codex_model:
                    cmd += ["--codex-model", codex_model]
                if codex_effort:
                    cmd += ["--codex-reasoning", codex_effort]
                if qwen_models:
                    cmd += ["--qwen-models", json.dumps(qwen_models, separators=(",", ":"))]
                if qwen_fallbacks:
                    cmd += ["--qwen-fallbacks", json.dumps(qwen_fallbacks, separators=(",", ":"))]
                if public_query:
                    cmd.append("--public-repo-query=" + public_query)
                qwen_team._update_recent_runs(
                    {
                        "run_id": rid,
                        "repo_dir": str(Path(cwd).resolve()),
                        "workspace_dir": str(Path(cwd).resolve()),
                        "branch": "",
                        "status": "starting",
                        "stage": "preflight",
                        "task": task[:160],
                        "pr_url": None,
                        "verification_status": "",
                        "error": "",
                        "updated_at": qwen_team._utc_now(),
                    },
                    recent_path=self.server.recent_runs_path,
                )
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, env=_pipeline_environment())
                self.server.active_proc = proc
                threading.Thread(
                    target=self._watch_launched_run,
                    args=(proc, rid, cwd, task, self.server.recent_runs_path),
                    daemon=True,
                ).start()
                self._send_json(
                    202,
                    {
                        "run_id": rid,
                        "pid": proc.pid,
                        "status": "launched",
                        "local_only": local_only,
                        "no_pr": no_pr,
                        "qwen_models": qwen_models,
                        "qwen_fallbacks": qwen_fallbacks,
                    },
                )
            return

        if parsed.path.startswith("/api/runs/") and parsed.path.endswith("/publish"):
            cwd = str(body.get("cwd") or "").strip()
            revision = body.get("revision")
            if (self.server.bound_host not in ("127.0.0.1", "localhost", "::1")
                    or body.get("confirm_publish") is not True or not cwd
                    or not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{64}", revision)):
                self._send_json(400, {"error":"An approved revision and explicit local publish confirmation are required."})
                return
            try:
                raw = urllib.parse.unquote(parsed.path[len("/api/runs/"):-len("/publish")]).strip("/")
                rid = qwen_team.validate_run_id(raw)
                repo = Path(cwd).resolve()
            except (OSError, ValueError):
                self._send_json(400, {"error":"Invalid run or repository."})
                return
            with self.server.launch_lock:
                if self._reject_blocked_launch():
                    return
                run_dir = repo / ".qwen-team" / "runs" / rid
                state = _read_run_object(run_dir / "state.json")
                pub = state.get("publish_state")
                if (state.get("status") not in ("paused", "stopped") or state.get("stage") != "publish"
                        or not isinstance(pub, dict) or not pub.get("review_required") or not pub.get("review_target")):
                    self._send_json(409, {"error":"This run is not ready for reviewed GitHub publishing."})
                    return
                from qwen_run_changes import has_matching_approval

                review = _read_run_object(run_dir / "human_review.json")
                if (review.get("fingerprint") != revision
                        or not has_matching_approval(repo, run_dir, str(state.get("base_sha") or ""), str(pub.get("committed_sha") or ""))):
                    self._send_json(409, {"error":"Approve the current Changes preview before publishing."})
                    return
                cmd = [qwen_team.resolve_python_exe(), str(Path(__file__).resolve().parent / "qwen_team.py"),
                       "resume", "--run-id", rid, "--cwd", cwd, "--reviewed-publish-revision", revision]
                proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        stdin=subprocess.DEVNULL, env=_pipeline_environment())
                self.server.active_proc = proc
                self._send_json(202, {"run_id":rid, "status":"publish_requested"})
            return

        if parsed.path.startswith("/api/runs/") and parsed.path.endswith("/resume"):
            raw_run_id = urllib.parse.unquote(parsed.path[len("/api/runs/") : -len("/resume")]).strip("/")
            cwd = str(body.get("cwd") or "").strip()
            try:
                run_id = qwen_team.validate_run_id(raw_run_id)
            except ValueError:
                self._send_json(400, {"error": "Invalid run_id"})
                return
            if not cwd:
                self._send_json(400, {"error": "run_id and cwd are required"})
                return
            approved = body.get("approve_scope")
            if approved is not None and (not isinstance(approved, list) or not 1 <= len(approved) <= 8
                  or any(not isinstance(name, str) or not name or len(name) > 240 for name in approved)):
                self._send_json(400, {"error": "Approval requires 1–8 exact path strings."})
                return
            state = _read_run_object(Path(cwd).resolve() / ".qwen-team" / "runs" / run_id / "state.json") or {}
            pending = (state.get("scope_request") or {}).get("paths")
            if state.get("stage") == "need_scope_expansion":
                if not approved or sorted(approved) != sorted(pending or []):
                    self._send_json(409, {"error": "Approve the exact pending file paths before resuming."})
                    return
            elif approved is not None:
                self._send_json(409, {"error": "No exact scope request is pending for this run."})
                return
            with self.server.launch_lock:
                if self._reject_blocked_launch():
                    return
                if approved:
                    try:
                        scope = state["scope_request"]
                        ws = Path(state["workspace_dir"]).resolve()
                        current = qwen_team.qwen_attempt_evidence.fingerprint_attempt(ws, base=state["base_sha"])
                        if current != scope.get("diff_hash"):
                            raise ValueError("Worktree changed since the request. No files were approved.")
                    except (KeyError, OSError, ValueError) as exc:
                        self._send_json(409, {"error": str(exc)})
                        return
                py = qwen_team.resolve_python_exe()
                cmd = [py, str(Path(__file__).resolve().parent / "qwen_team.py"), "resume", "--run-id", run_id, "--cwd", cwd]
                if approved:
                    cmd.extend(f"--approve-scope={name}" for name in approved)
                proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        stdin=subprocess.DEVNULL, env=_pipeline_environment())
                self.server.active_proc = proc
                self._send_json(202, {"run_id": run_id, "pid": proc.pid, "status": "resumed"})
            return

        if parsed.path == "/api/queue":
            cwd = str(body.get("cwd") or "").strip()
            queue_file = str(body.get("queue_file") or "").strip()
            if not cwd or not queue_file or queue_file.startswith("-"):
                self._send_json(400, {"error": "Valid cwd and queue_file are required"})
                return
            with self.server.launch_lock:
                if self._reject_blocked_launch():
                    return
                py = qwen_team.resolve_python_exe()
                local_only, no_pr = self._resolve_opt_in_flags(body)
                cmd = [py, str(Path(__file__).resolve().parent / "qwen_team.py"), "queue", queue_file, "--cwd", cwd]
                if not local_only:
                    cmd.append("--enable-codex")
                else:
                    cmd.append("--local-only")
                if not no_pr:
                    cmd.append("--enable-pr")
                else:
                    cmd.append("--no-pr")
                proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, env=_pipeline_environment())
                self.server.active_proc = proc
                self._send_json(202, {"pid": proc.pid, "status": "queue_launched"})
            return

        self._send_json(404, {"error": "Not found"})

    def do_DELETE(self) -> None:  # noqa: N802
        ok, _ = self._check_mutation_security()
        if not ok:
            return
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/stop":
            try:
                with self.server.launch_lock:
                    if self.server.jobs.initialized:
                        self.server.jobs.pause()
                    self.server.disarm_project_recovery("Emergency STOP cancelled automatic project recovery.")
                    self.server.stop_latch_path.unlink(missing_ok=True)
            except (OSError, ValueError, sqlite3.Error) as exc:
                self._send_json(500, {"error": f"Could not clear Emergency STOP: {exc}"})
                return
            self._send_json(200, {"stop_latch": False})
            return
        self._send_json(404, {"error": "Not found"})


def create_server(
    host: str = "127.0.0.1",
    port: int = 8088,
    token: str | None = None,
    base_url: str = qwen_agent.DEFAULT_BASE_URL,
    lock_path: Path = qwen_team.GPU_LOCK_PATH,
    stop_latch_path: Path = qwen_team.STOP_LATCH_PATH,
    recent_runs_path: Path = qwen_team.RECENT_RUNS_PATH,
    policy_path: Path = qwen_team.POLICY_PATH,
    context_path: Path = LLAMA_SWAP_CONFIG,
) -> QwenTeamUIServer:
    ui_token = token or secrets.token_hex(32)
    return QwenTeamUIServer(
        (host, port),
        ui_token=ui_token,
        base_url=base_url,
        lock_path=lock_path,
        stop_latch_path=stop_latch_path,
        recent_runs_path=recent_runs_path,
        policy_path=policy_path,
        context_path=context_path,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Hardened local Web UI for qwen-team")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8088)
    parser.add_argument("--token", default=None)
    parser.add_argument("--allow-remote", action="store_true", help="Explicitly allow non-loopback --host bind")
    parser.add_argument("--open", action="store_true", dest="open_browser")
    args = parser.parse_args()

    if args.host not in ("127.0.0.1", "localhost", "::1") and not args.allow_remote:
        raise SystemExit("Refusing to bind non-loopback host without --allow-remote (Windows Firewall is disabled).")

    srv = create_server(host=args.host, port=args.port, token=args.token)
    actual_port = srv.server_address[1]
    url = f"http://{args.host}:{actual_port}/"
    print(f"qwen-team Web UI listening on {url}")
    print(f"UI Token: {srv.ui_token}")
    if args.open_browser:
        webbrowser.open(url)
    srv.start_project_recovery()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
