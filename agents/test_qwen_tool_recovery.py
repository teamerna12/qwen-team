"""Regression tests for a malformed local model tool call (not a live Codex call)."""
import io
import json
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

import qwen_agent
import qwen_team


def _malformed():
    body = b'{"error":{"message":"Failed to parse tool call arguments as JSON: missing closing quote"}}'
    return urllib.error.HTTPError("http://127.0.0.1/v1/chat/completions", 500, "test", {}, io.BytesIO(body))


def _call(tool, contents):
    return {"choices": [{"message": {"tool_calls": [
        {"id": "tool-1", "type": "function", "function": {"name": tool, "arguments": json.dumps(contents)}}
    ]}}]}


class ToolRecoveryTests(unittest.TestCase):
    def test_retry_preserves_previous_write_and_completes(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = []
            notes = []
            answers = iter([_call("Write", {"path": "pilot.py", "content": "value = 42"}),
                            _malformed(), _call("done", {"summary": "done"})])
            def reply(**kwargs):
                notes.append(kwargs["messages"][-1]["content"])
                value = next(answers)
                if isinstance(value, Exception):
                    raise value
                return value
            with patch.object(qwen_agent, "get_status", return_value={}), patch.object(
                qwen_agent, "_call_chat", side_effect=reply
            ) as model:
                result = qwen_agent.run_coding_task("synthetic only", tmp, allowed_files=["pilot.py"],
                                                    auto_start=False, model="synthetic", audit_hook=events.append)
            self.assertEqual(model.call_count, 3)
            self.assertIn("one small tool call", notes[-1])
            self.assertEqual((Path(tmp) / "pilot.py").read_text(encoding="utf-8"), "value = 42")
            self.assertEqual(result["summary"], "done")
            self.assertEqual(sum(e.get("action") == "retry_malformed_model_tool_arguments" for e in events), 1)

    def test_truncated_tool_batch_never_enters_history_or_runs_partial_writes(self):
        bad = _call("Write", {"path": "must_not_exist.py", "content": "rejected"})
        choice = bad["choices"][0]
        choice["finish_reason"] = "length"
        choice["message"]["tool_calls"].append({"id": "bad", "type": "function",
            "function": {"name": "Write", "arguments": '{"path":"broken.py","content":"incomplete'}})
        answers = iter([bad, _call("Write", {"path": "ok.py", "content": "valid = True"}),
                        _call("done", {"summary": "done"})])
        events = []
        def reply(**kwargs):
            for message in kwargs["messages"]:
                for tc in message.get("tool_calls", []):
                    self.assertIsInstance(json.loads(tc["function"]["arguments"]), dict)
            return next(answers)
        with tempfile.TemporaryDirectory() as tmp, patch.object(qwen_agent, "get_status", return_value={}):
            with patch.object(qwen_agent, "_call_chat", side_effect=reply) as model:
                result = qwen_agent.run_coding_task("synthetic", tmp,
                    allowed_files=["ok.py","must_not_exist.py","broken.py"], auto_start=False,
                    model="synthetic", audit_hook=events.append)
            self.assertEqual(model.call_count, 3)
            self.assertEqual(result["summary"], "done")
            self.assertTrue((Path(tmp) / "ok.py").is_file())
            self.assertFalse((Path(tmp) / "must_not_exist.py").exists())
        self.assertTrue(any(e.get("action") == "discarded_invalid_model_response"
                            and e.get("finish_reason") == "length" for e in events))

    def test_guarded_coder_uses_output_recovery_only_after_length_cap(self):
        truncated = _call("Write", {"path": "discard.py", "content": "n = 1"})
        truncated["choices"][0]["finish_reason"] = "length"
        model_answers = [truncated, _call("Write", {"path": "saved.py", "content": "n = 2"}),
                         _call("done", {"summary": "done"})]
        with tempfile.TemporaryDirectory() as tmp, patch.object(qwen_agent, "get_status", return_value={}):
            with patch.object(qwen_agent, "_call_chat", side_effect=model_answers) as model:
                qwen_agent.run_coding_task("synthetic", tmp, auto_start=False, model="synthetic",
                                            allowed_files=["discard.py", "saved.py"], coder_scope_guard=True)
            self.assertEqual([c.kwargs["max_tokens"] for c in model.call_args_list], [4096, 8192, 4096])
            self.assertTrue(all(c.kwargs["reasoning_effort"] == "off" for c in model.call_args_list))
            self.assertFalse((Path(tmp) / "discard.py").exists())
            self.assertTrue((Path(tmp) / "saved.py").exists())

    def test_two_truncated_responses_enter_bounded_fallback(self):
        partial = {"choices": [{"message": {"content": "unfinished"}, "finish_reason": "length"}]}
        with tempfile.TemporaryDirectory() as tmp, patch.object(qwen_agent, "get_status", return_value={}):
            with patch.object(qwen_agent, "_call_chat", return_value=partial) as model:
                with self.assertRaises(qwen_agent.ModelToolArgumentsError):
                    qwen_agent.run_coding_task("synthetic", tmp, auto_start=False, model="synthetic")
            self.assertEqual(model.call_count, 2)

    def test_repeat_is_bounded_and_generic_http_500_is_not_retried(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(qwen_agent, "get_status", return_value={}):
            with patch.object(qwen_agent, "_call_chat", side_effect=[_malformed(), _malformed()]) as model:
                with self.assertRaises(qwen_agent.ModelToolArgumentsError):
                    qwen_agent.run_coding_task("synthetic", tmp, auto_start=False, model="synthetic")
                self.assertEqual(model.call_count, 2)
            err = urllib.error.HTTPError("http://127.0.0.1/", 500, "generic", {}, io.BytesIO(b"unrelated"))
            with patch.object(qwen_agent, "_call_chat", side_effect=err) as model:
                with self.assertRaises(urllib.error.HTTPError):
                    qwen_agent.run_coding_task("synthetic", tmp, auto_start=False, model="synthetic")
                self.assertEqual(model.call_count, 1)

    def test_repeat_routes_once_to_existing_post_codex_gate_or_holds_locally(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            for local_only in (True, False):
                with self.subTest(local_only=local_only):
                    ctx = qwen_team.RunContext(
                        run_id="synthetic-fallback", task="synthetic", repo_dir=repo,
                        workspace_dir=repo, run_dir=repo / "run", branch="qwen/synthetic",
                        base_ref="HEAD", base_sha="", use_worktree=False, worktree_gitdir=None,
                        extra_env={}, policy={"escalation_policy": {"max_codex_calls": 1}},
                        local_only=local_only,
                        stop_latch_path=repo / "STOP", state={"plan": {"allowed_files": ["demo.py"]}},
                    )
                    with patch.object(qwen_team, "RECENT_RUNS_PATH", repo / "recent.json"), patch.object(
                        qwen_team, "stage_code", return_value={"tool_arguments_error": "malformed twice"}
                    ), patch.object(qwen_team, "stage_codex_escalate", return_value={"validation_passed": True}) as handoff, patch.object(
                        qwen_team, "_post_codex_finish", return_value={"status": "mocked_qa"}) as verify:
                        result = qwen_team._execute_state_machine(ctx)
                    if local_only:
                        self.assertEqual(result["status"], "held")
                        handoff.assert_not_called()
                        verify.assert_not_called()
                    else:
                        self.assertEqual(result["status"], "mocked_qa")
                        handoff.assert_called_once_with(ctx, reason="malformed twice",
                            root_cause_category="beyond_local_capability", reset_before_codex=False)
                        verify.assert_called_once_with(ctx, True)
