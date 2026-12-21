"""Regression tests for read-only Changes and exact local review decisions."""
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest

import qwen_run_changes
import qwen_team
import qwen_team_ui
from test_qwen_team import _init_temp_git_repo, _no_proxy_request


class TestRunChanges(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.tmp = Path(self.temp.name).resolve()
        self.repo, _ = _init_temp_git_repo(self.tmp, with_origin=False)
        self.base = self.git("rev-parse", "HEAD")
        self.rid = "local-review"
        self.git("switch", "-c", f"qwen/{self.rid}")
        self.run_dir = self.repo / ".qwen-team" / "runs" / self.rid
        self.run_dir.mkdir(parents=True)
        self.history = self.tmp / "recent.json"
        qwen_team.atomic_write_json(self.history, [{"run_id": self.rid, "repo_dir": str(self.repo), "status": "paused"}])
        self.state = {
            "run_id": self.rid, "repo_dir": str(self.repo), "workspace_dir": str(self.repo),
            "base_sha": self.base, "use_worktree": False, "status": "paused", "stage": "publish",
            "publish_state": {"review_required": True, "review_target": "example/repo"},
        }
        self.srv = qwen_team_ui.create_server(
            host="127.0.0.1", port=0, token="test-local-preview", lock_path=self.tmp / "lock",
            stop_latch_path=self.tmp / "stop", recent_runs_path=self.history, policy_path=self.tmp / "policy.json",
        )
        self.host = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.path = f"/api/run-changes/{self.rid}"
        self.headers = {"X-Qwen-Token": "test-local-preview", "Origin": self.host, "Content-Type": "application/json"}
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)

    def close_server(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(timeout=4)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True, text=True).stdout.strip()

    def snapshot(self, filename: str, content: bytes):
        path = self.repo / filename
        path.write_bytes(content)
        self.git("add", filename)
        self.git("commit", "-m", "fixture changes")
        self.state["publish_state"]["committed_sha"] = self.git("rev-parse", "HEAD")
        qwen_team.atomic_write_json(self.run_dir / "state.json", self.state)

    def call(self, path=None, method="GET", data=None, auth=True):
        code, payload = _no_proxy_request(self.host + (path or self.path), method=method,
                                          headers=self.headers if auth else {}, body=data)
        return code, json.loads(payload)

    def test_committed_preview_and_review_keep_exact_snapshot_local(self):
        self.snapshot("src/app.py", b"def add(a, b):\n    return a+b\n")
        self.assertEqual(self.call(auth=False)[0], 403)
        self.assertEqual(self.call("/api/run-changes/unknown")[0], 404)
        (self.repo / "src/app.py").write_text("not part of this review\n", encoding="utf-8")
        code, preview = self.call()
        self.assertEqual(code, 200, preview)
        self.assertTrue(preview["publish_waiting"])
        self.assertTrue(preview["decision_allowed"])
        self.assertIn("+    return a+b", preview["diff"])
        self.assertNotIn("not part of this review", preview["diff"])
        self.assertFalse((self.run_dir / "human_review.json").exists())
        endpoint = self.path + "/review"
        approved = {"decision": "approved", "fingerprint": preview["fingerprint"], "note": "Reviewed exact commit"}
        self.assertEqual(self.call(endpoint, "POST", approved, auth=False)[0], 403)
        self.assertEqual(self.call(endpoint, "POST", {**approved, "fingerprint": "a"*64})[0], 409)
        code, response = self.call(endpoint, "POST", approved)
        self.assertEqual(code, 200, response)
        self.assertEqual(response["review"]["decision"], "approved")
        self.assertEqual(self.git("remote"), "")
        commit = preview["commit"]
        self.assertTrue(qwen_run_changes.has_matching_approval(self.repo, self.run_dir, self.base, commit))
        self.assertFalse(qwen_run_changes.has_matching_approval(self.repo, self.run_dir, self.base, self.base))
        changes = {**approved, "decision": "changes_requested"}
        self.assertEqual(self.call(endpoint, "POST", {**changes, "note": ""})[0], 400)
        self.assertEqual(self.call(endpoint, "POST", changes)[0], 200)
        self.assertFalse(qwen_run_changes.has_matching_approval(self.repo, self.run_dir, self.base, commit))

    def test_incomplete_preview_cannot_be_approved(self):
        self.snapshot("data.bin", b"\x00\x01\x02\x00")
        code, preview = self.call()
        self.assertEqual(code, 200, preview)
        self.assertTrue(preview["binary_omitted"])
        self.assertFalse(preview["decision_allowed"])
        self.assertEqual(self.call(self.path + "/review", "POST", {
            "decision": "approved", "fingerprint": preview["fingerprint"],
        })[0], 409)

    def test_in_progress_preview_uses_index_not_the_worktree(self):
        qwen_team.atomic_write_json(self.run_dir / "state.json", self.state)
        (self.repo / "src/app.py").write_text("staged content\n", encoding="utf-8")
        self.git("add", "src/app.py")
        (self.repo / "src/app.py").write_text("unstaged content\n", encoding="utf-8")
        (self.repo / "outside-review.txt").write_text("untracked content\n", encoding="utf-8")
        code, preview = self.call()
        self.assertEqual(code, 200, preview)
        self.assertTrue(preview["index_only"])
        self.assertIn("+staged content", preview["diff"])
        self.assertNotIn("unstaged content", preview["diff"])
        self.assertNotIn("untracked content", preview["diff"])
        self.assertFalse(preview["decision_allowed"])

