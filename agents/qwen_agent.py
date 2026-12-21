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
import io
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
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Callable

from qwen_public_repo import PUBLIC_REPO_SCHEMA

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
5. Keep tool calls small: one focused edit at a time. Split long new files into a minimal valid skeleton followed by small Edit calls; never send a large file in one tool call.
6. Run the validation command (or relevant syntax/test checks) after editing and fix any failures.
7. Never ask the user questions. Decide sensibly from the codebase and instructions.
8. When finished, call `done` with a concise, factual summary (files changed, checks run, results).
"""

CONTEXT_FALLBACK_TOKENS = {
    "qwen4-35b-a3b": 65_536,  # Standalone Qwen4 can launch at 64K when VRAM is tight.
    "qwen3.8-flash-next": 65_536,
    "qwen3.8-27b": 131_072,
}
CONTEXT_UNKNOWN_TOKENS = 32_768
CONTEXT_TOOL_PREVIEW_CHARS = 480
CONTEXT_TOOL_MARKER = "[Earlier tool result; excerpt only. Re-read the source if needed.]"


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


_MODEL_TRACE_PATH: ContextVar[Path | None] = ContextVar("model_trace_path", default=None)


def active_model_http_trace() -> Path | None:
    return _MODEL_TRACE_PATH.get()


@contextmanager
def model_http_trace(path: Path):
    """Opt in to raw loopback model traffic for the current run only."""
    if not path.is_absolute() or not path.parent.is_dir():
        raise ValueError("Provide an absolute trace path in an existing private directory.")
    with path.open("x", encoding="utf-8"):
        pass
    token = _MODEL_TRACE_PATH.set(path)
    try:
        yield
    finally:
        _MODEL_TRACE_PATH.reset(token)


def _http_json(url: str, payload: dict[str, Any] | None = None, timeout: int = 10) -> dict[str, Any]:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers)
    local = _is_local_url(url)
    target = urllib.parse.urlparse(url)
    trace = _MODEL_TRACE_PATH.get() if (
        local and payload is not None and target.path.endswith("/chat/completions")
    ) else None
    if local:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        open_request = opener.open
    else:
        open_request = urllib.request.urlopen
    request_id = uuid.uuid4().hex if trace else ""
    started = time.monotonic()

    def record(event: str, **fields: Any) -> None:
        if trace is None:
            return
        row = {"event": event, "request_id": request_id, "unix_time": time.time(),
               "elapsed_ms": round((time.monotonic() - started) * 1000), **fields}
        with trace.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")

    record("request", path=target.path, timeout_seconds=timeout, payload=payload)
    try:
        with open_request(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            if trace is not None:
                record("response", status=resp.status, body=body)
    except urllib.error.HTTPError as exc:
        if trace is not None:
            try:
                raw = exc.read()
            except (OSError, AttributeError):
                raw = b""
            finally:
                exc.close()
            record("http_error", status=exc.code, body=raw.decode("utf-8", errors="replace"))
            # Tracing must not consume the error body before callers classify it.
            raise urllib.error.HTTPError(exc.url, exc.code, exc.reason, exc.headers,
                                         io.BytesIO(raw)) from exc
        raise
    except OSError as exc:
        record("transport_error", error_type=type(exc).__name__)
        raise
    return json.loads(body)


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


_CONTEXT_ROLE = ContextVar("qwen_context_role", default=None)


@contextmanager
def context_role(role, audit_hook=None):
    token = _CONTEXT_ROLE.set((role, audit_hook, {}))
    try:
        yield
    finally:
        _CONTEXT_ROLE.reset(token)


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

    import qwen_context
    budget_context = _CONTEXT_ROLE.get()
    if budget_context:
        role, audit, slots = budget_context
        local = _is_local_url(base_url)
        root = _server_root(base_url)
        key = (root, model)
        if local and key not in slots:
            slots[key] = qwen_context.locate_running_slot(root, model, _http_json)
        metrics = qwen_context.prompt_guard(payload, root, role, local, _http_json, slots.get(key))
        if not metrics["fits"] and tools:
            for keep in (4, 2, 0):
                if _compact_tool_messages(messages, keep_recent=keep):
                    metrics = qwen_context.prompt_guard(payload, root, role, local, _http_json, slots.get(key))
                    if metrics["fits"]:
                        break
        if audit:
            audit({**metrics, "model": model})
        if not metrics["fits"]:
            raise qwen_context.ContextBudgetError(
                f"{role} prompt exceeds its input budget ({metrics['input_count']} / "
                f"{metrics['input_budget']}, {metrics['count_source']}); split the task or narrow its files."
            )

    url = f"{base_url.rstrip('/')}/chat/completions"
    t0 = time.time()
    def request():
        result = _http_json(url, payload=payload, timeout=timeout)
        if budget_context and audit:
            usage = result.get("usage") or {}
            timings = result.get("timings") or {}
            audit({"action": "context_runtime_usage", "role": role, "model": model,
                   "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens"),
                   "cached_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
                   "prefill_ms": timings.get("prompt_ms"), "generation_ms": timings.get("predicted_ms"),
                   "elapsed_ms": round((time.time() - t0) * 1000)})
        return result

    try:
        return request()
    except urllib.error.HTTPError as exc:
        elapsed = time.time() - t0
        if exc.code in (502, 503) and elapsed < 15.0:
            time.sleep(3.0)
            return request()
        raise
    except urllib.error.URLError as exc:
        elapsed = time.time() - t0
        reason = getattr(exc, "reason", None)
        is_timeout = isinstance(reason, (TimeoutError, socket.timeout))
        if not is_timeout and elapsed < 15.0:
            time.sleep(3.0)
            return request()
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


def _exact_workspace_file(raw: str, workspace: Path) -> tuple[str, Path]:
    if not isinstance(raw, str) or not raw or len(raw) > 240 or raw.strip() != raw:
        raise ValueError("Expected a short exact workspace-relative file path.")
    rel = raw.replace(chr(92), "/")
    parts = rel.split("/")
    if (
        any(not part or part in {".", ".."} or part.rstrip(" .") != part for part in parts)
        or re.search(r'[<>:"|?*\[\]\x00-\x1f\x7f]', rel)
        or any(PureWindowsPath(part).is_reserved() or part.casefold() == ".qwen-team" for part in parts)
    ):
        raise ValueError("Use exact relative file paths, not aliases, globs, or parent paths.")
    path = _resolve_in_workspace(rel, workspace)
    lexical = workspace.joinpath(*parts)
    if path != lexical or path.is_dir():
        raise ValueError("Use a real file path inside the workspace, not a directory or link.")
    return rel, path


def _conventional_test_file(rel: str) -> bool:
    parts = rel.casefold().split("/")
    if any(part in {"test", "tests", "__tests__", "spec", "specs", "testdata", "__mocks__", "fixtures", "snapshots", "__snapshots__", "e2e"} for part in parts[:-1]):
        return True
    name = parts[-1]
    return (
        name == "conftest.py"
        or name.startswith("test_")
        or bool(re.search(r'(?:_test\.|\.(?:test|spec)\.|(?:tests?|spec)\.(?:java|kt|cs|rb|php|swift|scala)$|\.snap$)', name))
    )


def _parse_scope_request(args: dict[str, Any], workspace: Path) -> dict[str, Any]:
    if set(args) != {"paths", "reason"}:
        raise ValueError("Provide only paths and reason for scope expansion.")
    paths, reason = args["paths"], args["reason"]
    if not isinstance(paths, list) or not 1 <= len(paths) <= 12:
        raise ValueError("Provide between one and twelve exact intended file paths.")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
        raise ValueError("Give a specific, short reason of at most 500 characters.")
    if any(ord(char) < 32 or ord(char) == 127 for char in reason):
        raise ValueError("Give the reason on a single line.")
    names = []
    seen = set()
    for raw in paths:
        rel, path = _exact_workspace_file(raw, workspace)
        if path not in seen:
            names.append(rel)
            seen.add(path)
    return {"paths": names, "reason": reason.strip()}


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
    resolve_host_exe: bool = True,
) -> list[str]:
    tokens = [t.strip('"').strip("'") for t in shlex.split(cmd, posix=False)]
    if not tokens:
        return tokens
    exe = tokens[0]
    if not resolve_host_exe:
        # Container / non-host execution: keep bare executable name so it resolves inside the sandbox/container PATH.
        if Path(exe).is_absolute() or "\\" in exe or "/" in exe or ":" in exe:
            raise ValueError(f"Container sandbox requires bare executable name, not host path: {exe}")
        return tokens
    if not Path(exe).is_absolute():
        search_path = (extra_env or {}).get("PATH") or os.environ.get("PATH")
        resolved = shutil.which(exe, path=search_path)
        if os.name == "nt" and _normalize_exe_token(exe) == "python":
            # Windows Store execution aliases can appear on PATH without an interpreter.
            if not resolved or "windowsapps" in str(resolved).lower():
                interpreter = Path(sys.executable).resolve() if sys.executable else None
                if not interpreter or not interpreter.is_file() or "windowsapps" in str(interpreter).lower():
                    raise ValueError("No usable Python interpreter was found for the Windows runner.")
                resolved = str(interpreter)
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


def _resolve_sandbox_config(config: dict[str, Any] | None) -> dict[str, Any]:
    if config is not None:
        return config if isinstance(config, dict) else {}
    policy_path = ROOT_DIR / "qwen-team-policy.json"
    if policy_path.is_file():
        try:
            policy = json.loads(policy_path.read_text(encoding="utf-8"))
            if isinstance(policy, dict) and isinstance(policy.get("sandbox"), dict):
                return policy["sandbox"]
        except (OSError, ValueError):
            pass
    return {}


def _is_docker_sandbox(sandbox_config: dict[str, Any] | None) -> bool:
    cfg = _resolve_sandbox_config(sandbox_config)
    return str(cfg.get("runner") or "os").strip().lower() == "docker"


def _is_go_test(tokens: list[str]) -> bool:
    return len(tokens) >= 2 and _normalize_exe_token(tokens[0]) == "go" and tokens[1] == "test"


def _container_validation_argv(
    command: str,
    env: dict[str, str] | None = None,
    workspace: Path | None = None,
    *,
    resolve_host_exe: bool = False,
) -> list[str]:
    argv = _parse_direct_argv(command, extra_env=env, workspace=workspace, resolve_host_exe=resolve_host_exe)
    if not _is_go_test(argv):
        return argv
    # Do not let a plan suppress JSON or change the fresh-run requirement.
    args = []
    for arg in argv[2:]:
        norm = arg[1:] if arg.startswith("--") and len(arg) > 2 else arg
        flag = norm.split("=", 1)[0]
        if norm in ("-json", "-json=true", "-count=1", "-test.count=1"):
            continue
        if flag in ("-json", "-count", "-test.count", "-args") or arg == "--":
            raise ValueError("Go validation uses JSON and a fresh single run; remove conflicting test flags.")
        args.append(arg)
    return [*argv[:2], "-json", "-count=1", *args]


def _go_test_evidence(output: str) -> dict[str, Any]:
    started: set[tuple[str, str]] = set()
    passed: set[tuple[str, str]] = set()
    cached: set[str] = set()
    failed = False
    for line in output.splitlines():
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        package, test = event.get("Package"), event.get("Test")
        if not isinstance(package, str) or not package:
            continue
        action = event.get("Action")
        if action in ("fail", "build-fail"):
            failed = True
        out = event.get("Output")
        if not test and action == "output" and isinstance(out, str) and re.fullmatch(r"ok\s+\S+\s+\(cached\)", out.strip()):
            cached.add(package)
        if not isinstance(test, str) or not test:
            continue
        key = (package, test)
        if action == "run":
            started.add(key)
        elif action == "pass" and key in started:
            passed.add(key)
    count = sum(package not in cached for package, _ in passed)
    verified = bool(count and not failed)
    return {
        "verified": verified,
        "tests_executed": count if verified else 0,
        "runner_detected": "go",
        "reason": f"Go ran {count} passing test case(s)" if verified else "No fresh passing Go test case was verified.",
    }


TEST_RUNNER_ALLOW_PREFIXES: tuple[tuple[str, ...], ...] = (
    ("pytest",),
    ("python", "-m", "pytest"),
    ("python3", "-m", "pytest"),
    ("py", "-m", "pytest"),
    ("python", "-m", "unittest"),
    ("python3", "-m", "unittest"),
    ("py", "-m", "unittest"),
    ("npm", "test"),
    ("npm", "run", "test"),
    ("npx", "vitest"),
    ("npx", "jest"),
    ("vitest",),
    ("jest",),
    ("node", "--test"),
    ("go", "test"),
    ("cargo", "test"),
    ("dotnet", "test"),
)

ZERO_TEST_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bRan\s+0\s+tests?\b", re.IGNORECASE),
    re.compile(r"\bno\s+tests?\s+ran\b", re.IGNORECASE),
    re.compile(r"\bcollected\s+0\s+items?\b", re.IGNORECASE),
    re.compile(r"\bno\s+tests?\s+found\b", re.IGNORECASE),
    re.compile(r"\[no\s+test\s+files\]", re.IGNORECASE),
    re.compile(r"\[no\s+tests?\s+to\s+run\]", re.IGNORECASE),
    re.compile(r"\b0\s+passed\b.*\b0\s+failed\b", re.IGNORECASE),
    re.compile(r"\btest\s+result:\s*ok\.\s*0\s+passed;", re.IGNORECASE),
    re.compile(r"\bTotal\s+tests:\s*0\b", re.IGNORECASE),
)


def is_real_test_command(cmd: str) -> bool:
    """Return True only when cmd invokes a recognized test runner (not git status, py_compile, etc.)."""
    s = (cmd or "").strip()
    if not s:
        return False
    try:
        tokens = [t.strip('"').strip("'") for t in shlex.split(s, posix=False)]
    except ValueError:
        return False
    if not tokens:
        return False
    exe = _normalize_exe_token(tokens[0])
    norm = [exe] + [t.lower() for t in tokens[1:]]
    for prefix in TEST_RUNNER_ALLOW_PREFIXES:
        if len(norm) >= len(prefix) and tuple(norm[: len(prefix)]) == prefix:
            return True
    return False


def parse_test_execution_evidence(
    output: str,
    exit_code: int,
    command: str = "",
) -> dict[str, Any]:
    """Deterministically verify that at least 1 real test case executed and passed."""
    text = output or ""
    if command and not is_real_test_command(command):
        return {
            "verified": False,
            "tests_executed": 0,
            "runner_detected": "non_test_command",
            "reason": f"Command '{command}' is not a recognized test runner.",
        }
    if exit_code != 0:
        return {
            "verified": False,
            "tests_executed": 0,
            "runner_detected": "failed",
            "reason": f"Validation command exited with non-zero code {exit_code}.",
        }
    if command and _is_go_test([t.strip('"').strip("'") for t in shlex.split(command, posix=False)]):
        return _go_test_evidence(text)
    for pat in ZERO_TEST_PATTERNS:
        m = pat.search(text)
        if m:
            return {
                "verified": False,
                "tests_executed": 0,
                "runner_detected": "zero_tests",
                "reason": f"0 test cases executed ({m.group(0).strip()}).",
            }

    # 1. Python unittest: "Ran 12 tests in 0.42s"
    m = re.search(r"\bRan\s+(\d+)\s+tests?\s+in\b", text)
    if m:
        count = int(m.group(1))
        ok = re.search(r"(?m)^OK(?: \(([^\n]*)\))?\s*$", text)
        nonpasses = sum(int(n) for n in re.findall(r"(?:skipped|expected failures)=(\d+)", (ok.group(1) or "") if ok else ""))
        if ok and count > nonpasses:
            return {"verified": True, "tests_executed": count - nonpasses, "runner_detected": "unittest", "reason": f"unittest passed {count - nonpasses} test(s)"}
        return {"verified": False, "tests_executed": count, "runner_detected": "unittest", "reason": f"unittest reported {count} test(s) without OK"}

    # 2. pytest: "5 passed" (with no failed/error)
    m = re.search(r"\b(\d+)\s+passed\b", text)
    if m and not re.search(r"\b[1-9]\d*\s+(?:failed|errors?)\b", text, re.IGNORECASE):
        count = int(m.group(1))
        if count >= 1:
            return {"verified": True, "tests_executed": count, "runner_detected": "pytest_or_js", "reason": f"{count} test(s) passed"}

    # 3. Rust cargo test: "test result: ok. 4 passed; 0 failed;"
    cargo_counts = [int(x) for x in re.findall(r"test\s+result:\s*ok\.\s*(\d+)\s+passed;\s*0\s+failed;", text)]
    if cargo_counts:
        total = sum(cargo_counts)
        if total >= 1:
            return {"verified": True, "tests_executed": total, "runner_detected": "cargo", "reason": f"cargo test passed {total} test(s)"}

    # 4. .NET dotnet test: "Passed!  - Failed:     0, Passed:     3"
    m = re.search(r"Passed!\s*-\s*Failed:\s*0,\s*Passed:\s*(\d+)", text)
    if m:
        count = int(m.group(1))
        if count >= 1:
            return {"verified": True, "tests_executed": count, "runner_detected": "dotnet", "reason": f"dotnet test passed {count} test(s)"}

    # 5. Node test runner: "# tests 3" / "# pass 3" / "# fail 0"
    m_pass = re.search(r"(?m)^#\s+pass\s+(\d+)\b", text)
    m_fail = re.search(r"(?m)^#\s+fail\s+(\d+)\b", text)
    if m_pass and (not m_fail or int(m_fail.group(1)) == 0):
        count = int(m_pass.group(1))
        if count >= 1:
            return {"verified": True, "tests_executed": count, "runner_detected": "node_test", "reason": f"node --test passed {count} test(s)"}

    # 6. TAP output: counting only passing, non-skipped test results.
    tap_ok = [line for line in text.splitlines() if re.match(r"^ok\s+\d+\b", line) and not re.search(r"#\s*(?:skip|todo)\b", line, re.I)]
    if tap_ok and not re.search(r"(?m)^not\s+ok\s+\d+\b", text):
        return {"verified": True, "tests_executed": len(tap_ok), "runner_detected": "tap", "reason": f"TAP reported {len(tap_ok)} passing test(s)"}

    return {
        "verified": False,
        "tests_executed": 0,
        "runner_detected": "unknown",
        "reason": "Exit code was 0, but no executed test-case count could be verified in test output.",
    }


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


class _Win32SandboxJob:
    """Windows kernel Job Object enforcing process limits, memory limits, UI isolation, and kill-on-close."""

    def __init__(self, max_processes: int = 64, max_memory_mb: int = 4096) -> None:
        self.handle: int = 0
        self.ui_restricted: bool = False
        self.active: bool = False
        if os.name != "nt":
            return

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        class JOBOBJECT_BASIC_UI_RESTRICTIONS(ctypes.Structure):
            _fields_ = [("UIRestrictionsClass", ctypes.c_uint32)]

        kernel32 = ctypes.windll.kernel32
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        kernel32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        kernel32.SetInformationJobObject.restype = ctypes.c_int
        kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.AssignProcessToJobObject.restype = ctypes.c_int
        kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.TerminateJobObject.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        self._kernel32 = kernel32

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return
        self.handle = int(job)

        ext = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        ext.BasicLimitInformation.LimitFlags = 0x2000 | 0x0400 | 0x0008 | 0x0200
        ext.BasicLimitInformation.ActiveProcessLimit = max(4, int(max_processes))
        ext.JobMemoryLimit = max(256, int(max_memory_mb)) * 1024 * 1024
        ok_ext = kernel32.SetInformationJobObject(
            ctypes.c_void_p(self.handle),
            9,
            ctypes.byref(ext),
            ctypes.sizeof(ext),
        )
        if ok_ext:
            self.active = True

        ui = JOBOBJECT_BASIC_UI_RESTRICTIONS()
        ui.UIRestrictionsClass = 0x000000FF
        ok_ui = kernel32.SetInformationJobObject(
            ctypes.c_void_p(self.handle),
            4,
            ctypes.byref(ui),
            ctypes.sizeof(ui),
        )
        self.ui_restricted = bool(ok_ui)

    def assign(self, proc_handle: int) -> bool:
        if not self.handle or not self.active:
            return False
        return bool(self._kernel32.AssignProcessToJobObject(ctypes.c_void_p(self.handle), ctypes.c_void_p(proc_handle)))

    def terminate_and_close(self) -> None:
        if not self.handle:
            return
        try:
            self._kernel32.TerminateJobObject(ctypes.c_void_p(self.handle), 1)
        except Exception:
            pass
        try:
            self._kernel32.CloseHandle(ctypes.c_void_p(self.handle))
        except Exception:
            pass
        self.handle = 0


def _parse_positive_int(raw: Any, default: int, label: str) -> int:
    val = default if raw is None else raw
    if isinstance(val, bool):
        raise ValueError(f"{label} must be a positive integer, not boolean.")
    parsed = int(val)
    if parsed <= 0:
        raise ValueError(f"{label} must be positive.")
    return parsed


def _docker_sandbox_settings(config: dict[str, Any] | None) -> tuple[str, int, int]:
    cfg = _resolve_sandbox_config(config)
    raw_runner = cfg.get("runner")
    runner = (str(raw_runner).strip().lower() if raw_runner is not None else "os") or "os"
    if runner != "docker":
        raise ValueError("sandbox.runner must be 'docker' to use Docker sandbox.")
    image = str(cfg.get("docker_image") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@-]*", image):
        raise ValueError("Set sandbox.docker_image to an approved, locally available Linux Docker image.")
    processes = _parse_positive_int(cfg.get("max_processes"), 64, "Docker sandbox max_processes")
    memory = _parse_positive_int(cfg.get("max_memory_mb"), 4096, "Docker sandbox max_memory_mb")
    return image, processes, memory


def check_docker_sandbox(config: dict[str, Any] | None) -> dict[str, Any]:
    """Preflight without running a container or fetching an image."""
    try:
        image, _, _ = _docker_sandbox_settings(config)
        server = _run_process_tree(["docker", "info", "--format", "{{.OSType}}"], cwd=ROOT_DIR, timeout=8)
        if server["exit_code"] or server["stdout"].strip() != "linux":
            raise ValueError("A running Linux Docker engine is required when sandbox.runner is 'docker'.")
        inspected = _run_process_tree(["docker", "image", "inspect", "--format", "{{.Os}}", image], cwd=ROOT_DIR, timeout=8)
        if inspected["exit_code"] or inspected["stdout"].strip() != "linux":
            raise ValueError(f"Approved Linux Docker image '{image}' is not available locally.")
    except (OSError, ValueError, TypeError) as exc:
        return {"ok": False, "error": f"Docker sandbox not ready: {exc}"}
    return {"ok": True, "runner": "docker", "image": image}


def check_sandbox(config: dict[str, Any] | None) -> dict[str, Any]:
    """Preflight the configured sandbox runner ('os' or 'docker')."""
    cfg = _resolve_sandbox_config(config)
    raw_runner = cfg.get("runner")
    runner = (str(raw_runner).strip().lower() if raw_runner is not None else "os") or "os"
    if runner in ("os", "win32_job"):
        try:
            _parse_positive_int(cfg.get("max_processes"), 64, "OS sandbox max_processes")
            _parse_positive_int(cfg.get("max_memory_mb"), 4096, "OS sandbox max_memory_mb")
        except (ValueError, TypeError) as exc:
            return {"ok": False, "error": f"Invalid OS sandbox limits: {exc}"}
        return {"ok": True, "runner": "os", "image": str(cfg.get("docker_image") or "").strip()}
    if runner == "docker":
        return check_docker_sandbox(cfg)
    return {"ok": False, "error": f"Unsupported sandbox.runner '{runner}'. Use 'os' or 'docker'."}


def _run_process_tree(
    cmd: str | list[str],
    cwd: str | Path,
    timeout: int = 120,
    env: dict[str, str] | None = None,
    stdin_text: str | None = None,
    sandbox: bool = False,
    sandbox_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run infrastructure commands on the host, and sandboxed agent commands via OS Job Object or Linux Docker."""
    docker_name: str | None = None
    sandbox_tmp_root: Path | None = None
    win_job: _Win32SandboxJob | None = None
    run_cwd = Path(cwd)
    cfg = _resolve_sandbox_config(sandbox_config) if sandbox else {}
    raw_runner = cfg.get("runner")
    runner = (str(raw_runner).strip().lower() if raw_runner is not None else "os") or "os"
    use_docker = bool(sandbox and runner == "docker")
    sandbox_meta: dict[str, Any] = {
        "enabled": bool(sandbox),
        "runner": runner if sandbox else "none",
        "env_isolated": False,
        "os_job_object": False,
        "ui_restrictions": False,
        "docker": False,
    }

    if sandbox and runner not in ("os", "win32_job", "docker"):
        raise ValueError(f"Unsupported sandbox.runner '{runner}'. Use 'os' or 'docker'.")

    proc: subprocess.Popen[Any] | None = None
    try:
        if use_docker:
            image, max_procs, max_mem_mb = _docker_sandbox_settings(cfg)
            if isinstance(cmd, str) or not cmd:
                raise ValueError("Docker sandbox requires direct executable arguments, not a host shell.")
            executable, *args = cmd
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]*", executable):
                raise ValueError("Docker sandbox requires a bare container executable name.")
            ws_mount = str(run_cwd.resolve())
            if any(c in ws_mount for c in (',', '"', '\n', '\r')):
                raise ValueError("Workspace path cannot be represented as a Docker bind mount.")
            docker_name = f"qwen-test-{uuid.uuid4().hex}"
            argv = [
                "docker", "run", "--rm", "--name", docker_name,
                "--pull=never", "--network=none", "--read-only",
                "--tmpfs", "/tmp:rw,noexec,nosuid,size=256m",
                "--cap-drop=ALL", "--security-opt=no-new-privileges",
                "--pids-limit", str(max_procs), "--memory", f"{max_mem_mb}m",
                "--env", "HOME=/tmp", "--env", "XDG_CACHE_HOME=/tmp/.cache",
                "--env", "PYTHONUTF8=1", "--env", "PYTHONNOUSERSITE=1",
                "--env", "PYTHONDONTWRITEBYTECODE=1", "--env", "CI=1",
                "--env", "GIT_TERMINAL_PROMPT=0",
                "--mount", f"type=bind,source={ws_mount},target=/workspace",
                "--workdir", "/workspace", "--entrypoint", executable,
                *(["--interactive"] if stdin_text is not None else []),
                image, *args,
            ]
            run_env = os.environ.copy()
            run_cwd = ROOT_DIR
            sandbox_meta["docker"] = True
            sandbox_meta["env_isolated"] = True
        else:
            if isinstance(cmd, str):
                stripped = cmd.lstrip()
                if stripped.startswith('"'):
                    stripped = f"& {stripped}"
                argv = ["powershell.exe", "-NoProfile", "-Command", stripped]
            else:
                argv = list(cmd)
            if sandbox:
                os_max_procs = _parse_positive_int(cfg.get("max_processes"), 64, "OS sandbox max_processes")
                os_max_mem_mb = _parse_positive_int(cfg.get("max_memory_mb"), 4096, "OS sandbox max_memory_mb")
                if cfg.get("isolate_env", True):
                    run_env, sandbox_tmp_root = build_sandboxed_env(extra_env=env)
                    sandbox_meta["env_isolated"] = True
                else:
                    run_env = os.environ.copy()
                    if env:
                        run_env.update(env)
                if os.name == "nt":
                    win_job = _Win32SandboxJob(max_processes=os_max_procs, max_memory_mb=os_max_mem_mb)
            else:
                run_env = os.environ.copy()
                if env:
                    run_env.update(env)

        proc = subprocess.Popen(
            argv,
            cwd=str(run_cwd),
            env=run_env,
            stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0,
        )
        if win_job is not None and win_job.active:
            assigned = win_job.assign(int(getattr(proc, "_handle", 0)))
            sandbox_meta["os_job_object"] = assigned
            sandbox_meta["ui_restrictions"] = bool(assigned and win_job.ui_restricted)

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
        cleanup_error = ""
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            if win_job is not None:
                win_job.terminate_and_close()
            if os.name == "nt" and docker_name is None:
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
                proc.wait(timeout=5)
            except Exception:
                pass
            if docker_name is not None:
                try:
                    removed = subprocess.run(
                        ["docker", "rm", "--force", docker_name], cwd=str(ROOT_DIR),
                        env=run_env, capture_output=True, timeout=10, text=True,
                    )
                    if removed.returncode and "no such container" not in removed.stderr.lower():
                        cleanup_error = f" Verify that Docker container {docker_name} stopped."
                except (OSError, subprocess.TimeoutExpired):
                    cleanup_error = f" Verify that Docker container {docker_name} stopped."

        t_out.join(timeout=5)
        t_err.join(timeout=5)
    finally:
        if proc is not None and (proc.poll() if hasattr(proc, "poll") else proc.returncode) is None:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception:
                pass
            if docker_name is not None:
                try:
                    subprocess.run(
                        ["docker", "rm", "--force", docker_name], cwd=str(ROOT_DIR),
                        capture_output=True, timeout=10, text=True,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    pass
        if win_job is not None:
            win_job.terminate_and_close()
        if sandbox_tmp_root is not None:
            shutil.rmtree(sandbox_tmp_root, ignore_errors=True)

    stdout = b"".join(out_chunks).decode("utf-8", errors="replace")
    stderr = b"".join(err_chunks).decode("utf-8", errors="replace")
    rc = -1 if timed_out else (proc.returncode if proc.returncode is not None else -1)
    if timed_out:
        stderr = (stderr + f"\n[Command timed out after {timeout}s.{cleanup_error}]").strip()

    return {
        "exit_code": rc,
        "stdout": stdout,
        "stderr": stderr,
        "timed_out": timed_out,
        "sandbox_applied": sandbox_meta,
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

TOOL_SCHEMAS.append({
    "type": "function",
    "function": {
        "name": "FindTool",
        "description": "Find existing local workspace tools by keyword. No network or external services.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "Tool name or intended action"}},
            "required": ["query"],
        },
    },
})

NEED_SCOPE_EXPANSION_SCHEMA = {
    "type": "function",
    "function": {
        "name": "need_scope_expansion",
        "description": "Stop coding and ask Planner to review exact additional files. This does not grant access.",
        "parameters": {
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 12},
                "reason": {"type": "string", "minLength": 1, "maxLength": 500},
            },
            "required": ["paths", "reason"],
            "additionalProperties": False,
        },
    },
}


