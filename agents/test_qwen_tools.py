from pathlib import Path
import json
import os
import tempfile
import unittest
import threading
from unittest import mock

import qwen_agent
import qwen_integrations
import qwen_local_search
import qwen_team_ui
from test_qwen_team import _init_temp_git_repo, _no_proxy_request


class TestWorkspaceTools(unittest.TestCase):
    def test_find_tool_only_lists_available_local_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            readonly = qwen_agent.WorkspaceToolbox(root, read_only=True)
            self.assertEqual(json.loads(readonly.execute("FindTool", {"query":"Write"})), [])
            results = json.loads(readonly.execute("FindTool", {"query":"Grep"}))
            self.assertEqual(results[0]["name"], "Grep")
            writable = qwen_agent.WorkspaceToolbox(root)
            self.assertEqual(json.loads(writable.execute("FindTool", {"query":"Write"}))[0]["name"], "Write")

    def test_git_search_literal_tracks_only_and_bounds_query(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, _ = _init_temp_git_repo(Path(tmp), with_origin=False)
            (root / "untracked.txt").write_text("def add(", encoding="utf-8")
            results = qwen_local_search.search_tracked_code(str(root), "def add(")
            self.assertEqual(len(results["matches"]), 1)
            self.assertEqual(results["matches"][0]["path"], "src/app.py")
            self.assertFalse(results["truncated"])
            with self.assertRaises(ValueError):
                qwen_local_search.search_tracked_code(str(root), "a" * 161)
            with self.assertRaises(ValueError):
                qwen_local_search.search_tracked_code("//host/share", "add")


class TestToolsHttp(unittest.TestCase):
    def test_pipeline_child_does_not_inherit_integrations(self):
        with mock.patch.dict(os.environ, {
            "QWEN_GITHUB_MCP_TOKEN":"demo-token",
            "QWEN_GITHUB_MCP_ENABLED":"1",
            "QWEN_SEARXNG_ENABLED":"1",
        }):
            self.assertFalse({"QWEN_GITHUB_MCP_TOKEN", "QWEN_GITHUB_MCP_ENABLED", "QWEN_SEARXNG_ENABLED"}
                             & qwen_team_ui._pipeline_environment().keys())

    def test_catalog_token_and_lookup_require_explicit_consent(self):
        srv = qwen_team_ui.create_server(host="127.0.0.1", port=0, token="unit-test-only")
        base = "http://127.0.0.1:" + str(srv.server_address[1])
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        headers = {"X-Qwen-Token":"unit-test-only", "Content-Type":"application/json", "Origin":base}
        try:
            self.assertEqual(_no_proxy_request(base + "/api/tools/catalog")[0], 403)
            self.assertEqual(_no_proxy_request(base + "/api/tools/catalog", headers=headers)[0], 200)
            with mock.patch.object(qwen_integrations, "run_lookup", return_value={"untrusted":True}) as lookup:
                body = {"tool":"web.search","arguments":{"query":"public example"}}
                bad, _ = _no_proxy_request(base + "/api/tools/lookup", "POST", headers, body)
                self.assertEqual(bad, 400)
                lookup.assert_not_called()
                body["confirmed"] = True
                yes, _ = _no_proxy_request(base + "/api/tools/lookup", "POST", headers, body)
                self.assertEqual(yes, 200)
                lookup.assert_called_once_with("web.search", {"query":"public example"}, confirmed=True)
        finally:
            srv.shutdown()
            srv.server_close()
            thread.join(timeout=3)
