"""Synthetic orchestration fixtures: no model, credentials or network used."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import qwen_team as team
from test_qwen_team import _init_temp_git_repo


class RunnerEvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo, _ = _init_temp_git_repo(self.root, with_origin=False)
        info = team.prepare_worktree(self.repo, "evidence-demo")
        self.ws = Path(info["workspace_dir"])
        policy = {**team.DEFAULT_POLICY, "escalation_policy": {"max_code_attempts_per_plan": 2}}
        self.ctx = team.RunContext(
            run_id="evidence-demo", task="Synthetic test task", repo_dir=self.repo,
            workspace_dir=self.ws, run_dir=self.repo / ".qwen-team" / "runs" / "evidence-demo",
            branch=info["branch"], base_ref=info["base_ref"], base_sha=info["base_sha"],
            use_worktree=True, worktree_gitdir=info["worktree_gitdir"], extra_env={}, policy=policy,
            stop_latch_path=self.root / "unused-stop",
            state={"attempt_evidence_required": True, "status": "running",
                   "plan": {"allowed_files": ["src/app.py"], "validation_command": "python -m unittest -v"},
                   "run_id": "evidence-demo", "task": "Synthetic test task", **info})
        recent = patch.object(team, "RECENT_RUNS_PATH", self.root / "recent-test.json")
        recent.start()
        self.addCleanup(recent.stop)

    def test_qa_uses_runner_not_model_numbers_and_binds_new_files(self):
        (self.ws / "new.py").write_text("value = 42\n", encoding="utf-8")
        with patch.object(team, "_prewarm_profile", return_value="synthetic"), patch.object(
            team.qwen_agent, "run_coding_task",
            return_value={"summary": "claimed ninety-nine tests", "validation": {"tests_executed": 99}},
        ) as model, patch.object(team, "_deterministic_validation",
            return_value={"verified": True, "tests_executed": 1, "exit_code": 0, "passed": True,
                          "output": "test line\n" * 1000, "runner_detected": "unittest"}):
            result = team.stage_test(self.ctx, 1)
        model.assert_not_called()
        self.assertEqual(result["tests_executed"], 1)
        self.assertLessEqual(len(result["validation"]["output"]), 4096)
        self.assertIn("new.py", result["changed_paths"])
        self.assertEqual(result["diff_hash"], self.ctx.state["verified_diff_hash"])
        self.assertEqual(result["checkpoint"], self.ctx.state["best_attempt"]["checkpoint"])
        self.assertEqual(result["run_id"], "evidence-demo")
        folder = self.ctx.run_dir / "attempt_01"
        self.assertIn("new.py", (folder / "tested.diff").read_text(encoding="utf-8"))
        self.assertGreater((folder / "validation.log").stat().st_size, 4096)

    def test_runtime_review_uses_exact_new_file_and_qa_not_coder_prose(self):
        (self.ws / "new.py").write_text("value = 42\n", encoding="utf-8")
        self.ctx.state["last_coder_note"] = "NOT_FOR_REVIEW"
        with patch.object(team, "_prewarm_role", return_value=("profile", "fixture")), patch.object(
            team, "_deterministic_validation",
            return_value={"verified": True, "tests_executed": 1, "exit_code": 0, "passed": True,
                          "output": "passed", "runner_detected": "unittest"},
        ), patch.object(team, "_call_structured_json", return_value={"decision": "APPROVE"}) as reviewer:
            team.stage_test(self.ctx, 1)
            self.assertEqual(team.stage_review(self.ctx)["decision"], "APPROVE")
            prompt = reviewer.call_args.args[2]
            self.assertIn("new.py", prompt)
            self.assertIn("+value = 42", prompt)
            self.assertIn('"tests_executed": 1', prompt)
            self.assertNotIn("NOT_FOR_REVIEW", prompt)
            self.assertEqual(self.ctx.state["reviewed_diff_hash"], self.ctx.state["verified_diff_hash"])

    def test_plan_read_only_references_do_not_grant_writes(self):
        path = self.ws / "interface.py"
        path.write_text("def dependency(): pass\n", encoding="utf-8")
        plan = {"allowed_files": ["src/app.py"], "read_only_context_files":
                ["interface.py", "src/app.py", ".git", "../outside", "*", "missing.py", None]}
        team._sanitize_planner_scope(self.ctx, plan)
        self.assertEqual(plan["editable_files"], ["src/app.py"])
        self.assertEqual(plan["read_only_context_files"], ["interface.py"])
        self.assertIn("def dependency()", team._packet_sources(self.ctx, plan["read_only_context_files"]))

    def test_context_is_persisted_per_timeline_attempt(self):
        self.ctx.state["stage"] = "code_attempt_1"
        self.ctx.save_state()
        stamp = self.ctx.state["updated_at"]
        metrics = {"stage": "code_1", "action": "context_budget", "input_count": 2000,
                   "slot_context": 65536, "input_budget": 32768, "fits": True,
                   "count_source": "runtime_template_tokenizer"}
        self.ctx.audit(metrics)
        self.ctx.audit({"stage": "code_1", "action": "context_runtime_usage",
                        "prompt_tokens": 2016, "completion_tokens": 99})
        state = json.loads((self.ctx.run_dir / "state.json").read_text(encoding="utf8"))
        self.assertEqual(state["updated_at"], stamp)
        self.assertEqual(state["timeline"][0]["context"]["prompt_tokens"], 2016)
        self.assertEqual(state["timeline"][0]["context"]["source"], "runtime")
        self.ctx.state["stage"] = "code_attempt_2"
        self.ctx.save_state()
        self.ctx.audit(metrics)  # A stale attempt can't contaminate the current row.
        self.assertNotIn("context", self.ctx.state["timeline"][-1])
        self.ctx.audit({**metrics, "stage": "code_2", "input_count": 9000,
                        "slot_context": None, "count_source": "utf8_bytes_estimate"})
        self.assertEqual(self.ctx.state["timeline"][0]["context"]["prompt_tokens"], 2016)
        self.assertEqual(self.ctx.state["timeline"][1]["context"]["source"], "estimate")
        self.assertEqual(self.ctx.state["timeline"][1]["context"]["prompt_tokens"], 9000)

    def test_timeout_resumes_at_qa_only_for_approved_candidate(self):
        self.ctx.state.update(stage="code_attempt_1", stop_reason="Time budget exceeded")
        (self.ws / "src" / "app.py").write_text("value = 2\n", encoding="utf-8")
        outside = self.ws / "unapproved.py"
        outside.write_text("no = True\n", encoding="utf-8")
        team._prepare_timeout_qa_resume(self.ctx)
        self.assertEqual(self.ctx.state["stage"], "code_attempt_1")
        outside.unlink()
        team._prepare_timeout_qa_resume(self.ctx)
        self.assertEqual(self.ctx.state["stage"], "test_attempt_1")
        self.assertEqual(self.ctx.state["total_code_attempts"], 1)
        self.assertEqual(self.ctx.state["cycle_attempt"], 1)
        (self.ws / "src" / "app.py").write_text("value = 3\n", encoding="utf-8")
        with patch.object(team, "_deterministic_validation") as validation:
            with self.assertRaisesRegex(team.StagePauseError, "changed before QA"):
                team.stage_test(self.ctx, 1)
        validation.assert_not_called()

    def test_mutation_during_validation_invalidates_qa(self):
        def mutates(*args):
            (self.ws / "leaked.py").write_text("unreviewed = 1\n", encoding="utf-8")
            return {"verified": True, "tests_executed": 1, "exit_code": 0, "passed": True, "output": "ok"}
        with patch.object(team, "_prewarm_profile", return_value="synthetic"), patch.object(
            team.qwen_agent, "run_coding_task", return_value={}
        ), patch.object(team, "_deterministic_validation", side_effect=mutates):
            result = team.stage_test(self.ctx, 1)
        self.assertEqual(result["verification_status"], "unverified")
        self.assertEqual(result["tests_executed"], 0)
        self.assertEqual(self.ctx.state["verified_diff_hash"], "")

    def test_no_validation_does_not_invoke_model_or_claim_test(self):
        self.ctx.state["plan"]["validation_command"] = ""
        with patch.object(team.qwen_agent, "run_coding_task") as model:
            r = team.stage_test(self.ctx, 1)
        model.assert_not_called()
        self.assertEqual(r["verification_status"], "unverified")
        self.assertEqual(r["failure_kind"], "environment_or_no_execution")

    def test_scope_pause_requires_exact_paths_and_unchanged_candidate(self):
        result = team._pause_scope(self.ctx, 1, {"paths": ["new.py"], "reason": "needs adapter"})
        self.assertEqual(result["status"], "paused")
        lock = self.root / "test-gpu.lock"
        options = {"workspace_dir": self.repo, "run_id": "evidence-demo", "lock_path": lock,
                   "stop_latch_path": self.root / "unused-stop"}
        self.assertEqual(team.resume_pipeline(**options)["status"], "paused")
        with patch.object(team, "_run_with_terminal_state", return_value={"status": "resumed"}) as execute:
            with self.assertRaises(ValueError):
                team.resume_pipeline(**options, approve_scope=["other.py"])
            execute.assert_not_called()
            self.assertEqual(team.resume_pipeline(**options, approve_scope=["new.py"])["status"], "resumed")
            approved = execute.call_args.args[0].state
        self.assertEqual(approved["approved_scope_files"], ["new.py"])
        with self.assertRaises(ValueError):
            team._safe_scope_paths(self.ctx, ["tests/test_pilot.py"])
        with self.assertRaises(ValueError):
            team._safe_scope_paths(self.ctx, ["../outside.py"])

    def test_stale_candidate_cannot_pass_publish_gate(self):
        snap, _ = team._attempt_snapshot(self.ctx, 1, "qa")
        self.ctx.state.update(validation_policy_version=team.VALIDATION_POLICY_VERSION,
                              verification_status="verified", verified_test_count=1, verified_tree=snap.tree,
                              verified_diff_hash=snap.diff_sha256, reviewed_diff_hash=snap.diff_sha256)
        (self.ws / "changed_after_review.py").write_text("value = False\n", encoding="utf-8")
        result = team.stage_publish_pr(self.ctx)
        self.assertEqual(result["status"], "unverified")
        self.assertIn("Workspace differs", result["reason"])

    def test_verified_checkpoint_matches_normal_git_staging_on_crlf_checkout(self):
        team._git(self.ws, ["config", "core.autocrlf", "true"])
        (self.ws / "src" / "app.py").write_bytes(b"value = 2\r\n")
        (self.ws / "demo.py").write_bytes(b"value = 3\r\n")
        snap, _ = team._attempt_snapshot(self.ctx, 1, "qa")
        stage = team._git(self.ws, ["add", "--", "src/app.py", "demo.py"])
        self.assertEqual(stage["exit_code"], 0)
        self.assertEqual(team._git(self.ws, ["write-tree"])["stdout"].strip(), snap.tree)

    def test_same_candidate_routes_to_existing_cloud_gate_without_triage(self):
        self.ctx.local_only = False
        self.ctx.state["plan"]["context_metrics"] = {"effective_tokens": 100}
        fail = {"passed": False, "error_fingerprint": "", "diff_hash": "same",
                "verification_status": "failed", "error_output": "test failed"}
        with patch.object(team, "stage_code", return_value={}), patch.object(team, "stage_test", return_value=fail), patch.object(
            team, "stage_triage"
        ) as triage, patch.object(team, "stage_codex_escalate", return_value={"validation_passed": True}) as codex, patch.object(
            team, "_post_codex_finish", return_value={"status": "qa_review"}
        ) as gate:
            result = team._execute_state_machine(self.ctx)
        self.assertEqual(result["status"], "qa_review")
        triage.assert_not_called()
        codex.assert_called_once()
        gate.assert_called_once_with(self.ctx, True)
