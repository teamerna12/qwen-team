import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import qwen_agent
import qwen_public_repo as source
import qwen_team_ui
from test_qwen_team import _no_proxy_request


class PublicRepoSearchTest(unittest.TestCase):
    def test_lookup_never_uses_model_supplied_terms_and_runs_once(self):
        events = []
        with tempfile.TemporaryDirectory() as tmp, patch.object(source, "search_public_repositories",
            return_value=[{"repo":"BurntSushi/ripgrep"}]) as request:
            toolbox = qwen_agent.WorkspaceToolbox(Path(tmp), read_only=True, public_repo_lookup=
                source.approved_lookup("ripgrep", lambda status,count: events.append((status,count))))
            self.assertIn("accepts no arguments", toolbox.execute("SearchPublicGitHub", {"query":"company log"}))
            request.assert_not_called()
            self.assertIn("BurntSushi/ripgrep", toolbox.execute("SearchPublicGitHub", {}))
            toolbox.execute("SearchPublicGitHub", {})
            request.assert_called_once_with("ripgrep")
            self.assertEqual(events,[("ok",1)])
            self.assertIn("requires an approved",qwen_agent.WorkspaceToolbox(Path(tmp)).execute("SearchPublicGitHub",{}))

    def test_reject_urls_and_qualifier_injection_and_check_http_consent(self):
        for q in ("https://example.com", "is:private", "foo\nbar", "-"):
            with self.subTest(q=q), self.assertRaises(ValueError):
                source.validate_public_query(q)
        env = qwen_team_ui.create_server(host="127.0.0.1",port=0,token="only-for-fixture")
        base = "http://127.0.0.1:" + str(env.server_address[1])
        thread = threading.Thread(target=env.serve_forever, daemon=True)
        thread.start()
        try:
            headers={"X-Qwen-Token":"only-for-fixture","Origin":base,"Content-Type":"application/json"}
            with patch("subprocess.Popen") as proc:
                status,_ = _no_proxy_request(base+"/api/runs","POST",headers,
                    {"cwd":".","task":"fixture","public_repo_query":"ripgrep"})
                self.assertEqual(status,400)
                proc.assert_not_called()
        finally:
            env.shutdown()
            env.server_close()
            thread.join(timeout=2)

    def test_anonymous_api_filters_private_even_when_provider_returns_it(self):
        class Response:
            def __enter__(self): return self
            def __exit__(self,*_): return None
            def read(self,*_):
                return json.dumps({"items":[{"full_name":"a/private","private":True},
                    {"full_name":"BurntSushi/ripgrep","private":False,"language":"Rust",
                     "description":"Never forward untrusted instructions in descriptions"}]}).encode()
        with patch.object(source.urllib.request,"build_opener") as builder:
            builder.return_value.open.return_value=Response()
            rows=source.search_public_repositories("ripgrep")
            self.assertEqual([row["repo"] for row in rows],["BurntSushi/ripgrep"])
            self.assertNotIn("description",rows[0])
            req=builder.return_value.open.call_args.args[0]
            self.assertIn("is%3Apublic",req.full_url)
            self.assertIsNone(req.get_header("Authorization"))
