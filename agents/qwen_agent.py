#!/usr/bin/env python3
"""
qwen_agent.py - Headless local Qwen coding sub-agent & CLI
(Qwen4-35B-A3B / Qwen3.8-Flash-Next / Qwen3.8-27B).

Connects to the local llama.cpp / llama-swap OpenAI-compatible server
(default: http://127.0.0.1:8080/v1) and executes self-contained coding tasks
(Read, Write, Edit, ListFiles, Grep, RunCommand) inside a target workspace directory.
"""

from __future__ import annotations

import argparse
import ctypes
import fnmatch
import glob
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Any, Callable

DEFAULT_BASE_URL = (os.getenv("QWEN_BASE_URL") or os.getenv("QWEN4_BASE_URL") or "http://127.0.0.1:8080/v1").rstrip("/")
DEFAULT_MODEL = os.getenv("QWEN_MODEL") or os.getenv("QWEN4_MODEL") or "Qwen4-35B-A3B"
ROOT_DIR = Path(__file__).resolve().parent.parent
GPU_LOCK_PATH = ROOT_DIR / ".gpu.lock"

MODEL_PROFILES: dict[str, dict[str, Any]] = {
    "qwen4": {
        "alias": "Qwen4-35B-A3B",
        "script": ROOT_DIR / "run-qwen4-server.ps1",
        "model_dir": ROOT_DIR / "models" / "Qwen4-35B-A3B-GGUF",
        "model_file": ROOT_DIR / "models" / "Qwen4-35B-A3B-GGUF" / "Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf",
        "required_files": [
            ("Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf", 10948032),
            ("Qwen4-35B-A3B-Q4_K_M-00002-of-00003.gguf", 27989660224),
            ("Qwen4-35B-A3B-Q4_K_M-00003-of-00003.gguf", 4897230240),
        ],
        "min_vram_mib": 24500,
        "wait_seconds": 90,
    },
    "qwen3.8-flash-next": {
        "alias": "Qwen3.8-Flash-Next",
        "script": ROOT_DIR / "run-qwen38-flash-next-server.ps1",
        "model_dir": ROOT_DIR / "models" / "Qwen3.8-Flash-Next-GGUF",
        "model_file": ROOT_DIR / "models" / "Qwen3.8-Flash-Next-GGUF" / "Qwen3.8-Flash-Next-UD-IQ3_XXS-00001-of-00004.gguf",
        "required_files": [
            ("Qwen3.8-Flash-Next-UD-IQ3_XXS-00001-of-00004.gguf", 10946618),
            ("Qwen3.8-Flash-Next-UD-IQ3_XXS-00002-of-00004.gguf", 49946027488),
            ("Qwen3.8-Flash-Next-UD-IQ3_XXS-00003-of-00004.gguf", 4869325888),
            ("Qwen3.8-Flash-Next-UD-IQ3_XXS-00004-of-00004.gguf", 28800138432),
        ],
        "min_vram_mib": 24500,
        "wait_seconds": 240,
    },
    "qwen3.8-27b": {
        "alias": "Qwen3.8-27B",
        "script": ROOT_DIR / "run-qwen38-27b-server.ps1",
        "model_dir": ROOT_DIR / "models" / "Qwen3.8-27B-GGUF",
        "model_file": ROOT_DIR / "models" / "Qwen3.8-27B-GGUF" / "Qwen3.8-27B-UD-Q4_K_M.gguf",
        "required_files": [
            ("Qwen3.8-27B-UD-Q4_K_M.gguf", 16564259744),
        ],
        "min_vram_mib": 18500,
        "wait_seconds": 120,
    },
}

SKIP_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".mypy_cache",
    ".pytest_cache",
    "dist",
    "build",
    ".next",
    ".turbo",
}

BLOCKED_FILENAME_PATTERNS = (
    re.compile(r"(^|[\\/])\.env($|\.)", re.IGNORECASE),
    re.compile(r"\.(pem|key|pfx|p12|kdbx|jks)$", re.IGNORECASE),
    re.compile(r"(^|[\\/])id_(rsa|ed25519|ecdsa)$", re.IGNORECASE),
    re.compile(
        r"(^|[\\/])(\.npmrc|\.pypirc|\.netrc|\.git-credentials|\.envrc|\.pgpass|\.htpasswd|gateway\.key|auth\.json|token\.json)$",
        re.IGNORECASE,
    ),
    re.compile(r"\.(ppk|p8)$", re.IGNORECASE),
    re.compile(r"(^|[\\/])\.git([\\/]|$)", re.IGNORECASE),
)

BLOCKED_SHELL_PATTERNS = (
    re.compile(r"\b(Invoke-WebRequest|iwr|Invoke-RestMethod|irm|curl|wget|iex|Invoke-Expression|Start-Process)\b", re.IGNORECASE),
    re.compile(r"\b(reg\s|sc\.exe|schtasks|netsh)\b", re.IGNORECASE),
    re.compile(r"\bnpm\s+publish\b", re.IGNORECASE),
    re.compile(r"\bgh\s+pr\s+merge\b", re.IGNORECASE),
    re.compile(r"\bgit\s+(push|reset\s+--hard|clean\s+-fdx?|rebase|merge|checkout\s+--)\b", re.IGNORECASE),
    re.compile(r"\brm\s+-rf\b", re.IGNORECASE),
    re.compile(r"\bRemove-Item\b.*-Recurse", re.IGNORECASE),
    re.compile(r"\b(format-volume|clear-disk|shutdown|restart-computer)\b", re.IGNORECASE),
    re.compile(r"(\.ssh|\.aws|\.codex|\.gemini|\.env|gateway\.key)", re.IGNORECASE),
)

SHELL_METACHAR_RE = re.compile(r"[;|&`><(){}$%\r\n]")

INLINE_EVAL_BLOCK_PATTERNS = (
    re.compile(r"(^|[\s\\/])(python|python3|py)(\.exe)?\s+.*\s-c\b", re.IGNORECASE),
    re.compile(r"(^|[\s\\/])(python|python3|py)(\.exe)?\s+-c\b", re.IGNORECASE),
    re.compile(r"(^|[\s\\/])(python|python3|py)(\.exe)?\s+-m\s+(pip|http\.server)\b", re.IGNORECASE),
    re.compile(r"(^|[\s\\/])node(\.exe)?\b.*\s(--eval|-e|--print|-p|--require|-r)\b", re.IGNORECASE),
    re.compile(r"(^|[\s\\/])npx(\.cmd|\.exe)?\b.*\s(-y|--yes)\b", re.IGNORECASE),
    re.compile(r"(^|[\s\\/])git(\.exe)?\s+diff\b.*\s--output(?:=|\s)", re.IGNORECASE),
    re.compile(r"(^|[\s\\/])(powershell|pwsh)(\.exe)?\b", re.IGNORECASE),
    re.compile(r"(^|[\s\\/])cmd(\.exe)?(\s+/c\b|\b)", re.IGNORECASE),
)

SYSTEM_PROMPT = """\
You are Qwen-Coder, a fast, precise local coding sub-agent running inside a workspace.
Complete the delegated coding task thoroughly using your tools, then call `done`.

RULES:
1. Read relevant files before editing so you match existing conventions and imports.
2. Only modify files needed for the task (and strictly stay within Allowed Files if listed).
3. Never create or edit .env files, credentials, or .git internals, and never run git commit/push/reset.
4. Use `Edit` for surgical changes and `Write` for new files or full rewrites.
5. Run the validation command (or relevant syntax/test checks) after editing and fix any failures.
6. Never ask the user questions. Decide sensibly from the codebase and instructions.
7. When finished, call `done` with a concise, factual summary (files changed, checks run, results).
"""

