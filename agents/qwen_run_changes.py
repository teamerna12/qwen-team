"""Local, read-only Git change previews and state-bound human review records."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

import qwen_agent
import qwen_team

_DIFF_LIMIT = 240_000
_TERMINAL = {"completed", "paused", "stopped", "held", "unverified", "failed"}
_REVISION = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_FINGERPRINT = re.compile(r"[0-9a-f]{64}\Z")


def _read(path: Path, limit: int) -> Any:
    if path.resolve() != path:
        return None
    try:
        with path.open("rb") as reader:
            payload = reader.read(limit + 1)
        return json.loads(payload) if len(payload) <= limit else None
    except (OSError, ValueError):
        return None


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _git(repo: Path, args: list[str], limit: int = _DIFF_LIMIT) -> tuple[bytes, bool]:
    git = shutil.which("git")
    if not git:
        raise ValueError("Git is unavailable.")
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="")
    with subprocess.Popen(
        [git, "--no-pager", "-c", "core.fsmonitor=false", "-c", "protocol.allow=never", *args],
        cwd=repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as proc:
        timed_out = threading.Event()

        def interrupt() -> None:
            timed_out.set()
            try:
                proc.kill()
            except OSError:
                pass

        timer = threading.Timer(5, interrupt)
        timer.daemon = True
        timer.start()
        try:
            output = proc.stdout.read(limit + 1)
            if len(output) > limit:
                proc.kill()
                proc.wait()
                return output[:limit], True
            if proc.wait() != 0 or timed_out.is_set():
                raise ValueError("Git could not read the stored revision or worktree.")
            return output, False
        finally:
            timer.cancel()


def _repository_path(value: Any) -> Path:
    if not isinstance(value, str) or qwen_agent.is_unc_path(value) or not Path(value).is_absolute():
        raise ValueError("No local repository was recorded for this run.")
    path = Path(value).resolve()
    if qwen_agent.is_unc_path(str(path)):
        raise ValueError("Network repositories are not available in Changes.")
    return path


def _find_run(recent_path: Path, run_id: str) -> tuple[dict, Path, Path, dict]:
    run_id = qwen_team.validate_run_id(run_id)
    runs = _read(recent_path.resolve(), 512_000)
    if not isinstance(runs, list):
        raise LookupError("No saved run found.")
    entry = next((r for r in runs[:20] if isinstance(r, dict) and r.get("run_id") == run_id), {})
    if not entry:
        raise LookupError("No saved run found.")
    repo = _repository_path(entry.get("repo_dir"))
    run_dir = repo / ".qwen-team" / "runs" / run_id
    if run_dir.resolve() != run_dir:
        raise ValueError("Linked run directories are not supported.")
    state = _dict(_read(run_dir / "state.json", 2_000_000))
    if state.get("run_id") != run_id or _repository_path(state.get("repo_dir")) != repo:
        raise LookupError("The run has no recorded Git state yet.")
    return entry, repo, run_dir, state


def _worktree(repo: Path, run_id: str, state: dict) -> Path:
    repo_common, clipped = _git(repo, ["rev-parse", "--path-format=absolute", "--git-common-dir"], 4_096)
    if clipped:
        raise ValueError("Could not identify the original Git repository.")
    git_common = _repository_path(repo_common.decode("utf-8").strip())
    expected = _repository_path(state.get("workspace_dir"))
    if state.get("use_worktree") is False:
        permitted = (repo,)
    else:
        name = f"qwen-{run_id}"
        permitted = (qwen_team.worktree_root(repo) / name, git_common / "qwen-worktrees" / name)
    if expected not in permitted or not expected.is_dir() or Path(state["workspace_dir"]) != expected:
        raise ValueError("The original local run worktree is no longer available.")
    # Use a registered checkout of this repository, not a different repo in the expected folder.
    raw, clipped = _git(expected, ["rev-parse", "--path-format=absolute", "--git-common-dir"], 4_096)
    if clipped or _repository_path(raw.decode("utf-8").strip()) != git_common:
        raise ValueError("The run worktree no longer belongs to the recorded repository.")
    branch, clipped = _git(expected, ["symbolic-ref", "--quiet", "--short", "HEAD"], 1_024)
    if clipped or branch.decode("utf-8").strip() != f"qwen/{run_id}":
        raise ValueError("The worktree is no longer on the run branch.")
    return expected


def _diff_args(base: str) -> list[str]:
    return ["diff", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames",
            "--no-relative", "--ignore-submodules=none", "--submodule=short", base]


def _identity(base: str, commit: str | None, raw: bytes) -> str:
    return hashlib.sha256(base.encode("ascii") + b"\0" + (commit or "worktree").encode("ascii") + b"\0" + raw).hexdigest()


def _text_diff(raw: bytes) -> tuple[str, bool, bool]:
    try:
        diff = raw.decode("utf-8")
        non_utf8 = False
    except UnicodeDecodeError:
        diff = raw.decode("utf-8", errors="replace")
        non_utf8 = True
    binary = bool(re.search(r"^Binary files .* differ$", diff, re.MULTILINE))
    return diff, binary, non_utf8


def has_matching_approval(repo: Path, run_dir: Path, base_sha: str, committed_sha: str) -> bool:
    """Revalidate a recorded local approval against the exact committed Git diff."""
    try:
        repo = _repository_path(str(repo))
        run_dir = Path(run_dir)
        if run_dir.resolve() != run_dir or run_dir.parent != repo / ".qwen-team" / "runs":
            return False
        if not _REVISION.fullmatch(base_sha) or not _REVISION.fullmatch(committed_sha):
            return False
        review = _dict(_read(run_dir / "human_review.json", 8_192))
        if not (review.get("decision") == "approved" and review.get("base") == base_sha
                and review.get("commit") == committed_sha and review.get("run_id") == run_dir.name):
            return False
        if not (repo / ".git").is_dir() or (repo / ".git").resolve() != repo / ".git":
            return False
        raw, clipped = _git(repo, [*_diff_args(base_sha), committed_sha, "--"])
        _, binary, non_utf8 = _text_diff(raw)
        return bool(raw and not (clipped or binary or non_utf8)
                    and review.get("fingerprint") == _identity(base_sha, committed_sha, raw))
    except (OSError, RuntimeError, TypeError, ValueError):
        return False


def preview(recent_path: Path, run_id: str) -> tuple[dict[str, Any], Path]:
    entry, repo, run_dir, state = _find_run(recent_path, run_id)
    base = state.get("base_sha")
    if not isinstance(base, str) or not _REVISION.fullmatch(base):
        raise ValueError("The run has no recorded base revision.")
    commit = _dict(state.get("publish_state")).get("committed_sha")
    if commit is not None and (not isinstance(commit, str) or not _REVISION.fullmatch(commit)):
        raise ValueError("The run has no valid recorded commit.")
    if not (repo / ".git").is_dir() or (repo / ".git").resolve() != repo / ".git":
        raise ValueError("The recorded Git directory is not local to the repository.")

    args = _diff_args(base)
    if commit:
        raw, clipped = _git(repo, [*args, commit, "--"])
        source = "Recorded local commit"
    else:
        ws = _worktree(repo, run_id, state)
        # Index only: Git can invoke configured clean filters when reading a working tree.
        raw, clipped = _git(ws, [*args, "--cached", "--"])
        source = "Staged changes only"
    index_only = commit is None

    diff, binary, non_utf8 = _text_diff(raw)
    complete = not (clipped or index_only or binary or non_utf8)
    digest = _identity(base, commit, raw)
    review = _dict(_read(run_dir / "human_review.json", 8_192))
    decision_allowed = bool(raw and complete and entry.get("status") in _TERMINAL and state.get("status") in _TERMINAL)
    return {
        "source": source, "base": base, "commit": commit, "diff": diff, "fingerprint": digest,
        "truncated": clipped, "index_only": index_only, "binary_omitted": binary,
        "non_utf8_omitted": non_utf8, "decision_allowed": decision_allowed,
        "publish_waiting": bool(state.get("status") in {"paused", "stopped"} and state.get("stage") == "publish"
                                and _dict(state.get("publish_state")).get("review_required")
                                and _dict(state.get("publish_state")).get("review_target")),
        "publish_target": _dict(state.get("publish_state")).get("review_target"),
        "review": review if review.get("fingerprint") == digest and complete else None,
        "review_stale": bool(review and (review.get("fingerprint") != digest or not complete)),
    }, run_dir


def save_decision(recent_path: Path, run_id: str, data: dict[str, Any]) -> dict[str, Any]:
    decision = data.get("decision")
    note = data.get("note", "")
    fingerprint = data.get("fingerprint")
    if decision not in ("approved", "changes_requested"):
        raise ValueError("Unknown review decision.")
    if not isinstance(note, str) or len(note) > 2_000:
        raise ValueError("Review note is too long.")
    if decision == "changes_requested" and not note.strip():
        raise ValueError("Describe what you want changed.")
    if not isinstance(fingerprint, str) or not _FINGERPRINT.fullmatch(fingerprint):
        raise ValueError("Open the Changes preview before saving a decision.")
    snapshot, run_dir = preview(recent_path, run_id)
    if snapshot["fingerprint"] != fingerprint or not snapshot["decision_allowed"]:
        raise RuntimeError("The changes are different or incomplete. Refresh and review again.")
    path = run_dir / "human_review.json"
    if path.resolve() != path:
        raise ValueError("Linked review files are not supported.")
    result = {
        "run_id": run_id, "decision": decision, "note": note.strip(), "fingerprint": fingerprint,
        "base": snapshot["base"], "commit": snapshot["commit"], "reviewed_at": qwen_team._utc_now(),
    }
    qwen_team.atomic_write_json(path, result)
    return result

