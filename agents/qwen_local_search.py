"""Bounded, read-only search of tracked text files with the local Git CLI."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import threading
from typing import Any

import qwen_agent

OUTPUT_LIMIT = 160_000
RESULT_LIMIT = 50


def search_tracked_code(cwd: Any, query: Any) -> dict[str, Any]:
    if not isinstance(cwd, str) or not cwd.strip() or qwen_agent.is_unc_path(cwd):
        raise ValueError("Set a valid local repository path in Settings.")
    if not isinstance(query, str) or not 1 <= len(query := query.strip()) <= 160 or any(ord(c) < 32 for c in query):
        raise ValueError("Enter one line of searchable text (1–160 characters).")
    try:
        repo = Path(cwd).resolve(strict=True)
    except (OSError, ValueError) as exc:
        raise ValueError("The local repository directory does not exist.") from exc
    if not repo.is_dir() or qwen_agent.is_unc_path(str(repo)):
        raise ValueError("Set a valid local repository path in Settings.")
    git = shutil.which("git")
    if not git or not Path(git).is_absolute() or Path(git).resolve().is_relative_to(repo):
        raise ValueError("A Git installation outside the selected workspace is required.")
    argv = [git, "--no-pager", "-c", "core.fsmonitor=false", "grep",
            "-I", "-n", "-z", "-F", "-m", "2", "--no-textconv", "-e", query, "--"]
    env_keys = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME",
                "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "LANG", "LC_ALL"}
    env = {k: v for k, v in os.environ.items() if k.upper() in env_keys}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    try:
        p = subprocess.Popen(
            argv, cwd=repo, shell=False, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as exc:
        raise ValueError("Could not start local Git search.") from exc
    expired = threading.Event()
    def interrupt() -> None:
        if p.poll() is None:
            expired.set()
            p.kill()

    timer = threading.Timer(5, interrupt)
    timer.daemon = True
    timer.start()
    try:
        assert p.stdout is not None
        with p.stdout:
            raw = p.stdout.read(OUTPUT_LIMIT + 1)
        clipped = len(raw) > OUTPUT_LIMIT
        if clipped and p.poll() is None:
            p.kill()
        rc = p.wait()
    finally:
        timer.cancel()
    if expired.is_set() and not clipped:
        raise ValueError("Local search timed out. Try a more specific query.")
    if not clipped and rc not in (0, 1):
        raise ValueError("Local code search needs a readable Git checkout.")

    matches = []
    for line_bytes in raw[:OUTPUT_LIMIT].split(b"\n"):
        fields = line_bytes.split(b"\x00", 2)
        if len(fields) != 3 or not fields[1].isdigit():
            continue
        path = fields[0].decode("utf-8", errors="replace")
        try:
            resolved = qwen_agent._resolve_in_workspace(path, repo)
        except (ValueError, OSError):
            continue
        if any(part in qwen_agent.SKIP_DIRS for part in resolved.relative_to(repo).parts):
            continue
        if len(matches) == RESULT_LIMIT:
            clipped = True
            break
        matches.append({"path": path, "line": int(fields[1]), "text": fields[2].decode("utf-8", errors="replace").rstrip("\r")[:360]})
    return {"matches": matches, "truncated": clipped}