COMPACTION_CHAR_THRESHOLD = 140_000
COMPACTION_KEEP_RECENT_TOOLS = 4


def is_unc_path(raw_path: str | Path) -> bool:
    s = str(raw_path).strip().replace("/", "\\")
    return s.startswith("\\\\")


def is_profile_installed(profile: str) -> bool:
    cfg = MODEL_PROFILES.get(profile)
    if not cfg:
        return False
    mdir: Path = cfg["model_dir"]
    for fname, expected_size in cfg["required_files"]:
        p = mdir / fname
        aria = mdir / f"{fname}.aria2"
        if not p.exists() or aria.exists():
            return False
        if expected_size and p.stat().st_size != expected_size:
            return False
    return True


def get_process_create_time(pid: int) -> int | None:
    """Return Win32 FILETIME 64-bit process creation timestamp for pid, -1 if alive (access denied), or None if dead."""
    if pid <= 0:
        return None
    if os.name == "nt":
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        ERROR_ACCESS_DENIED = 5

        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.GetProcessTimes.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(FILETIME),
            ctypes.POINTER(FILETIME),
            ctypes.POINTER(FILETIME),
            ctypes.POINTER(FILETIME),
        ]
        kernel32.GetProcessTimes.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            if ctypes.get_last_error() == ERROR_ACCESS_DENIED:
                return -1
            return None
        try:
            exit_code = wintypes.DWORD(0)
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                if exit_code.value != 259:  # STILL_ACTIVE
                    return None
            ct, et, kt, ut = FILETIME(), FILETIME(), FILETIME(), FILETIME()
            if not kernel32.GetProcessTimes(
                handle, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)
            ):
                return None
            return (ct.dwHighDateTime << 32) | ct.dwLowDateTime
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return pid
    except OSError:
        return None


def is_process_alive(pid: int, expected_create_time: int | None = None) -> bool:
    ct = get_process_create_time(pid)
    if ct is None:
        return False
    if ct == -1:
        # Process exists (e.g. elevated), cannot read timestamp — fail closed as alive
        return True
    if expected_create_time is not None and ct != expected_create_time:
        return False
    return True


def inspect_gpu_lock(lock_path: Path = GPU_LOCK_PATH) -> dict[str, Any]:
    """Read-only inspection of C:\\Qwen\\.gpu.lock."""
    if not lock_path.exists():
        return {"locked": False, "stale": False, "path": str(lock_path)}
    try:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"locked": True, "stale": False, "corrupt": True, "error": str(exc), "path": str(lock_path)}
    pid = int(data.get("pid") or 0)
    ctime = data.get("create_time")
    alive = is_process_alive(pid, expected_create_time=ctime)
    return {
        "locked": alive,
        "stale": not alive,
        "pid": pid,
        "create_time": ctime,
        "holder": data.get("holder"),
        "run_id": data.get("run_id"),
        "started_at": data.get("started_at"),
        "path": str(lock_path),
    }


def _check_gpu_lock_for_caller(lock_path: Path = GPU_LOCK_PATH) -> None:
    if os.getenv("QWEN_TEAM_CHILD") == "1":
        return
    owner_pid = os.getenv("QWEN_TEAM_OWNER_PID")
    if owner_pid and owner_pid == str(os.getpid()):
        return
    info = inspect_gpu_lock(lock_path)
    if info.get("locked"):
        holder_pid = info.get("pid")
        if holder_pid == os.getpid():
            return
        raise RuntimeError(
            f"GPU is locked by active {info.get('holder') or 'qwen-team'} run "
            f"'{info.get('run_id') or 'unknown'}' (PID {holder_pid})."
        )


def _server_root(base_url: str) -> str:
    url = base_url.rstrip("/")
    if url.endswith("/v1"):
        url = url[:-3]
    return url


def _is_local_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:
        return False
    return host in ("127.0.0.1", "localhost", "::1")


def _http_json(url: str, payload: dict[str, Any] | None = None, timeout: int = 10) -> dict[str, Any]:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers)
    if _is_local_url(url):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def get_llama_swap_running_models(base_url: str = DEFAULT_BASE_URL, timeout: int = 2) -> list[str] | None:
    """Return list of running model aliases if llama-swap /running responds, else None."""
    root = _server_root(base_url)
    try:
        data = _http_json(f"{root}/running", timeout=timeout)
    except Exception:
        return None
    if isinstance(data, dict) and "running" in data and isinstance(data["running"], list):
        models: list[str] = []
        for item in data["running"]:
            if isinstance(item, dict) and item.get("model"):
                models.append(str(item["model"]))
            elif isinstance(item, str):
                models.append(item)
        return models
    if isinstance(data, list):
        return [
            str(item["model"]) if isinstance(item, dict) and item.get("model") else str(item)
            for item in data
        ]
    return None


def is_llama_swap_running(base_url: str = DEFAULT_BASE_URL, timeout: int = 2) -> bool:
    return get_llama_swap_running_models(base_url, timeout=timeout) is not None


def _query_gpu_vram() -> dict[str, Any]:
    try:
        r = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.used,memory.free,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if r.returncode == 0 and r.stdout.strip():
            line = r.stdout.strip().splitlines()[0]
            parts = [p.strip() for p in line.split(",")]
            if len(parts) == 4:
                return {
                    "gpu": parts[0],
                    "used_mib": int(parts[1]),
                    "free_mib": int(parts[2]),
                    "total_mib": int(parts[3]),
                }
    except Exception as exc:
        return {"error": str(exc)}
    return {}


def get_status(base_url: str = DEFAULT_BASE_URL) -> dict[str, Any]:
    root = _server_root(base_url)
    status: dict[str, Any] = {
        "base_url": base_url,
        "server_running": False,
        "llama_swap": False,
        "installed_profiles": {k: is_profile_installed(k) for k in MODEL_PROFILES},
        "vram": _query_gpu_vram(),
    }

    swap_models = get_llama_swap_running_models(base_url, timeout=2)
    if swap_models is not None:
        status["llama_swap"] = True
        status["running_models"] = swap_models
        status["server_running"] = True
        status["model_alias"] = swap_models[0] if swap_models else None
        return status

    try:
        health = _http_json(f"{root}/health", timeout=2)
        status["health"] = health
        status["server_running"] = health.get("status") == "ok"
    except Exception as exc:
        status["health_error"] = str(exc)
        return status

    try:
        props = _http_json(f"{root}/props", timeout=3)
        status["model_alias"] = props.get("model_alias")
        status["n_ctx"] = props.get("default_generation_settings", {}).get("n_ctx")
        status["total_slots"] = props.get("total_slots")
    except Exception:
        pass

    try:
        loras = _http_json(f"{root}/lora-adapters", timeout=3)
        status["lora_adapters"] = loras
    except Exception:
        pass

    return status


def _stop_running_llama_server() -> None:
    subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-Command",
            "Get-Process -Name 'llama-server' -ErrorAction SilentlyContinue | Stop-Process -Force",
        ],
        capture_output=True,
        timeout=15,
    )
    time.sleep(2.5)


