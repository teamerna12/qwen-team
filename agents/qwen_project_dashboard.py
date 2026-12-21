"""Small local presentation layer for trusted milestone manifests."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path, PureWindowsPath
import re

import qwen_agent
import qwen_milestones
import qwen_team


def _bounded(path: Path, limit: int = 1_000_000) -> tuple[dict, bytes]:
    if path.resolve() != path or not path.is_file():
        raise FileNotFoundError(path.name)
    with path.open("rb") as file:
        payload = file.read(limit + 1)
    if len(payload) > limit:
        raise ValueError("Project data file is too large.")
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise ValueError("Expected an object in project data.")
    return data, payload


def _optional(path: Path) -> dict:
    try:
        return _bounded(path)[0]
    except FileNotFoundError:
        if path.exists() or path.is_symlink():
            raise ValueError("Linked project state is not supported.")
        return {}


def _source_path(path: object) -> bool:
    return (isinstance(path, str) and 0 < len(path) <= 240
            and not re.search(r'[\\<>:"|?*\[\]\x00-\x1f]', path)
            and all(part.casefold() not in {"", ".", "..", ".git", ".qwen-team"}
                    and not part.endswith((" ", ".")) and not PureWindowsPath(part).is_reserved()
                    for part in path.split("/")))


def read_project(cwd: str) -> tuple[dict, Path]:
    if not isinstance(cwd, str) or not cwd.strip() or qwen_agent.is_unc_path(cwd):
        raise ValueError("Enter a local repository path.")
    root = Path(cwd).expanduser()
    if not root.is_absolute() or root.resolve() != root or not root.is_dir():
        raise ValueError("Use an absolute local path to a real repository, not a redirected folder.")
    repo_marker = root / ".git"
    if not repo_marker.exists() or repo_marker.resolve() != repo_marker:
        raise ValueError("Project folder must be a local Git repository.")
    manifest = root / "milestones.json"
    spec, data = _bounded(manifest, limit=96_000)
    fingerprint = hashlib.sha256(data).hexdigest()
    name, base, steps = spec.get("project"), spec.get("base"), spec.get("steps")
    if (not isinstance(name, str) or not qwen_milestones.NAME.fullmatch(name)
            or not isinstance(base, str) or not qwen_milestones.OID.fullmatch(base)
            or not isinstance(steps, list) or not 1 <= len(steps) <= 16):
        raise ValueError("Invalid project name, baseline, or milestone list.")
    model = spec.get("model", "qwen3.8-27b")
    qwen_team.validate_qwen_routing({"coder": model}, None)
    current = _optional(root / ".qwen-team" / "projects" / name / "project.json")
    if current and current.get("manifest_sha256") != fingerprint:
        raise ValueError("Manifest changed after this project was started. Use a new project ID.")
    seen = set()
    cards = []
    for step in steps:
        if not isinstance(step, dict):
            raise ValueError("Invalid milestone.")
        key, task, count, command = (step.get(k) for k in ("id", "task", "minimum_tests", "validation_command"))
        write, refs = step.get("allowed_files"), step.get("read_only_context_files", [])
        if (not isinstance(key, str) or not qwen_milestones.NAME.fullmatch(key) or key in seen
                or not isinstance(task, str) or not 1 <= len(task.strip()) <= 5000
                or type(count) is not int or count < 1 or not isinstance(command, str) or len(command)>512
                or not qwen_agent.is_real_test_command(command)
                or not isinstance(write, list) or not 1 <= len(write) <= 16
                or not isinstance(refs, list) or len(refs) > 32
                or not all(_source_path(path) for path in write + refs)):
            raise ValueError("Each milestone needs an ID, task, exact paths, accepted test command, and minimum test count.")
        seen.add(key)
        rid = f"{name}-{key}"
        child = _optional(root / ".qwen-team" / "runs" / rid / "state.json")
        record = (current.get("verified") or {}).get(key) or {}
        status = ("verified" if record else ("awaiting checkpoint" if child.get("status") == "completed"
                  else child.get("status") or "pending"))
        cards.append({"id": key, "task": task, "allowed_files": write, "command": command,
                      "minimum_tests": count, "status": status, "stage": child.get("stage", ""),
                      "tests": record.get("tests", child.get("verified_test_count")),
                      "commit": record.get("commit", ""), "run_id": rid if child else "",
                      "reason": str(child.get("hold_reason") or child.get("pause_reason")
                                    or child.get("stop_reason") or child.get("error") or "")[:360]})
    return {"project": name, "cwd": str(root), "base": base, "model": model, "manifest_sha256": fingerprint,
            "status": current.get("status") or "ready", "current": current.get("current"),
            "reason": str(current.get("reason") or "")[:360], "steps": cards}, manifest


def recent_project_roots(path: Path) -> list[str]:
    """Find known project repos without scanning the user's filesystem."""
    try:
        with path.open("rb") as file:
            rows = json.loads(file.read(512_000))
    except (OSError, ValueError):
        return []
    roots = []
    for row in rows[:20] if isinstance(rows, list) else []:
        value = row.get("repo_dir") if isinstance(row, dict) else ""
        if (isinstance(value, str) and value and not qwen_agent.is_unc_path(value)
                and len(roots) < 12 and value not in roots
                and Path(value).is_absolute() and (Path(value) / "milestones.json").is_file()):
            roots.append(value)
    return roots

def project_worker_idle(repo: Path, name: str) -> bool:
    path = repo / ".qwen-team" / "projects" / name / "worker.lock"
    if path.resolve() != path:
        return False
    if not path.exists():
        return True
    try:
        with qwen_milestones.project_lock(path):
            return True
    except OSError:
        return False
