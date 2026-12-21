import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import qwen_milestones as m
import qwen_team as team


class MilestoneTests(unittest.TestCase):
    def test_recovery_uses_committed_child_then_runs_next_once(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td).resolve()
            def git(*args):
                return m._git(repo, *args)
            git("init", "-b", "main")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            git("commit", "--allow-empty", "-m", "Baseline")
            base = git("rev-parse", "HEAD")
            manifest = repo / "milestones.json"
            spec = {"project": "fixture", "base": base, "steps": [
                {"id": s, "task": s, "allowed_files": [s + ".py"],
                 "validation_command": "python -m unittest -v", "minimum_tests": count}
                for s, count in (("one", 2), ("two", 3))]}
            manifest.write_text(json.dumps(spec), encoding="utf-8")
            started = []
            def fake_run(task, workspace_dir, base_ref, initial_plan, run_id, **kwargs):
                started.append((task, base_ref))
                branch = f"qwen/{run_id}"
                git("switch", "-c", branch, base_ref)
                f = initial_plan["allowed_files"][0]
                (repo / f).write_text("fixture=True\n", encoding="utf8")
                git("add", f)
                git("commit", "-m", task)
                sha = git("rev-parse", "HEAD")
                git("switch", "main")
                child = repo / ".qwen-team" / "runs" / run_id
                child.mkdir(parents=True)
                team.atomic_write_json(child / "state.json", {"run_id": run_id, "status": "completed",
                    "local_only": True, "no_pr": True, "codex_calls": 0, "verified_test_count": 3,
                    "base_sha": base_ref, "verified_diff_hash": "same", "reviewed_diff_hash": "same",
                    "publish_state": {"committed_sha": sha}})
            with patch.object(team, "STOP_LATCH_PATH", repo / "STOP"), patch.object(
                m.qwen_agent, "inspect_gpu_lock", return_value={"locked": False}
            ), patch.object(team, "run_pipeline", side_effect=fake_run):
                self.assertEqual(m.run_project(manifest, "one"), m.INTERRUPTED)
                self.assertEqual(m.run_project(manifest), 0)
                self.assertEqual(m.run_project(manifest), 0)
            first = git("rev-parse", "qwen/fixture-one")
            self.assertEqual(started, [("one", base), ("two", first)])
            spec["steps"][0]["task"] = "corrupt"
            manifest.write_text(json.dumps(spec), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "Manifest changed"):
                m.run_project(manifest)

    def test_minimum_evidence_cannot_be_replaced_by_a_success_label(self):
        with self.assertRaisesRegex(ValueError, "missing matching"):
            m._verified(Path("."), {"status": "completed", "run_id": "test", "base_sha": "base",
                "verified_test_count": 0}, "test", "base", {"minimum_tests": 1})