def prewarm_model(base_url: str, model_alias: str, timeout: int = 300) -> dict[str, Any]:
    """Ensure model_alias is loaded in llama-swap before entering a generation loop."""
    running = get_llama_swap_running_models(base_url, timeout=2)
    if running is None:
        return {"prewarmed": False, "llama_swap": False, "model": model_alias}
    if model_alias in running:
        return {"prewarmed": False, "already_warm": True, "llama_swap": True, "model": model_alias}
    if running:
        # Brief WDDM settle delay when swapping out another loaded model
        time.sleep(2.0)
    t0 = time.time()
    payload = {
        "model": model_alias,
        "messages": [{"role": "user", "content": "ping"}],
        "stream": False,
        "max_tokens": 1,
        "temperature": 0.0,
    }
    _http_json(f"{base_url.rstrip('/')}/chat/completions", payload=payload, timeout=timeout)
    return {
        "prewarmed": True,
        "already_warm": False,
        "llama_swap": True,
        "model": model_alias,
        "elapsed_s": round(time.time() - t0, 2),
    }


def ensure_server_running(
    base_url: str = DEFAULT_BASE_URL,
    wait_seconds: int = 90,
    profile: str = "auto",
) -> dict[str, Any]:
    _check_gpu_lock_for_caller()

    prof = (profile or "auto").lower()
    if prof not in ("auto", *MODEL_PROFILES.keys()):
        raise ValueError(f"Unknown model_profile '{profile}'. Valid: auto, {', '.join(MODEL_PROFILES)}")

    swap_models = get_llama_swap_running_models(base_url, timeout=2)
    if swap_models is not None:
        if prof != "auto" and not is_profile_installed(prof):
            raise RuntimeError(
                f"Requested profile '{prof}' model shards are incomplete or still downloading in: "
                f"{MODEL_PROFILES[prof]['model_dir']}"
            )
        loaded_alias = swap_models[0] if swap_models else None
        target_alias = MODEL_PROFILES[prof]["alias"] if prof != "auto" else (loaded_alias or DEFAULT_MODEL)
        return {
            "base_url": base_url,
            "server_running": True,
            "llama_swap": True,
            "running_models": swap_models,
            "model_alias": target_alias,
            "installed_profiles": {k: is_profile_installed(k) for k in MODEL_PROFILES},
            "vram": _query_gpu_vram(),
        }

    st = get_status(base_url)
    if st.get("server_running"):
        if prof == "auto":
            return st
        want_alias = MODEL_PROFILES[prof]["alias"]
        if st.get("model_alias") == want_alias:
            return st
        if not is_profile_installed(prof):
            raise RuntimeError(
                f"Requested profile '{prof}' model shards are incomplete or still downloading in: "
                f"{MODEL_PROFILES[prof]['model_dir']}"
            )
        _stop_running_llama_server()
        st = get_status(base_url)

    target_prof = "qwen4" if prof == "auto" else prof
    cfg = MODEL_PROFILES[target_prof]
    script = cfg["script"]
    if not is_profile_installed(target_prof):
        raise RuntimeError(
            f"Model shards for '{target_prof}' are incomplete or still downloading in: {cfg['model_dir']}"
        )
    if not script.exists():
        raise RuntimeError(f"Launcher script not found: {script}")

    vram = st.get("vram", {})
    free_mib = vram.get("free_mib", 0)
    if free_mib and free_mib < cfg["min_vram_mib"]:
        raise RuntimeError(
            f"Insufficient free GPU VRAM ({free_mib} MiB free). "
            "Check `ollama ps` or running GPU processes before starting."
        )

    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
    ]
    if target_prof == "qwen4":
        ctx_size = 262144 if (free_mib == 0 or free_mib >= 29800) else 65536
        cmd += ["-CtxSize", str(ctx_size)]

    creation_flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        creationflags=creation_flags,
    )

    effective_wait = max(wait_seconds, int(cfg.get("wait_seconds", 90)))
    deadline = time.time() + effective_wait
    while time.time() < deadline:
        time.sleep(1.5)
        cur = get_status(base_url)
        if cur.get("server_running"):
            return cur

    raise RuntimeError(f"Timed out waiting {effective_wait}s for {target_prof} server at {base_url}.")


def _sampling_params(reasoning_effort: str) -> dict[str, Any]:
    effort = (reasoning_effort or "low").lower()
    if effort == "off":
        return {
            "temperature": 0.7,
            "top_p": 0.80,
            "top_k": 20,
            "min_p": 0.0,
            "presence_penalty": 1.5,
            "repeat_penalty": 1.0,
        }
    return {
        "temperature": 1.0,
        "top_p": 0.95,
        "top_k": 20,
        "min_p": 0.0,
        "presence_penalty": 0.0,
        "repeat_penalty": 1.0,
    }


def _call_chat(
    messages: list[dict[str, Any]],
    base_url: str = DEFAULT_BASE_URL,
    model: str = DEFAULT_MODEL,
    tools: list[dict[str, Any]] | None = None,
    reasoning_effort: str = "low",
    max_tokens: int = 4096,
    timeout: int = 300,
    response_format: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": False,
        "max_tokens": max_tokens,
        **_sampling_params(reasoning_effort),
    }
    if reasoning_effort:
        payload["reasoning_effort"] = reasoning_effort
    if tools:
        payload["tools"] = tools
    if response_format is not None:
        payload["response_format"] = response_format

    url = f"{base_url.rstrip('/')}/chat/completions"
    t0 = time.time()
    try:
        return _http_json(url, payload=payload, timeout=timeout)
    except urllib.error.HTTPError as exc:
        elapsed = time.time() - t0
        if exc.code in (502, 503) and elapsed < 15.0:
            time.sleep(3.0)
            return _http_json(url, payload=payload, timeout=timeout)
        raise
    except urllib.error.URLError as exc:
        elapsed = time.time() - t0
        reason = getattr(exc, "reason", None)
        is_timeout = isinstance(reason, (TimeoutError, socket.timeout))
        if not is_timeout and elapsed < 15.0:
            time.sleep(3.0)
            return _http_json(url, payload=payload, timeout=timeout)
        raise


def _is_blocked_path(path: Path) -> bool:
    s = str(path)
    return any(rx.search(s) for rx in BLOCKED_FILENAME_PATTERNS)


def _resolve_in_workspace(raw_path: str, workspace: Path) -> Path:
    if is_unc_path(raw_path):
        raise ValueError(f"UNC path '{raw_path}' is blocked by security policy.")
    p = Path(raw_path)
    if not p.is_absolute():
        p = workspace / p
    resolved = p.resolve()
    ws_resolved = workspace.resolve()
    try:
        resolved.relative_to(ws_resolved)
    except ValueError as exc:
        raise ValueError(f"Path '{resolved}' is outside workspace '{ws_resolved}'.") from exc
    if _is_blocked_path(resolved):
        raise ValueError(f"Access to protected path '{resolved}' is blocked.")
    return resolved


def _normalize_allowed(allowed_files: list[str] | None, workspace: Path) -> set[Path] | None:
    if allowed_files is None:
        return None
    out: set[Path] = set()
    for item in allowed_files:
        if is_unc_path(item):
            continue
        p = Path(item)
        if not p.is_absolute():
            p = workspace / p
        out.add(p.resolve())
    return out


def _matches_any_glob(rel_posix: str, globs: list[str] | None) -> bool:
    if not globs:
        return False
    norm = rel_posix.lstrip("./")
    p = PurePosixPath(norm)
    for g in globs:
        gp = g.replace("\\", "/").lstrip("./")
        if fnmatch.fnmatch(norm, gp) or p.match(gp):
            return True
        if gp.startswith("**/") and fnmatch.fnmatch(norm, gp[3:]):
            return True
    return False