def _workspace_tool_schemas(read_only: bool, coder_scope_guard: bool) -> list[dict[str, Any]]:
    if read_only:
        return READONLY_TOOL_SCHEMAS
    if coder_scope_guard:
        return [*(item for item in TOOL_SCHEMAS if item["function"]["name"] != "RunCommand"), NEED_SCOPE_EXPANSION_SCHEMA]
    return TOOL_SCHEMAS


READONLY_TOOL_SCHEMAS: list[dict[str, Any]] = [
    t for t in TOOL_SCHEMAS if t["function"]["name"] in ("Read", "ListFiles", "Grep", "FindTool", "done")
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
        public_repo_lookup: Callable[[], dict[str, Any]] | None = None,
        coder_scope_guard: bool = False,
        approved_test_paths: list[str] | None = None,
        coder_test_globs: list[str] | None = None,
    ):
        self.public_repo_lookup = public_repo_lookup
        self.workspace = workspace.resolve()
        self.coder_scope_guard = coder_scope_guard and not read_only
        self.approved_test_paths = (
            {_exact_workspace_file(item, self.workspace)[1] for item in approved_test_paths or []}
            if self.coder_scope_guard else set()
        )
        self.coder_test_globs = coder_test_globs
        self.allowed_files = (allowed_files or set()) if self.coder_scope_guard else allowed_files
        self.allowed_file_globs = None if self.coder_scope_guard else allowed_file_globs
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

    def _resolve_write_path(self, raw: str) -> Path:
        if not self.coder_scope_guard:
            return _resolve_in_workspace(raw, self.workspace)
        rel, path = _exact_workspace_file(raw, self.workspace)
        if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
            raise ValueError("Coder may not modify special files or linked copies.")
        if (
            (_conventional_test_file(rel) or _matches_any_glob(rel.casefold(), self.coder_test_globs))
            and path not in self.approved_test_paths
        ):
            self._audit({"action": "immutable_test_write_blocked", "path": rel})
            raise ValueError("Protected test path. Ask Planner with need_scope_expansion; do not alter tests.")
        return path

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
            if name == "SearchPublicGitHub":
                if self.public_repo_lookup is None or args != {}:
                    return "ERROR: This tool requires an approved public query and accepts no arguments."
                return json.dumps(self.public_repo_lookup(), ensure_ascii=False)

            if name == "FindTool":
                query = str(args.get("query") or "").strip().casefold()[:160]
                words = query.split()
                catalog = _workspace_tool_schemas(self.read_only, self.coder_scope_guard)
                matches = []
                for schema in catalog:
                    tool = schema["function"]
                    title = tool["name"]
                    description = tool.get("description", "")
                    haystack = (title + " " + description).casefold()
                    if title != "FindTool" and (not words or all(word in haystack for word in words)):
                        matches.append((title.casefold() != query, title, description))
                return json.dumps([{"name": name, "description": desc} for _, name, desc in sorted(matches)[:5]], ensure_ascii=False)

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
                p = self._resolve_write_path(args["path"])
                self._check_write_allowed(p)
                p.parent.mkdir(parents=True, exist_ok=True)
                content = args["content"]
                p.write_text(content, encoding="utf-8")
                self._record_change(p)
                self._audit({"tool": "Write", "path": str(p.relative_to(self.workspace)), "policy_decision": "allow"})
                return f"Written {len(content)} chars to {p.relative_to(self.workspace)}"

            if name == "Edit":
                p = self._resolve_write_path(args["path"])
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
                if self.coder_scope_guard:
                    return "ERROR: Commands are disabled in guarded Coder mode. QA runs validation."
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
                exec_target = _parse_direct_argv(
                    cmd,
                    extra_env=self.extra_env,
                    workspace=self.workspace,
                    resolve_host_exe=not _is_docker_sandbox(self.sandbox_config),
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


def _compact_tool_messages(messages: list[dict[str, Any]], keep_recent: int) -> int:
    """Replace old large payloads with bounded excerpts without breaking tool-call pairs."""
    tool_indices = [i for i, message in enumerate(messages) if message["role"] == "tool"]
    old_indices = tool_indices[:max(0, len(tool_indices) - keep_recent)]
    if not old_indices:
        return 0
    calls_by_id = {
        call["id"]: call["function"]
        for message in messages for call in (message.get("tool_calls") or [])
        if "id" in call and isinstance(call.get("function"), dict)
    }
    compacted = 0
    for i in old_indices:
        message = messages[i]
        content = message.get("content") or ""
        call = calls_by_id.get(message.get("tool_call_id"), {})
        name = call.get("name", "tool")
        try:
            args = json.loads(call.get("arguments") or "{}")
        except (ValueError, TypeError):
            args = {}
        if not isinstance(args, dict):
            args = {}
        source = {
            key: str(args[key])[:180]
            for key in ("path", "start_line", "end_line", "pattern", "command")
            if key in args
        }
        if len(content) > CONTEXT_TOOL_PREVIEW_CHARS and not content.startswith(CONTEXT_TOOL_MARKER):
            half = CONTEXT_TOOL_PREVIEW_CHARS // 2
            label = f"{name} {json.dumps(source, ensure_ascii=False)}" if source else name
            message["content"] = f"{CONTEXT_TOOL_MARKER} {label}\n{content[:half]}\n…\n{content[-half:]}"
            compacted += 1
        if name in ("Write", "Edit") and len(call.get("arguments") or "") > 1000:
            call["arguments"] = json.dumps({"path": source.get("path", ""), "earlier_payload_omitted": True})
            compacted += 1
    return compacted


class _ContextBudget:
    """Per request/agent lifetime; use actual slot capacity on a local llama server."""
    def __init__(self, base_url: str, alias: str, status: dict[str, Any], max_tokens: int):
        self.ctx_tokens = CONTEXT_FALLBACK_TOKENS.get(alias.casefold(), CONTEXT_UNKNOWN_TOKENS)
        self.source = "fallback"
        self.max_tokens = max_tokens
        self.compacted = 0
        self.root: str | None = None
        if not _is_local_url(base_url):
            return
        self.root = _server_root(base_url)
        reported = status.get("n_ctx")
        if status.get("llama_swap"):
            self.root += "/upstream/" + urllib.parse.quote(alias, safe="")
            try:
                props = _http_json(f"{self.root}/props", timeout=2)
                reported = props["default_generation_settings"]["n_ctx"]
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                reported = None
        if type(reported) is int and reported > 0:
            self.ctx_tokens = reported
            self.source = "runtime"

    @property
    def input_tokens(self) -> int:
        return max(0, self.ctx_tokens - self.max_tokens - max(512, self.ctx_tokens // 20))

    def fits(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> bool:
        body = {"messages": messages}
        if tools:
            body["tools"] = tools
        # Cheap conservative byte estimate first. Ask the local tokenizer only near the budget.
        estimated = len(json.dumps(body, ensure_ascii=False).encode("utf-8")) + 64
        if estimated <= self.input_tokens:
            return True
        if self.root:
            try:
                rendered = _http_json(f"{self.root}/apply-template", payload=body, timeout=3)["prompt"]
                if not isinstance(rendered, str):
                    return False
                tokens = _http_json(
                    f"{self.root}/tokenize",
                    payload={"content": rendered, "add_special": True},
                    timeout=3,
                )["tokens"]
                if isinstance(tokens, list) and tokens:
                    return len(tokens) <= self.input_tokens
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                pass
        return False

    def prepare(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        recovery: bool = False,
    ) -> None:
        if not recovery and self.fits(messages, tools):
            return
        for keep in ((2, 1, 0) if recovery else (4, 2, 1, 0)):
            changed = _compact_tool_messages(messages, keep_recent=keep)
            self.compacted += changed
            if changed and self.fits(messages, tools):
                return
        raise RuntimeError(
            f"Prompt does not fit the model's context budget ({self.input_tokens:,} input tokens, "
            f"{self.max_tokens:,} reserved for output). Split the task or reduce the input."
        )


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
    if not _CONTEXT_ROLE.get():
        _ContextBudget(base_url, active_model, st, max_tokens).prepare(messages)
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


class ModelToolArgumentsError(RuntimeError):
    """The local model could not produce valid tool arguments after one retry."""


def _read_http_error_body(exc: urllib.error.HTTPError) -> str:
    try:
        return exc.read().decode("utf-8", errors="replace")
    except (OSError, AttributeError):
        return ""
    finally:
        exc.close()


def _is_malformed_tool_http_error(exc: urllib.error.HTTPError, body: str) -> bool:
    return exc.code == 500 and "failed to parse tool call arguments as json" in body.lower()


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
    public_repo_lookup: Callable[[], dict[str, Any]] | None = None,
    coder_scope_guard: bool = False,
    approved_test_paths: list[str] | None = None,
    coder_test_globs: list[str] | None = None,
) -> dict[str, Any]:
    coder_scope_guard = coder_scope_guard and not read_only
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
        public_repo_lookup=public_repo_lookup,
        coder_scope_guard=coder_scope_guard,
        approved_test_paths=approved_test_paths,
        coder_test_globs=[item.casefold() for item in coder_test_globs or []],
    )

    prompt_parts = [f"Workspace: {ws}"]
    if allowed_files:
        prompt_parts.append("Allowed Files (ONLY modify these):\n- " + "\n- ".join(allowed_files))
    if allowed_file_globs:
        prompt_parts.append("Allowed File Globs:\n- " + "\n- ".join(allowed_file_globs))
    effective_system = system_prompt or SYSTEM_PROMPT
    if coder_scope_guard:
        effective_system += (
            "\nGuarded Coder rules supersede the generic testing and completion instructions above. "
            "Use exact relative file names for writes. Never edit test files without a listed exact approval "
            "or work around the allowed-file rules. If you need another file, call need_scope_expansion "
            "with exact relative paths and one reason instead of done; this ends your turn without approval. "
            "Do not run commands: QA runs validation independently."
        )
        if toolbox.approved_test_paths:
            prompt_parts.append("Exact test exceptions (also require normal write allowlist):\n- " +
                                "\n- ".join(sorted(p.relative_to(ws).as_posix() for p in toolbox.approved_test_paths)))
    elif validation_command and not read_only:
        prompt_parts.append(f"Validation Command (run via RunCommand before calling done):\n{validation_command}")

    prompt_parts.append(f"Task:\n{task}")

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": effective_system},
        {"role": "user", "content": "\n\n".join(prompt_parts)},
    ]

    schemas = _workspace_tool_schemas(read_only, coder_scope_guard)
    if public_repo_lookup is not None:
        schemas = [*schemas, PUBLIC_REPO_SCHEMA]
    # Team requests already use the role-aware slot guard in _call_chat.
    budget = None if _CONTEXT_ROLE.get() else _ContextBudget(base_url, active_model, st, max_tokens)
    summary = ""
    iterations_used = 0
    stopped = False
    hit_max_iterations = False
    scope_expansion_request = None

    rejected_previous_response = False
    raise_output_on_retry = False
    for idx in range(max_iterations):
        if stop_check and stop_check():
            stopped = True
            summary = "Stopped by external stop_check."
            break

        iterations_used = idx + 1
        turn_effort = "off" if coder_scope_guard else reasoning_effort
        turn_limit = max(max_tokens, 8192) if coder_scope_guard and raise_output_on_retry else max_tokens
        if budget is not None:
            budget.max_tokens = turn_limit
            budget.prepare(messages, schemas)

        try:
            data = _call_chat(
                messages=messages,
                base_url=base_url,
                model=active_model,
                tools=schemas,
                reasoning_effort=turn_effort,
                max_tokens=turn_limit,
            )
        except urllib.error.HTTPError as exc:
            err_body = _read_http_error_body(exc)
            if exc.code == 400 and re.search(
                r"exceed_context_size|context_length_exceeded|context (?:size|length|window)", err_body, re.I
            ):
                if budget is None:
                    if not _compact_tool_messages(messages, keep_recent=0):
                        raise
                else:
                    budget.prepare(messages, schemas, recovery=True)
                data = _call_chat(
                    messages=messages,
                    base_url=base_url,
                    model=active_model,
                    tools=schemas,
                    reasoning_effort=turn_effort,
                    max_tokens=turn_limit,
                )
            elif _is_local_url(base_url) and _is_malformed_tool_http_error(exc, err_body):
                if stop_check and stop_check():
                    stopped = True
                    summary = "Stopped before retrying malformed model tool arguments."
                    break
                if audit_hook:
                    audit_hook({"action": "retry_malformed_model_tool_arguments", "http_status": 500})
                messages.append({"role": "user", "content":
                    "Your last response was rejected before its tools ran. Continue from the last "
                    "valid result. Make one small tool call with valid JSON; for large files, use "
                    "a short skeleton and several small edits. Do not repeat prior successful edits."})
                try:
                    data = _call_chat(messages=messages, base_url=base_url, model=active_model,
                                      tools=schemas, reasoning_effort=turn_effort,
                                      max_tokens=max(turn_limit, 8192) if coder_scope_guard else turn_limit)
                except urllib.error.HTTPError as retry_exc:
                    retry_body = _read_http_error_body(retry_exc)
                    if _is_malformed_tool_http_error(retry_exc, retry_body):
                        raise ModelToolArgumentsError(
                            "Local Coder returned malformed tool arguments twice for one step."
                        ) from retry_exc
                    raise
            else:
                raise

        choice = data["choices"][0]
        msg = choice["message"]
        tool_calls = msg.get("tool_calls") or []
        parsed = []
        rejection = None
        try:
            for tc in tool_calls:
                fn = tc["function"]["name"]
                raw_args = tc["function"]["arguments"]
                args = json.loads(raw_args)
                if not isinstance(fn, str) or not fn or not isinstance(args, dict):
                    raise ValueError("Tool arguments must be a JSON object.")
                # Reject values that Python accepts but strict JSON parsers reject.
                json.dumps(args, allow_nan=False)
                parsed.append((tc, fn, args))
        except (AttributeError, KeyError, TypeError, ValueError):
            rejection = "invalid_tool_arguments"
        if choice.get("finish_reason") == "length":
            rejection = "truncated_response"
        if coder_scope_guard and not rejection:
            requests = [args for _, fn, args in parsed if fn == "need_scope_expansion"]
            if requests:
                try:
                    if len(requests) != 1:
                        raise ValueError("Make exactly one scope expansion request.")
                    scope_expansion_request = _parse_scope_request(requests[0], ws)
                except (OSError, ValueError):
                    rejection = "invalid_scope_expansion_request"
                else:
                    # Scope requests take priority over all other calls in the response.
                    # Not even preceding valid writes in this batch may be executed.
                    summary = "Coder paused to request Planner review of additional files."
                    toolbox._audit({"action": "scope_expansion_requested", "paths": scope_expansion_request["paths"]})
                    break
        if rejection:
            # Never add the rejected assistant message or orphan tool replies to chat history.
            # Validate the entire batch first so retrying cannot repeat partial writes.
            if audit_hook:
                audit_hook({"action": "discarded_invalid_model_response",
                            "reason": rejection, "finish_reason": choice.get("finish_reason")})
            if rejected_previous_response:
                raise ModelToolArgumentsError("Local Coder sent two invalid or incomplete responses for one step.")
            rejected_previous_response = True
            raise_output_on_retry = choice.get("finish_reason") == "length"
            if audit_hook and coder_scope_guard and raise_output_on_retry:
                audit_hook({"action": "increase_output_budget_once",
                            "previous_max_tokens": turn_limit, "retry_max_tokens": max(max_tokens, 8192)})
            messages.append({"role": "user", "content":
                "The preceding response was discarded without running any of its tools. "
                "Resume from the last successful tool result. Make one small valid JSON tool call. "
                "For long files, write a short skeleton, then add one small section per edit. "
                "A scope request must have one call with at most 12 exact relative file paths and one short reason."})
            continue

        rejected_previous_response = False
        raise_output_on_retry = False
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

        for tc, fn, args in parsed:
            if fn == "done":
                summary = args.get("summary") or (msg.get("content") or "").strip() or "Completed."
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
    if validation_command and not read_only and not stopped and not coder_scope_guard:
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
            val_exec = _container_validation_argv(
                validation_command,
                env=extra_env,
                workspace=ws,
                resolve_host_exe=not _is_docker_sandbox(sandbox_config),
            )
            vr = _run_process_tree(
                val_exec,
                cwd=ws,
                timeout=command_timeout,
                env=extra_env,
                sandbox=True,
                sandbox_config=sandbox_config,
            )
            combined_val_out = (vr["stdout"] + "\n" + vr["stderr"]).strip()
            evidence = parse_test_execution_evidence(combined_val_out, vr["exit_code"], command=validation_command)
            if audit_hook:
                try:
                    audit_hook(
                        {
                            "tool": "validation_command",
                            "command": validation_command,
                            "exit_code": vr["exit_code"],
                            "timed_out": vr["timed_out"],
                            "tests_executed": evidence["tests_executed"],
                            "verified": evidence["verified"],
                            "sandbox_applied": vr.get("sandbox_applied"),
                            "policy_decision": "allow",
                        }
                    )
                except Exception:
                    pass
            validation_result = {
                "command": validation_command,
                "exit_code": vr["exit_code"],
                "passed": bool(vr["exit_code"] == 0 and evidence["verified"]),
                "verified": bool(evidence["verified"]),
                "tests_executed": int(evidence["tests_executed"]),
                "runner_detected": evidence["runner_detected"],
                "evidence_reason": evidence["reason"],
                "sandbox_applied": vr.get("sandbox_applied"),
                "timed_out": vr["timed_out"],
                "output": _truncate(combined_val_out, limit=4000),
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
        "context_budget": {"source": "role"} if budget is None else {
            "slot_tokens": budget.ctx_tokens,
            "input_tokens": budget.input_tokens,
            "source": budget.source,
            "compacted_payloads": budget.compacted,
        },
        "files_changed": toolbox.files_changed,
        "git_status": git_diff_stat,
        "validation": validation_result,
        "iterations": iterations_used,
        "hit_max_iterations": hit_max_iterations,
        "stopped": stopped,
        "scope_expansion_request": scope_expansion_request,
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
