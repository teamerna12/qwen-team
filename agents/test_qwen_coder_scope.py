from pathlib import Path
import json
import tempfile
import unittest
from unittest import mock

import qwen_agent


def response(*tools):
    return {
        "choices": [{"finish_reason": "tool_calls", "message": {
            "tool_calls": [{"id": f"call-{i}", "function": {"name": name, "arguments": json.dumps(args)}}
                           for i, (name, args) in enumerate(tools)],
        }}],
    }


class CoderScopeGuardTest(unittest.TestCase):
    def test_protected_writes_are_denied_before_create_or_edit(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp).resolve()
            source = ws / "source.py"
            test = ws / "tests" / "arbitrary_name.py"
            test.parent.mkdir()
            test.write_text("original", encoding="utf8")
            setup = ws / "unit" / "special.config"
            toolbox = qwen_agent.WorkspaceToolbox(
                ws, allowed_files={source, test, setup}, coder_scope_guard=True,
                coder_test_globs=["**/unit/*.config"],
            )
            self.assertIn("Protected test path", toolbox.execute("Edit", {"path": "tests/arbitrary_name.py",
                                    "old_string": "original", "new_string": "changed"}))
            self.assertIn("Protected test path", toolbox.execute("Write", {"path": "unit/special.config", "content": "bad"}))
            self.assertEqual(test.read_text(encoding="utf8"), "original")
            self.assertFalse(setup.parent.exists())
            self.assertIn("Written", toolbox.execute("Write", {"path": "source.py", "content": "good"}))

    def test_approval_requires_both_exact_test_grant_and_normal_allowlist(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp).resolve()
            args = {"path": "test_one.py", "content": "pass"}
            toolbox = qwen_agent.WorkspaceToolbox(
                ws, allowed_files=set(), allowed_file_globs=["*.py"],
                coder_scope_guard=True, approved_test_paths=[args["path"]],
            )
            self.assertIn("denied", toolbox.execute("Write", args))
            self.assertFalse((ws / args["path"]).exists())
            toolbox.allowed_files = {ws / args["path"]}
            self.assertIn("Written", toolbox.execute("Write", args))
            self.assertEqual((ws / args["path"]).read_text(encoding="utf8"), "pass")

    def test_scope_request_is_terminal_and_discards_other_calls_in_its_batch(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(qwen_agent, "get_status", return_value={}), \
                mock.patch.object(qwen_agent, "_run_process_tree") as shell, \
                mock.patch.object(qwen_agent, "_call_chat", return_value=response(
                    ("Write", {"path": "source.py", "content": "discard this"}),
                    ("need_scope_expansion", {"paths": ["extra.py", "extra.py", "tests/new_case.py"],
                                             "reason": "Shared implementation and a regression test."}),
                )) as chat:
            reports = []
            out = qwen_agent.run_coding_task(
                "test", tmp, allowed_files=["source.py"], validation_command="python -m unittest",
                auto_start=False, model="fixture-model", coder_scope_guard=True, audit_hook=reports.append,
            )
            self.assertEqual(out["scope_expansion_request"], {
                "paths": ["extra.py", "tests/new_case.py"], "reason": "Shared implementation and a regression test.",
            })
            self.assertFalse(out["stopped"])
            self.assertIsNone(out["validation"])
            self.assertFalse((Path(tmp) / "source.py").exists())
            self.assertEqual(out["files_changed"], [])
            tools = {t["function"]["name"] for t in chat.call_args.kwargs["tools"]}
            self.assertIn("need_scope_expansion", tools)
            self.assertNotIn("RunCommand", tools)
            self.assertTrue(any(row.get("action") == "scope_expansion_requested" for row in reports))
            shell.assert_not_called()

    def test_unsafe_scope_request_rejects_entire_batch_and_readonly_role_does_not_get_it(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(qwen_agent, "get_status", return_value={}), \
                mock.patch.object(qwen_agent, "_call_chat", side_effect=[
                    response(("Write", {"path": "source.py", "content": "discard"}),
                             ("need_scope_expansion", {"paths": ["../outside.py"], "reason": "not authorized"})),
                    response(("done", {"summary": "No additional files needed"})),
                    response(("done", {"summary": "QA finished"})),
                ]) as chat:
            result = qwen_agent.run_coding_task(
                "test", tmp, allowed_files=["source.py"], auto_start=False, model="fixture-model",
                coder_scope_guard=True,
            )
            self.assertIsNone(result["scope_expansion_request"])
            self.assertFalse((Path(tmp) / "source.py").exists())
            qwen_agent.run_coding_task("QA", tmp, auto_start=False, model="fixture-model", read_only=True,
                                      coder_scope_guard=True)
            self.assertNotIn("need_scope_expansion", {t["function"]["name"] for t in chat.call_args.kwargs["tools"]})

    def test_qa_legacy_mode_can_edit_test_paths_and_run_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp).resolve()
            toolbox = qwen_agent.WorkspaceToolbox(ws, allowed_file_globs=["**/tests/**"])
            self.assertIn("Written", toolbox.execute("Write", {"path": "tests/test_one.py", "content": "pass"}))
            self.assertTrue((ws / "tests" / "test_one.py").exists())
            advertised = {t["function"]["name"] for t in qwen_agent._workspace_tool_schemas(False, False)}
            self.assertIn("RunCommand", advertised)
            self.assertNotIn("need_scope_expansion", advertised)