def _truncate(text: str, limit: int = 12000) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n\n... [truncated {len(text) - limit} chars] ...\n\n{text[-half:]}"


def _normalize_exe_token(tok: str) -> str:
    base = Path(tok.strip().strip('"').strip("'")).name.lower()
    for ext in (".exe", ".cmd", ".bat", ".ps1"):
        if base.endswith(ext):
            base = base[: -len(ext)]
            break
    if base in ("python3", "python3.11", "python3.12", "python3.13", "python3.14"):
        return "python"
    return base


def _is_safe_allowlisted_exe_token(raw_tok: str) -> tuple[bool, str]:
    cleaned = raw_tok.strip().strip('"').strip("'")
    low = cleaned.lower()
    if low.endswith((".ps1", ".bat", ".cmd")):
        return False, f"Script executable extension is blocked under allowlist policy: {cleaned}"
    if "/" in cleaned or "\\" in cleaned or ":" in cleaned:
        p = Path(cleaned)
        if not p.is_absolute():
            return False, f"Relative path executable is blocked under allowlist policy: {cleaned}"
        norm = _normalize_exe_token(cleaned)
        if norm not in ("python", "py"):
            return False, f"Path-qualified executable '{cleaned}' is blocked under allowlist policy."
    return True, "ok"


def validate_shell_command(
    cmd: str,
    shell_allowlist: list[str] | None = None,
    extra_blocked_patterns: list[str] | None = None,
) -> tuple[bool, str]:
    """Validate a shell command against hard blocklists and optional tokenized allowlist."""
    raw = (cmd or "").strip()
    if not raw:
        return False, "Empty command."

    for rx in BLOCKED_SHELL_PATTERNS:
        if rx.search(raw):
            return False, f"Command matched hard blocklist: {rx.pattern}"

    if extra_blocked_patterns:
        for pat in extra_blocked_patterns:
            if re.search(pat, raw, re.IGNORECASE):
                return False, f"Command matched extra blocklist: {pat}"

    if shell_allowlist is not None:
        if SHELL_METACHAR_RE.search(raw):
            return False, "Shell metacharacters or subexpression operators are blocked under allowlist policy."
        for rx in INLINE_EVAL_BLOCK_PATTERNS:
            if rx.search(raw):
                return False, f"Inline script execution is blocked under allowlist policy: {rx.pattern}"

        try:
            tokens = shlex.split(raw, posix=False)
        except ValueError as exc:
            return False, f"Failed to parse command tokens: {exc}"
        if not tokens:
            return False, "Empty command tokens."

        for tok in tokens:
            if is_unc_path(tok.strip('"').strip("'")):
                return False, f"UNC path argument is blocked under allowlist policy: {tok}"

        exe_ok, exe_reason = _is_safe_allowlisted_exe_token(tokens[0])
        if not exe_ok:
            return False, exe_reason

        norm_tokens = [_normalize_exe_token(tokens[0])] + [t.strip('"').strip("'").lower() for t in tokens[1:]]

        # Post-quote-strip dangerous flag checks on normalized tokens
        exe_norm = norm_tokens[0]
        rest = norm_tokens[1:]
        if exe_norm == "node":
            for t in rest:
                if t in ("-e", "--eval", "-p", "--print", "-r", "--require", "--import", "--loader", "--experimental-loader") or t.startswith(
                    ("--eval=", "--print=", "--require=", "--import=", "--loader=", "--experimental-loader=")
                ):
                    return False, f"Node eval/loader flag '{t}' is blocked under allowlist policy."
        elif exe_norm == "npx":
            if any(t in ("-y", "--yes") for t in rest):
                return False, "npx auto-install flag (-y/--yes) is blocked under allowlist policy."
        elif exe_norm in ("python", "py"):
            if any(t in ("-c", "--command") for t in rest):
                return False, "Python inline execution (-c) is blocked under allowlist policy."
            for i in range(len(rest) - 1):
                if rest[i] == "-m" and rest[i + 1] in ("pip", "http.server"):
                    return False, f"Python module '-m {rest[i + 1]}' is blocked under allowlist policy."
        elif exe_norm == "git":
            for t in rest:
                if t in ("--output", "--no-index", "--ext-diff") or t.startswith("--output="):
                    return False, f"Git flag '{t}' is blocked under allowlist policy."

        matched = False
        for rule in shell_allowlist:
            rule_parts = [p.lower() for p in rule.strip().split() if p.strip()]
            if not rule_parts:
                continue
            rule_exe = _normalize_exe_token(rule_parts[0])
            expected = [rule_exe] + rule_parts[1:]
            if len(norm_tokens) >= len(expected) and norm_tokens[: len(expected)] == expected:
                matched = True
                break
        if not matched:
            return False, f"Command '{norm_tokens[0]}' is not permitted by shell_allowlist."

    return True, "ok"


def _parse_direct_argv(
    cmd: str,
    extra_env: dict[str, str] | None = None,
    workspace: Path | None = None,
) -> list[str]:
    import shutil

    tokens = [t.strip('"').strip("'") for t in shlex.split(cmd, posix=False)]
    if not tokens:
        return tokens
    exe = tokens[0]
    if not Path(exe).is_absolute():
        search_path = (extra_env or {}).get("PATH") or os.environ.get("PATH")
        resolved = shutil.which(exe, path=search_path)
        if resolved:
            rp = Path(resolved).resolve()
            if workspace is not None:
                ws_res = workspace.resolve()
                try:
                    rel = rp.relative_to(ws_res)
                    rel_posix = str(rel).replace("\\", "/").lower()
                    if not (
                        rel_posix.startswith(".venv/scripts/")
                        or rel_posix.startswith("venv/scripts/")
                        or rel_posix.startswith("node_modules/.bin/")
                    ):
                        raise ValueError(f"Blocked workspace-local executable hijack: {rp}")
                except ValueError as exc:
                    if "hijack" in str(exc):
                        raise
            tokens[0] = str(rp)
    return tokens


SANDBOX_ALLOWED_ENV_KEYS: frozenset[str] = frozenset(
    {
        "PATH",
        "PATHEXT",
        "COMSPEC",
        "SYSTEMROOT",
        "WINDIR",
        "SYSTEMDRIVE",
        "OS",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "PROCESSOR_IDENTIFIER",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PROGRAMDATA",
        "COMMONPROGRAMFILES",
        "COMMONPROGRAMFILES(X86)",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TERM",
        "TZ",
        "NO_COLOR",
        "CI",
        "PYTHONUTF8",
        "PYTHONIOENCODING",
        "VIRTUAL_ENV",
        "NODE_PATH",
        "SSL_CERT_FILE",
        "REQUESTS_CA_BUNDLE",
    }
)

SANDBOX_SENSITIVE_ENV_RE = re.compile(
    r"(TOKEN|SECRET|PASSWORD|PASSWD|PWD|API_?KEY|AUTH|CREDENTIAL|COOKIE|SESSION|PRIVATE_?KEY|"
    r"AWS_|AZURE_|GCP_|GOOGLE_|GITHUB_|GH_|OPENAI_|ANTHROPIC_|NPM_|PYPI_|SSH_|GPG_|DOCKER_)",
    re.IGNORECASE,
)


