"""Local-only prototype for resumable, test-gated project milestones."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import qwen_agent
import qwen_team as team

INTERRUPTED = 75
IMAGE = "mcr.microsoft.com/devcontainers/python:3.12"
TERMINAL = {"completed", "held", "failed", "unverified", "stopped"}
OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,22}\Z")


def _read(path: Path) -> dict:
    obj = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(obj, dict):
        raise ValueError(f"Expected JSON object in {path.name}")
    return obj


def _git(repo: Path, *args: str) -> str:
    result = team._git(repo, list(args))
    if result["exit_code"] != 0:
        raise ValueError(f"Could not verify Git {args[0]} for the milestone.")
    return result["stdout"].strip()


@contextmanager
def project_lock(path: Path):
    with path.open("a+b") as f:
        if path.stat().st_size == 0:
            f.write(bytes(1))
            f.flush()
        f.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            f.seek(0)
            if os.name == "nt":
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(f, fcntl.LOCK_UN)


def _verified(repo: Path, run: dict, rid: str, base: str, step: dict) -> dict:
    sha = (run.get("publish_state") or {}).get("committed_sha") or ""
    count = run.get("verified_test_count")
    passed = type(count) is int and count >= step["minimum_tests"]
    digest = run.get("verified_diff_hash")
    if (run.get("status") != "completed" or run.get("run_id") != rid
            or run.get("base_sha") != base or not passed or not OID.fullmatch(sha)
            or run.get("local_only") is not True or run.get("no_pr") is not True
            or run.get("codex_calls") != 0 or not digest or digest != run.get("reviewed_diff_hash")):
        raise ValueError("Completed milestone is missing matching local QA, review, or commit evidence.")
    if _git(repo, "rev-parse", f"refs/heads/qwen/{rid}") != sha:
        raise ValueError("Milestone branch moved after verification.")
    if _git(repo, "rev-list", "--parents", "-1", sha).split() != [sha, base]:
        raise ValueError("Milestone commit must build directly on the last verified commit.")
    paths = {path for path in _git(repo, "diff", "--name-only", "-z", base, sha).split("\0") if path}
    if not paths or not paths <= set(step["allowed_files"]):
        raise ValueError("Milestone changed files outside its explicit contract.")
    return {"run_id": rid, "commit": sha, "base": base, "tests": count, "diff_hash": digest}


def _contract(step: dict) -> dict:
    return {"summary": step["task"], "allowed_files": step["allowed_files"],
            "read_only_context_files": step.get("read_only_context_files", []),
            "validation_command": step["validation_command"], "subtasks": [], "test_edit_files": []}


def run_project(manifest_path: Path, interrupt_before_record: str = "", expected_sha: str = "") -> int:
    manifest_path = manifest_path.resolve()
    raw = manifest_path.read_bytes()
    fingerprint = hashlib.sha256(raw).hexdigest()
    if expected_sha and fingerprint != expected_sha:
        raise ValueError("Project manifest changed after it was reviewed.")
    spec = json.loads(raw)
    if not isinstance(spec, dict):
        raise ValueError("Expected a project manifest object.")
    repo = manifest_path.parent
    name, base, steps = spec["project"], spec["base"], spec["steps"]
    if not NAME.fullmatch(name) or not OID.fullmatch(base) or not 1 <= len(steps) <= 16:
        raise ValueError("Invalid project, pinned baseline, or milestone list.")
    seen = set()
    for step in steps:
        key = step["id"]
        if (not NAME.fullmatch(key) or key in seen or type(step.get("minimum_tests")) is not int
                or step["minimum_tests"] < 1 or not isinstance(step.get("task"), str)):
            raise ValueError("Invalid milestone ID, task or minimum test count.")
        seen.add(key)
    if _git(repo, "rev-parse", "--verify", base + "^{commit}") != base:
        raise ValueError("Invalid local baseline commit.")
    if (repo / ".qwen-team.json").exists() or (repo / ".qwen-team" / "config.json").exists():
        raise ValueError("Pilot needs milestone-specific QA commands, not a competing repo-wide pinned command.")
    own = repo / ".qwen-team" / "projects" / name
    own.mkdir(parents=True, exist_ok=True)
    journal = own / "project.json"
    with project_lock(own / "worker.lock"):
        state = _read(journal) if journal.exists() else {"manifest_sha256": fingerprint, "verified": {}, "resumes": {}}
        if state.get("manifest_sha256") != fingerprint:
            raise ValueError("Manifest changed. Use a new project ID rather than replacing completed work.")
        policy = team.load_policy()
        policy["sandbox"] = {"runner": "docker", "docker_image": IMAGE}
        model = spec.get("model", "qwen3.8-27b")
        models = dict.fromkeys(("planner", "coder", "tester", "reviewer"), model)
        for step in steps:
            key = step["id"]
            rid = f"{name}-{key}"
            run_path = repo / ".qwen-team" / "runs" / rid / "state.json"
            if run_path.resolve() != run_path:
                raise ValueError("Linked project run state is not supported.")
            child = _read(run_path) if run_path.exists() else None
            if key in state["verified"]:
                if child is None or _verified(repo, child, rid, base, step) != state["verified"][key]:
                    raise ValueError("A recorded milestone no longer matches its evidence.")
                base = state["verified"][key]["commit"]
                print(f"SKIP {key}: already verified {base[:7]}", flush=True)
                continue
            state.update(status="running", current=key)
            team.atomic_write_json(journal, state)
            if child and child.get("status") == "completed":
                print(f"RECOVER {key}: reuse completed run {rid}, no model call", flush=True)
            else:
                if child and (child.get("base_sha") != base or child.get("initial_plan") != _contract(step)
                              or child.get("run_id") != rid or child.get("repo_dir") != str(repo)
                              or child.get("local_only") is not True or child.get("no_pr") is not True
                              or child.get("start_codex") is not False or child.get("codex_calls") != 0
                              or child.get("use_worktree") is not True or child.get("qwen_models") != models
                              or child.get("attempt_evidence_required") is not True
                              or child.get("branch") != f"qwen/{rid}"
                              or child.get("workspace_dir") != str(team.worktree_root(repo) / f"qwen-{rid}")
                              or child.get("approved_scope_files")):
                    state.update(status="blocked", reason="Interrupted child does not match the same local work contract.")
                    team.atomic_write_json(journal, state)
                    return 2
                if team.STOP_LATCH_PATH.exists() or qwen_agent.inspect_gpu_lock().get("locked"):
                    state.update(status="waiting", reason="GPU busy or Emergency STOP is set.")
                    team.atomic_write_json(journal, state)
                    return 2
                if child and (child.get("status") in TERMINAL or state["resumes"].get(key, 0) >= 1
                              or (child.get("status") == "paused" and not
                                  str(child.get("stop_reason") or "").startswith("Time budget exceeded"))):
                    state.update(status="blocked", reason=child.get("pause_reason") or child.get("hold_reason")
                                 or child.get("error") or child.get("stop_reason") or child.get("status"))
                    team.atomic_write_json(journal, state)
                    return 2
                with _policy_override(policy):
                    if child:
                        state["resumes"][key] = state["resumes"].get(key, 0) + 1
                        team.atomic_write_json(journal, state)
                        team.resume_pipeline(repo, rid)
                    else:
                        team.run_pipeline(step["task"], repo, local_only=True, no_pr=True, base_ref=base,
                                          initial_plan=_contract(step), qwen_models=models,
                                          max_minutes=12, run_id=rid, skip_doctor=True)
                child = _read(run_path)
                if child.get("status") != "completed":
                    state.update(status="waiting" if child.get("status") == "paused" else "blocked",
                                 reason=child.get("pause_reason") or child.get("hold_reason")
                                 or child.get("error") or child.get("stop_reason") or child.get("status"))
                    team.atomic_write_json(journal, state)
                    return 2
            record = _verified(repo, child, rid, base, step)
            if key == interrupt_before_record:
                print(f"INJECTED EXIT after {key} QA/commit, before project checkpoint", flush=True)
                return INTERRUPTED
            state["verified"][key] = record
            base = record["commit"]
            state.pop("reason", None)
            team.atomic_write_json(journal, state)
            print(f"VERIFIED {key}: {record['tests']} tests, {base[:7]}", flush=True)
        state.update(status="completed", current=None, head=base)
        team.atomic_write_json(journal, state)
        return 0


@contextmanager
def _policy_override(policy: dict):
    # Only the standalone worker uses this override; the dashboard's settings are not changed.
    original = team.load_policy
    team.load_policy = lambda: policy
    try:
        yield
    finally:
        team.load_policy = original


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--expect-sha", default="")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--interrupt-before-record", default="")
    mode.add_argument("--prove-restart", default="")
    args = parser.parse_args()
    if not args.prove_restart:
        return run_project(args.manifest, args.interrupt_before_record, args.expect_sha)
    command = [sys.executable, "-B", str(Path(__file__).resolve()), str(args.manifest.resolve())]
    first = subprocess.run(command + ["--interrupt-before-record", args.prove_restart], check=False)
    if first.returncode != INTERRUPTED:
        return first.returncode or 3
    print("WATCHDOG: worker exited; starting a new process without asking for Resume", flush=True)
    return subprocess.run(command, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
