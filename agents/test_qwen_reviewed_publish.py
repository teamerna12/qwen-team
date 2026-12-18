import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import qwen_team


class ReviewedPublishGateTest(unittest.TestCase):
    def test_gate_blocks_push_until_explicit_exact_release_and_pins_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            commit = "b" * 40
            fingerprint = "d" * 64
            branch = "qwen/review-test"
            ctx = qwen_team.RunContext(
                run_id="review-test", task="fixture", repo_dir=repo,
                workspace_dir=repo, run_dir=repo/"run", branch=branch,
                base_ref="main", base_sha="a" * 40, use_worktree=True,
                worktree_gitdir=None, extra_env={}, policy=qwen_team.load_policy(),
                local_only=True, no_pr=False, stop_latch_path=repo/"STOP",
                state={"status":"running","plan":{},
                       "verification_status":"verified","verified_test_count":2,
                       "validation_policy_version":qwen_team.VALIDATION_POLICY_VERSION,
                       "publish_state":{"committed_sha":commit}},
            )
            ctx.run_dir.mkdir()
            calls = []
            def fake_git(_, args, **_kwargs):
                calls.append(args)
                if args[:2] == ["remote","get-url"]: result = "https://github.com/test/repo.git"
                elif args[:2] == ["rev-parse","--abbrev-ref"]: result = branch
                elif args[:2] == ["rev-parse","HEAD"]: result = commit
                else: result = ""
                return {"exit_code":0,"stdout":result,"stderr":""}
            check_diff = SimpleNamespace(has_matching_approval=lambda *_: True)
            with (
                patch.dict(os.environ,{qwen_team.DASHBOARD_REVIEW_ENV:"1"}),
                patch.dict("sys.modules",{"qwen_run_changes":check_diff}),
                patch.object(qwen_team,"RECENT_RUNS_PATH",repo/"recent.json"),
                patch.object(qwen_team,"_git",side_effect=fake_git),
                patch.object(qwen_team,"_list_porcelain_files",return_value=[]),
                patch.object(qwen_team,"check_blast_radius",return_value={"passed":True}),
                patch.object(qwen_team,"resolve_gh_exe",return_value="gh.exe"),
                patch.object(qwen_team.qwen_agent,"_run_process_tree",
                             return_value={"exit_code":0,"stdout":"https://github.com/test/repo/pull/1","stderr":""}) as gh,
            ):
                res = qwen_team.stage_publish_pr(ctx)
                self.assertEqual(res["status"],"paused")
                self.assertTrue(ctx.state["publish_state"]["review_required"])
                self.assertEqual(ctx.state["publish_state"]["review_target"],"test/repo")
                self.assertFalse(any(args[0]=="push" for args in calls))
                gh.assert_not_called()
                qwen_team.atomic_write_json(ctx.run_dir/"human_review.json",{"decision":"approved","fingerprint":fingerprint})
                ctx.reviewed_publish_revision = "e"*64
                self.assertEqual(qwen_team.stage_publish_pr(ctx)["status"],"paused")
                self.assertFalse(any(args[0]=="push" for args in calls))
                ctx.reviewed_publish_revision = fingerprint
                self.assertEqual(qwen_team.stage_publish_pr(ctx)["status"],"completed")
                self.assertIn(["push","origin",f"{commit}:refs/heads/{branch}"],calls)
                self.assertIn("--repo",gh.call_args.args[0])