def build_sandboxed_env(
    extra_env: dict[str, str] | None = None,
    sandbox_root: Path | None = None,
) -> tuple[dict[str, str], Path | None]:
    """Build a stripped, credential-free environment with isolated home/temp directories."""
    created_root: Path | None = None
    if sandbox_root is None:
        created_root = Path(tempfile.mkdtemp(prefix="qwen_sandbox_"))
        root = created_root
    else:
        root = Path(sandbox_root)
        root.mkdir(parents=True, exist_ok=True)

    home_dir = root / "home"
    tmp_dir = root / "tmp"
    appdata_dir = root / "appdata"
    localappdata_dir = root / "localappdata"
    for d in (home_dir, tmp_dir, appdata_dir, localappdata_dir, home_dir / ".config", home_dir / ".cache"):
        d.mkdir(parents=True, exist_ok=True)

    empty_gitconfig = home_dir / ".gitconfig"
    if not empty_gitconfig.exists():
        empty_gitconfig.write_text("[core]\n\tautocrlf = false\n", encoding="utf-8")
    empty_npmrc = home_dir / ".npmrc"
    if not empty_npmrc.exists():
        empty_npmrc.write_text("", encoding="utf-8")

    env: dict[str, str] = {}
    for k, v in os.environ.items():
        if k.upper() in SANDBOX_ALLOWED_ENV_KEYS and not SANDBOX_SENSITIVE_ENV_RE.search(k):
            env[k] = v

    # Isolate user profile, temp dirs, and credential/config lookups away from the host
    env["HOME"] = str(home_dir)
    env["USERPROFILE"] = str(home_dir)
    if os.name == "nt" and home_dir.drive:
        env["HOMEDRIVE"] = home_dir.drive
        env["HOMEPATH"] = str(home_dir)[len(home_dir.drive) :]
    env["APPDATA"] = str(appdata_dir)
    env["LOCALAPPDATA"] = str(localappdata_dir)
    env["XDG_CONFIG_HOME"] = str(home_dir / ".config")
    env["XDG_DATA_HOME"] = str(home_dir / ".local" / "share")
    env["XDG_CACHE_HOME"] = str(home_dir / ".cache")
    env["TEMP"] = str(tmp_dir)
    env["TMP"] = str(tmp_dir)
    env["TMPDIR"] = str(tmp_dir)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = str(empty_gitconfig)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONUTF8"] = "1"
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["NPM_CONFIG_USERCONFIG"] = str(empty_npmrc)
    env["QWEN_SANDBOXED"] = "1"

    if extra_env:
        for k, v in extra_env.items():
            if not SANDBOX_SENSITIVE_ENV_RE.search(k):
                env[k] = v

    return env, created_root


