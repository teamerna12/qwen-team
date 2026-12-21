"""Regression coverage for worktree paths and the Windows Python launcher."""
import json
import os
import urllib.error
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import qwen_agent
import qwen_run_changes
import qwen_team
from test_qwen_team import _init_temp_git_repo


class PipelineWorkspaceTests(unittest.TestCase):
    def test_pipeline_http_failure_is_terminal_and_visible_without_leaking_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            recent = repo / "recent.json"
            ctx = qwen_team.RunContext(
                run_id="failure-regression", task="synthetic task", repo_dir=repo,
                workspace_dir=repo, run_dir=repo / "run", branch="qwen/failure",
                base_ref="HEAD", base_sha="", use_worktree=False, worktree_gitdir=None,
                extra_env={}, policy={}, state={"status": "running", "stage": "code_attempt_1"},
            )
            exc = urllib.error.HTTPError("http://localhost/?secret=hidden", 500, "test", {}, None)
            with patch.object(qwen_team, "RECENT_RUNS_PATH", recent), patch.dict(os.environ, {"QWEN_MODEL_TRACE": "off"}):
                ctx.save_state()
                with patch.object(qwen_team, "_execute_state_machine", side_effect=exc):
                    result = qwen_team._run_with_terminal_state(ctx)
            state = json.loads((ctx.run_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(result["status"], "failed")
            self.assertEqual(state["timeline"][-1]["outcome"], "Failed")
            self.assertIn("HTTP 500", state["error"])
            self.assertNotIn("secret", state["error"])
            self.assertEqual(json.loads(recent.read_text(encoding="utf-8"))[0]["error"], state["error"])
            self.assertIn("pipeline_failed", (ctx.run_dir / "audit.jsonl").read_text(encoding="utf-8"))

    def test_write_allowlist_can_resolve_worktree_files_but_not_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, _ = _init_temp_git_repo(Path(tmp).resolve(), with_origin=False)
            info = qwen_team.prepare_worktree(repo, "workspace-regression")
            workspace = Path(info["workspace_dir"])
            self.assertEqual(workspace.parent, repo / ".qwen-team" / "worktrees")
            self.assertTrue(qwen_agent._resolve_in_workspace("src/app.py", workspace).is_file())
            with self.assertRaisesRegex(ValueError, "protected path"):
                qwen_agent._resolve_in_workspace(".git", workspace)
            with self.assertRaisesRegex(ValueError, "outside workspace"):
                qwen_agent._resolve_in_workspace("../invoice.py", workspace)
            self.assertEqual(qwen_run_changes._worktree(repo, "workspace-regression", info), workspace)

    def test_changes_still_reads_registered_legacy_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, _ = _init_temp_git_repo(Path(tmp).resolve(), with_origin=False)
            legacy = repo / ".git" / "qwen-worktrees" / "qwen-legacy-review"
            legacy.parent.mkdir()
            subprocess.run(["git", "-C", str(repo), "worktree", "add", "-b", "qwen/legacy-review",
                            str(legacy)], check=True, capture_output=True)
            self.assertEqual(qwen_run_changes._worktree(repo, "legacy-review",
                                                        {"workspace_dir": str(legacy)}), legacy)

    @unittest.skipUnless(os.name == "nt", "Windows alias behavior")
    def test_store_python_alias_uses_pipeline_interpreter_not_store(self):
        with patch.object(qwen_agent.shutil, "which", return_value=r"C:\Users\test\WindowsApps\python.exe"):
            argv = qwen_agent._parse_direct_argv("python -m unittest -v")
        self.assertEqual(argv, [str(Path(sys.executable).resolve()), "-m", "unittest", "-v"])
        self.assertEqual(qwen_agent._parse_direct_argv("python -m unittest -v", resolve_host_exe=False),
                         ["python", "-m", "unittest", "-v"])