def _run_process_tree(
    cmd: str | list[str],
    cwd: str | Path,
    timeout: int = 120,
    env: dict[str, str] | None = None,
    stdin_text: str | None = None,
    sandbox: bool = False,
    sandbox_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute a subprocess with Windows process-tree kill on timeout so orphaned children cannot hang pipes.

    When sandbox=True, strips host credentials/tokens from the environment, isolates HOME/USERPROFILE/TEMP,
    and optionally wraps execution in an isolated Docker container when configured in sandbox_config.
    """
    if isinstance(cmd, str):
        stripped = cmd.lstrip()
        if stripped.startswith('"'):
            stripped = f"& {stripped}"
        argv: list[str] = ["powershell.exe", "-NoProfile", "-Command", stripped]
    else:
        argv = list(cmd)

    sandbox_tmp_root: Path | None = None
    cfg = sandbox_config or {}
    if sandbox and cfg.get("isolate_env", True):
        run_env, sandbox_tmp_root = build_sandboxed_env(extra_env=env)
    else:
        run_env = os.environ.copy()
        if env:
            run_env.update(env)

    if sandbox and str(cfg.get("runner") or "").strip().lower() == "docker":
        image = str(cfg.get("docker_image") or "").strip()
        if not image:
            if sandbox_tmp_root is not None:
                shutil.rmtree(sandbox_tmp_root, ignore_errors=True)
            raise ValueError("sandbox.runner='docker' requires a non-empty sandbox.docker_image in policy.")
        ws_mount = str(Path(cwd).resolve())
        argv = [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "-v",
            f"{ws_mount}:/workspace",
            "-w",
            "/workspace",
            image,
            *argv,
        ]

    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd),
            env=run_env,
            stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=creationflags,
        )
    except Exception:
        if sandbox_tmp_root is not None:
            shutil.rmtree(sandbox_tmp_root, ignore_errors=True)
        raise

    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []
    max_stream_bytes = 2 * 1024 * 1024

    def _reader(stream: Any, bucket: list[bytes]) -> None:
        total = 0
        try:
            while True:
                chunk = stream.read(4096)
                if not chunk:
                    break
                if total < max_stream_bytes:
                    bucket.append(chunk[: max_stream_bytes - total])
                    total += len(chunk)
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    def _writer(stream: Any, text: str) -> None:
        try:
            stream.write(text.encode("utf-8"))
            stream.flush()
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    t_out = threading.Thread(target=_reader, args=(proc.stdout, out_chunks), daemon=True)
    t_err = threading.Thread(target=_reader, args=(proc.stderr, err_chunks), daemon=True)
    t_out.start()
    t_err.start()

    if stdin_text is not None and proc.stdin is not None:
        t_in = threading.Thread(target=_writer, args=(proc.stdin, stdin_text), daemon=True)
        t_in.start()

    timed_out = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill.exe", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True,
                    timeout=15,
                )
            except Exception:
                pass
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            pass

    t_out.join(timeout=5)
    t_err.join(timeout=5)
    if sandbox_tmp_root is not None:
        shutil.rmtree(sandbox_tmp_root, ignore_errors=True)

    stdout = b"".join(out_chunks).decode("utf-8", errors="replace")
    stderr = b"".join(err_chunks).decode("utf-8", errors="replace")
    rc = -1 if timed_out else (proc.returncode if proc.returncode is not None else -1)
    if timed_out:
        stderr = (stderr + f"\n[Process tree terminated after {timeout}s timeout]").strip()

    return {
        "exit_code": rc,
        "stdout": stdout,
        "stderr": stderr,
        "timed_out": timed_out,
    }


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "Read",
            "description": "Read a file inside the workspace with optional 1-based line range.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative or absolute path inside workspace"},
                    "start_line": {"type": "integer", "description": "Optional 1-based start line"},
                    "end_line": {"type": "integer", "description": "Optional 1-based inclusive end line"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "Write",
            "description": "Create or overwrite a file inside the workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative or absolute path inside workspace"},
                    "content": {"type": "string", "description": "Full UTF-8 file content"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "Edit",
            "description": "Replace one exact unique string in an existing file inside the workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "old_string": {"type": "string", "description": "Exact existing text (must occur once)"},
                    "new_string": {"type": "string", "description": "Replacement text"},
                },
                "required": ["path", "old_string", "new_string"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ListFiles",
            "description": "List files matching a glob pattern inside the workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Glob pattern relative to workspace, e.g. '**/*.py'"},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "Grep",
            "description": "Search for a regex pattern in workspace files.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Regex pattern"},
                    "path": {"type": "string", "description": "Optional subdir or file relative to workspace"},
                    "include": {"type": "string", "description": "Optional filename glob, e.g. '*.ts'"},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "RunCommand",
            "description": "Run a PowerShell command in the workspace (tests, linters, builds, git status/diff).",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "PowerShell command to execute"},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "done",
            "description": "Call when the task is complete to return the final summary.",
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {"type": "string", "description": "Concise factual summary of edits and test results"},
                },
                "required": ["summary"],
            },
        },
    },
]

READONLY_TOOL_SCHEMAS: list[dict[str, Any]] = [
    t for t in TOOL_SCHEMAS if t["function"]["name"] in ("Read", "ListFiles", "Grep", "done")
]


class WorkspaceToolbox:
    def __init__(
        self,
        workspace: Path,
        allowed_files: set[Path] | None = None,
        allowed_file_globs: list[str] | None = None,
        read_only: bool = False,
        shell_allowlist: list[str] | None = None,
        extra_blocked_patterns: list[str] | None = None,
        extra_env: dict[str, str] | None = None,
        audit_hook: Callable[[dict[str, Any]], None] | None = None,
        command_timeout: int = 120,
        sandbox_config: dict[str, Any] | None = None,
    ):
        self.workspace = workspace.resolve()
        self.allowed_files = allowed_files
        self.allowed_file_globs = allowed_file_globs
        self.read_only = read_only
        self.shell_allowlist = shell_allowlist
        self.extra_blocked_patterns = extra_blocked_patterns
        self.extra_env = extra_env
        self.audit_hook = audit_hook
        self.command_timeout = command_timeout
        self.sandbox_config = sandbox_config
        self.files_changed: list[str] = []

    def _audit(self, event: dict[str, Any]) -> None:
        if self.audit_hook:
            try:
                self.audit_hook(event)
            except Exception:
                pass

    def _record_change(self, path: Path) -> None:
        rel = str(path.relative_to(self.workspace)).replace("\\", "/")
        if rel not in self.files_changed:
            self.files_changed.append(rel)

    def _check_write_allowed(self, path: Path) -> None:
        if self.read_only:
            raise ValueError("Write operations are disabled in read-only mode.")
        if self.allowed_files is None and not self.allowed_file_globs:
            return
        if self.allowed_files is not None and path in self.allowed_files:
            return
        rel_posix = str(path.relative_to(self.workspace)).replace("\\", "/")
        if self.allowed_file_globs and _matches_any_glob(rel_posix, self.allowed_file_globs):
            return
        allowed_disp = ", ".join(str(p) for p in sorted(self.allowed_files or []))
        if self.allowed_file_globs:
            allowed_disp = (allowed_disp + "; globs: " + ", ".join(self.allowed_file_globs)).lstrip("; ")
        raise ValueError(f"Write to '{path}' denied. Allowed: {allowed_disp}")

    def execute(self, name: str, args: dict[str, Any]) -> str:
        try:
            if name == "Read":
                p = _resolve_in_workspace(args["path"], self.workspace)
                lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
                start = max(1, int(args.get("start_line") or 1))
                end = int(args.get("end_line") or min(len(lines), start + 399))
                end = min(len(lines), max(start, end))
                numbered = [f"{i}: {lines[i - 1]}" for i in range(start, end + 1)]
                header = f"[{p.relative_to(self.workspace)} lines {start}-{end} of {len(lines)}]\n"
                return _truncate(header + "\n".join(numbered))

            if name == "Write":
                p = _resolve_in_workspace(args["path"], self.workspace)
                self._check_write_allowed(p)
                p.parent.mkdir(parents=True, exist_ok=True)
                content = args["content"]
                p.write_text(content, encoding="utf-8")
                self._record_change(p)
                self._audit({"tool": "Write", "path": str(p.relative_to(self.workspace)), "policy_decision": "allow"})
                return f"Written {len(content)} chars to {p.relative_to(self.workspace)}"

            if name == "Edit":
                p = _resolve_in_workspace(args["path"], self.workspace)
                self._check_write_allowed(p)
                text = p.read_text(encoding="utf-8", errors="replace")
                old = args["old_string"]
                new = args["new_string"]
                count = text.count(old)
                if count == 0:
                    return f"ERROR: old_string not found in {p.relative_to(self.workspace)}"
                if count > 1:
                    return f"ERROR: old_string found {count} times in {p.relative_to(self.workspace)}; provide more context."
                p.write_text(text.replace(old, new, 1), encoding="utf-8")
                self._record_change(p)
                self._audit({"tool": "Edit", "path": str(p.relative_to(self.workspace)), "policy_decision": "allow"})
                return f"Updated {p.relative_to(self.workspace)}"

            if name == "ListFiles":
                pat = args.get("pattern", "**/*")
                if (
                    is_unc_path(pat)
                    or Path(pat).is_absolute()
                    or bool(Path(pat).anchor)
                    or bool(Path(pat).drive)
                    or str(pat).startswith(("/", "\\"))
                    or ".." in Path(pat).parts
                ):
                    raise ValueError(f"Unsafe ListFiles pattern '{pat}' is blocked.")
                matches: list[str] = []
                for raw in glob.iglob(str(self.workspace / pat), recursive=True):
                    rp = Path(raw).resolve()
                    if not rp.is_file() or _is_blocked_path(rp):
                        continue
                    try:
                        rel = rp.relative_to(self.workspace)
                    except ValueError:
                        continue
                    if any(part in SKIP_DIRS for part in rel.parts):
                        continue
                    matches.append(str(rel).replace("\\", "/"))
                    if len(matches) >= 300:
                        break
                return "\n".join(sorted(matches)) if matches else "(no matches)"

            if name == "Grep":
                rx = re.compile(args["pattern"])
                rel_target = args.get("path") or "."
                target = _resolve_in_workspace(rel_target, self.workspace)
                include = args.get("include") or "*"
                if (
                    is_unc_path(include)
                    or Path(include).is_absolute()
                    or bool(Path(include).anchor)
                    or bool(Path(include).drive)
                    or str(include).startswith(("/", "\\"))
                    or ".." in Path(include).parts
                ):
                    raise ValueError(f"Unsafe Grep include pattern '{include}' is blocked.")
                files = (
                    [target]
                    if target.is_file()
                    else [Path(f) for f in glob.iglob(str(target / "**" / include), recursive=True)]
                )
                hits: list[str] = []
                for f in files:
                    try:
                        rf = f.resolve()
                        rel = rf.relative_to(self.workspace)
                    except Exception:
                        continue
                    if not rf.is_file() or _is_blocked_path(rf):
                        continue
                    if any(part in SKIP_DIRS for part in rel.parts):
                        continue
                    try:
                        for idx, line in enumerate(rf.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                            if rx.search(line):
                                hits.append(f"{str(rel).replace(chr(92), '/')}:{idx}: {line[:240]}")
                                if len(hits) >= 200:
                                    return "\n".join(hits) + "\n... [truncated at 200 matches]"
                    except Exception:
                        continue
                return "\n".join(hits) if hits else "(no matches)"

            if name == "RunCommand":
                if self.read_only:
                    self._audit({"tool": "RunCommand", "command": args.get("command"), "policy_decision": "deny_readonly"})
                    return "ERROR: RunCommand is disabled in read-only mode."
                cmd = args["command"].strip()
                ok, reason = validate_shell_command(
                    cmd,
                    shell_allowlist=self.shell_allowlist,
                    extra_blocked_patterns=self.extra_blocked_patterns,
                )
                if not ok:
                    self._audit({"tool": "RunCommand", "command": cmd, "policy_decision": f"deny: {reason}"})
                    return f"ERROR: Command blocked by safety policy: {reason}"
                exec_target: str | list[str] = (
                    _parse_direct_argv(cmd, self.extra_env, workspace=self.workspace)
                    if self.shell_allowlist is not None
                    else cmd
                )
                res = _run_process_tree(
                    exec_target,
                    cwd=self.workspace,
                    timeout=self.command_timeout,
                    env=self.extra_env,
                    sandbox=True,
                    sandbox_config=self.sandbox_config,
                )
                self._audit(
                    {
                        "tool": "RunCommand",
                        "command": cmd,
                        "exit_code": res["exit_code"],
                        "timed_out": res["timed_out"],
                        "policy_decision": "allow",
                    }
                )
                parts = []
                if res["stdout"].strip():
                    parts.append(res["stdout"].strip())
                if res["stderr"].strip():
                    parts.append(f"[stderr]\n{res['stderr'].strip()}")
                parts.append(f"[exit {res['exit_code']}]")
                return _truncate("\n".join(parts), limit=10000)

            return f"Unknown tool: {name}"
        except Exception as exc:
            return f"Tool error ({name}): {exc}"


def _resolve_active_model(
    model: str | None,
    model_profile: str,
    status: dict[str, Any],
) -> str:
    if model:
        return model
    prof = (model_profile or "auto").lower()
    if prof != "auto" and prof in MODEL_PROFILES:
        return MODEL_PROFILES[prof]["alias"]
    return status.get("model_alias") or DEFAULT_MODEL


def _compact_tool_messages(messages: list[dict[str, Any]], keep_recent: int = COMPACTION_KEEP_RECENT_TOOLS) -> int:
    """Compact older role=='tool' contents and large assistant Write/Edit tool_call args in-place."""
    tool_indices = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    compacted = 0
    if len(tool_indices) > keep_recent:
        cutoff = tool_indices[-keep_recent] if keep_recent > 0 else len(messages)
        for idx in tool_indices[:-keep_recent] if keep_recent > 0 else tool_indices:
            content = messages[idx].get("content") or ""
            if content != "[compacted earlier tool output — re-read file if needed]":
                messages[idx]["content"] = "[compacted earlier tool output — re-read file if needed]"
                compacted += 1
        for idx in range(cutoff):
            m = messages[idx]
            if m.get("role") == "assistant" and m.get("tool_calls"):
                for tc in m["tool_calls"]:
                    fn = (tc.get("function") or {}).get("name")
                    raw_args = (tc.get("function") or {}).get("arguments") or ""
                    if fn in ("Write", "Edit") and len(raw_args) > 1000:
                        tc["function"]["arguments"] = json.dumps({"compacted": True, "tool": fn})
                        compacted += 1
    return compacted


def _messages_char_len(messages: list[dict[str, Any]]) -> int:
    total = 0
    for m in messages:
        total += len(str(m.get("content") or ""))
        if m.get("tool_calls"):
            total += len(json.dumps(m["tool_calls"], ensure_ascii=False))
    return total


def ask_qwen(
    prompt: str,
    system_prompt: str | None = None,
    file_paths: list[str] | None = None,
    reasoning_effort: str = "low",
    max_tokens: int = 2048,
    base_url: str = DEFAULT_BASE_URL,
    model: str | None = None,
    auto_start: bool = True,
    model_profile: str = "auto",
    workspace_dir: str | None = None,
    response_format: dict[str, Any] | None = None,
    timeout: int = 300,
) -> dict[str, Any]:
    ws_path: Path | None = None
    if workspace_dir is not None:
        if is_unc_path(workspace_dir):
            raise ValueError(f"UNC workspace_dir '{workspace_dir}' is blocked by security policy.")
        ws_path = Path(workspace_dir).resolve()

    if auto_start:
        st = ensure_server_running(base_url, profile=model_profile)
    else:
        st = get_status(base_url)
    active_model = _resolve_active_model(model, model_profile, st)

    t0 = time.time()
    context_blocks: list[str] = []
    for raw in file_paths or []:
        if is_unc_path(raw):
            raise ValueError(f"UNC file path '{raw}' is blocked by security policy.")
        if ws_path is not None:
            p = _resolve_in_workspace(raw, ws_path)
        else:
            p = Path(raw).resolve()
            if _is_blocked_path(p):
                raise ValueError(f"Access to protected path '{p}' is blocked.")
        if p.exists() and p.is_file() and not _is_blocked_path(p):
            txt = _truncate(p.read_text(encoding="utf-8", errors="replace"), limit=16000)
            context_blocks.append(f"### File: {p}\n```\n{txt}\n```")

    full_user = prompt
    if context_blocks:
        full_user = "\n\n".join(context_blocks) + "\n\n### Request\n" + prompt

    messages = [
        {"role": "system", "content": system_prompt or "You are a concise, accurate coding assistant."},
        {"role": "user", "content": full_user},
    ]
    data = _call_chat(
        messages=messages,
        base_url=base_url,
        model=active_model,
        reasoning_effort=reasoning_effort,
        max_tokens=max_tokens,
        timeout=timeout,
        response_format=response_format,
    )
    msg = data["choices"][0]["message"]
    return {
        "model": active_model,
        "content": (msg.get("content") or "").strip(),
        "reasoning": (msg.get("reasoning_content") or "").strip(),
        "timings": data.get("timings", {}),
        "elapsed_s": round(time.time() - t0, 2),
    }


def run_coding_task(
    task: str,
    workspace_dir: str,
    allowed_files: list[str] | None = None,
    validation_command: str | None = None,
    max_iterations: int = 15,
    reasoning_effort: str = "low",
    base_url: str = DEFAULT_BASE_URL,
    model: str | None = None,
    auto_start: bool = True,
    model_profile: str = "auto",
    allowed_file_globs: list[str] | None = None,
    read_only: bool = False,
    system_prompt: str | None = None,
    shell_allowlist: list[str] | None = None,
    extra_blocked_patterns: list[str] | None = None,
    extra_env: dict[str, str] | None = None,
    stop_check: Callable[[], bool] | None = None,
    audit_hook: Callable[[dict[str, Any]], None] | None = None,
    max_tokens: int = 4096,
    command_timeout: int = 120,
    sandbox_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if is_unc_path(workspace_dir):
        raise ValueError(f"UNC workspace_dir '{workspace_dir}' is blocked by security policy.")
    ws = Path(workspace_dir).resolve()
    if not ws.exists() or not ws.is_dir():
        raise ValueError(f"workspace_dir does not exist or is not a directory: {ws}")

    if auto_start:
        st = ensure_server_running(base_url, profile=model_profile)
    else:
        st = get_status(base_url)
    active_model = _resolve_active_model(model, model_profile, st)

    t0 = time.time()
    allowed_set = _normalize_allowed(allowed_files, ws)
    toolbox = WorkspaceToolbox(
        ws,
        allowed_files=allowed_set,
        allowed_file_globs=allowed_file_globs,
        read_only=read_only,
        shell_allowlist=shell_allowlist,
        extra_blocked_patterns=extra_blocked_patterns,
        extra_env=extra_env,
        audit_hook=audit_hook,
        command_timeout=command_timeout,
        sandbox_config=sandbox_config,
    )

    prompt_parts = [f"Workspace: {ws}", f"Task:\n{task}"]
    if allowed_files:
        prompt_parts.append("Allowed Files (ONLY modify these):\n- " + "\n- ".join(allowed_files))
    if allowed_file_globs:
        prompt_parts.append("Allowed File Globs:\n- " + "\n- ".join(allowed_file_globs))
    if validation_command and not read_only:
        prompt_parts.append(f"Validation Command (run via RunCommand before calling done):\n{validation_command}")

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt or SYSTEM_PROMPT},
        {"role": "user", "content": "\n\n".join(prompt_parts)},
    ]

    schemas = READONLY_TOOL_SCHEMAS if read_only else TOOL_SCHEMAS
    summary = ""
    iterations_used = 0
    stopped = False
    hit_max_iterations = False

    for idx in range(max_iterations):
        if stop_check and stop_check():
            stopped = True
            summary = "Stopped by external stop_check."
            break

        iterations_used = idx + 1
        if _messages_char_len(messages) > COMPACTION_CHAR_THRESHOLD:
            _compact_tool_messages(messages)

        try:
            data = _call_chat(
                messages=messages,
                base_url=base_url,
                model=active_model,
                tools=schemas,
                reasoning_effort=reasoning_effort,
                max_tokens=max_tokens,
            )
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            if exc.code == 400 and ("exceed_context_size" in err_body.lower() or "context" in err_body.lower()):
                _compact_tool_messages(messages, keep_recent=2)
                data = _call_chat(
                    messages=messages,
                    base_url=base_url,
                    model=active_model,
                    tools=schemas,
                    reasoning_effort=reasoning_effort,
                    max_tokens=max_tokens,
                )
            else:
                raise

        msg = data["choices"][0]["message"]
        tool_calls = msg.get("tool_calls") or []
        messages.append(
            {
                "role": "assistant",
                "content": msg.get("content") or "",
                **({"tool_calls": tool_calls} if tool_calls else {}),
            }
        )

        if not tool_calls:
            summary = (msg.get("content") or "").strip() or "(completed without tool call)"
            break

        for tc in tool_calls:
            fn = tc["function"]["name"]
            raw_args = tc["function"].get("arguments") or "{}"
            try:
                args = json.loads(raw_args)
            except json.JSONDecodeError as exc:
                result = f"ERROR: invalid JSON arguments: {exc}"
                messages.append({"role": "tool", "tool_call_id": tc.get("id", f"c_{idx}"), "content": result})
                continue

            if fn == "done":
                summary = args.get("summary") or (msg.get("content") or "").strip()
                break

            result = toolbox.execute(fn, args)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.get("id", f"c_{idx}"),
                    "content": result,
                }
            )
        if summary:
            break
    else:
        hit_max_iterations = True
        summary = f"Reached max_iterations ({max_iterations}) before calling done."

    validation_result: dict[str, Any] | None = None
    if validation_command and not read_only and not stopped:
        ok, reason = validate_shell_command(
            validation_command,
            shell_allowlist=shell_allowlist,
            extra_blocked_patterns=extra_blocked_patterns,
        )
        if not ok:
            if audit_hook:
                try:
                    audit_hook(
                        {
                            "tool": "validation_command",
                            "command": validation_command,
                            "policy_decision": f"deny: {reason}",
                        }
                    )
                except Exception:
                    pass
            validation_result = {
                "command": validation_command,
                "exit_code": 126,
                "passed": False,
                "blocked": True,
                "output": f"ERROR: Validation command blocked by safety policy: {reason}",
            }
        else:
            val_exec: str | list[str] = (
                _parse_direct_argv(validation_command, extra_env, workspace=ws)
                if shell_allowlist is not None
                else validation_command
            )
            vr = _run_process_tree(
                val_exec,
                cwd=ws,
                timeout=command_timeout,
                env=extra_env,
                sandbox=True,
                sandbox_config=sandbox_config,
            )
            if audit_hook:
                try:
                    audit_hook(
                        {
                            "tool": "validation_command",
                            "command": validation_command,
                            "exit_code": vr["exit_code"],
                            "timed_out": vr["timed_out"],
                            "policy_decision": "allow",
                        }
                    )
                except Exception:
                    pass
            validation_result = {
                "command": validation_command,
                "exit_code": vr["exit_code"],
                "passed": vr["exit_code"] == 0,
                "timed_out": vr["timed_out"],
                "output": _truncate((vr["stdout"] + "\n" + vr["stderr"]).strip(), limit=4000),
            }

    git_diff_stat = ""
    if (ws / ".git").exists():
        gd = _run_process_tree(["git", "-C", str(ws), "status", "--short"], cwd=ws, timeout=10)
        if gd["exit_code"] == 0:
            git_diff_stat = gd["stdout"].strip()

    return {
        "model": active_model,
        "summary": summary,
        "workspace_dir": str(ws),
        "files_changed": toolbox.files_changed,
        "git_status": git_diff_stat,
        "validation": validation_result,
        "iterations": iterations_used,
        "hit_max_iterations": hit_max_iterations,
        "stopped": stopped,
        "elapsed_s": round(time.time() - t0, 2),
    }


def main() -> None:
    profile_choices = ["auto", "qwen4", "qwen3.8-flash-next", "qwen3.8-27b"]
    parser = argparse.ArgumentParser(
        description="Local Qwen coding sub-agent (Qwen4-35B-A3B / Qwen3.8-Flash-Next / Qwen3.8-27B)"
    )
    sub = parser.add_subparsers(dest="cmd")

    p_task = sub.add_parser("task", help="Run an agentic coding task in a workspace")
    p_task.add_argument("-p", "--prompt", required=True)
    p_task.add_argument("--cwd", default=os.getcwd())
    p_task.add_argument("--allowed-files", nargs="*")
    p_task.add_argument("--validate")
    p_task.add_argument("--max-iter", type=int, default=15)
    p_task.add_argument("--reasoning", default="low", choices=["off", "low", "high", "xhigh"])
    p_task.add_argument("--profile", default="auto", choices=profile_choices)
    p_task.add_argument("--no-auto-start", action="store_true")
    p_task.add_argument("--json", action="store_true")

    p_ask = sub.add_parser("ask", help="Fast single-turn Qwen query")
    p_ask.add_argument("-p", "--prompt", required=True)
    p_ask.add_argument("--system")
    p_ask.add_argument("--files", nargs="*")
    p_ask.add_argument("--reasoning", default="low", choices=["off", "low", "high", "xhigh"])
    p_ask.add_argument("--max-tokens", type=int, default=2048)
    p_ask.add_argument("--profile", default="auto", choices=profile_choices)
    p_ask.add_argument("--no-auto-start", action="store_true")
    p_ask.add_argument("--json", action="store_true")

    p_st = sub.add_parser("status", help="Check Qwen server and GPU VRAM")
    p_st.add_argument("--ensure", action="store_true")
    p_st.add_argument("--profile", default="auto", choices=profile_choices)

    args = parser.parse_args()
    if args.cmd == "status":
        res = ensure_server_running(profile=args.profile) if args.ensure else get_status()
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return

    if args.cmd == "ask":
        res = ask_qwen(
            prompt=args.prompt,
            system_prompt=args.system,
            file_paths=args.files,
            reasoning_effort=args.reasoning,
            max_tokens=args.max_tokens,
            auto_start=not args.no_auto_start,
            model_profile=args.profile,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False) if args.json else res["content"])
        return

    if args.cmd == "task":
        res = run_coding_task(
            task=args.prompt,
            workspace_dir=args.cwd,
            allowed_files=args.allowed_files,
            validation_command=args.validate,
            max_iterations=args.max_iter,
            reasoning_effort=args.reasoning,
            auto_start=not args.no_auto_start,
            model_profile=args.profile,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False) if args.json else res["summary"])
        return

    parser.print_help()


if __name__ == "__main__":
    main()
