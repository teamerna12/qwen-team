import json
import os
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import qwen_integrations as qi


class IntegrationsTest(unittest.TestCase):
    def test_catalog_and_discovery_are_offline_by_default(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(qi, "_github_call") as github, \
                patch.object(qi, "_searxng_search") as search:
            rows = qi.catalog()
            self.assertEqual([row["id"] for row in rows], ["github.issue", "github.pull_request", "web.search"])
            self.assertTrue(all(not row["available"] and row["manual_only"] for row in rows))
            self.assertEqual(qi.discover_tools("pr", roles=("reviewer",))[0]["id"], "github.pull_request")
            self.assertEqual(qi.discover_tools("pr", roles=("unknown",)), [])
            self.assertEqual(qi.discover_tools("lemons"), [])
            github.assert_not_called()
            search.assert_not_called()

    def test_confirmation_and_enablement_cannot_be_inferred_from_env_token(self):
        args = {"owner": "github", "repo": "github-mcp-server", "number": 1}
        with patch.dict(os.environ, {qi.GITHUB_TOKEN_ENV: "unused_test_token"}, clear=True), \
                patch.object(qi, "_github_call") as caller:
            for confirmation in (None, False, "true", 1):
                with self.subTest(confirmation=confirmation), self.assertRaisesRegex(qi.IntegrationError, "Confirm"):
                    qi.run_lookup("github.issue", args, confirmed=confirmation)
            with self.assertRaisesRegex(qi.IntegrationError, "Off"):
                qi.run_lookup("github.issue", args, confirmed=True)
            caller.assert_not_called()

    def test_reject_unsupported_and_unexpected_parameters(self):
        good = {"owner": "octocat", "repo": "Hello-World", "number": 42}
        for tool, args in (
            ("github.issue_write", good),
            ("github.issue", {**good, "method": "update"}),
            ("github.issue", {**good, "owner": "https://localhost"}),
            ("github.issue", {**good, "repo": "../private"}),
            ("github.issue", {**good, "number": True}),
            ("web.search", {"query": "a\nprivate code"}),
            ("web.search", {"query": "python", "endpoint": "http://localhost"}),
        ):
            with self.subTest(tool=tool, args=args), self.assertRaises(qi.IntegrationError):
                qi.run_lookup(tool, args, confirmed=True)

    def test_github_methods_are_read_only_and_errors_do_not_disclose_token(self):
        token = "unused_test_token"
        options = {qi.GITHUB_TOKEN_ENV: token, qi.GITHUB_ENABLED_ENV: "1"}
        args = {"owner": "octocat", "repo": "Hello-World", "number": 42}
        with patch.dict(os.environ, options, clear=True), patch.object(qi.importlib.util, "find_spec", return_value=True), \
                patch.object(qi, "_github_call", new=AsyncMock(return_value="GitHub content")) as call:
            issue = qi.run_lookup("github.issue", args, confirmed=True)
            call.assert_awaited_once_with("issue_read", {"owner": "octocat", "repo": "Hello-World",
                                                        "issue_number": 42, "method": "get"}, token)
            self.assertTrue(issue["untrusted"])
            self.assertEqual(issue["text"], "GitHub content")
            qi.run_lookup("github.pull_request", args, confirmed=True)
            call.assert_awaited_with("pull_request_read", {"owner": "octocat", "repo": "Hello-World",
                                                          "pullNumber": 42, "method": "get"}, token)
            self.assertNotIn(token, json.dumps(qi.catalog()))
            call.side_effect = RuntimeError(f"SDK error includes {token}")
            with self.assertRaises(qi.IntegrationError) as err:
                qi.run_lookup("github.issue", args, confirmed=True)
            self.assertNotIn(token, str(err.exception))

    def test_search_gate_and_loopback_transport(self):
        args = {"query": "Python unittest & mocks"}
        with patch.dict(os.environ, {}, clear=True), patch.object(qi, "_searxng_search") as search:
            with self.assertRaisesRegex(qi.IntegrationError, "Off"):
                qi.run_lookup("web.search", args, confirmed=True)
            search.assert_not_called()
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value.read.return_value = json.dumps({"results": [
            {"url": "javascript:bad", "title": "not allowed"},
            {"url": "http://name@example.invalid/path", "title": "not allowed"},
            {"url": "https://docs.python.org/3/library/unittest.html", "title": "unittest", "content": "Docs"},
        ]}).encode()
        with patch.dict(os.environ, {qi.WEB_ENABLED_ENV: "1"}, clear=True), \
                patch.object(qi.urllib.request, "build_opener", return_value=opener) as builder:
            with self.assertRaisesRegex(qi.IntegrationError, "Confirm"):
                qi.run_lookup("web.search", args)
            result = qi.run_lookup("web.search", args, confirmed=True)
        self.assertTrue(result["untrusted"])
        self.assertEqual([row["title"] for row in result["results"]], ["unittest"])
        self.assertEqual(builder.call_args.args[0].proxies, {})
        self.assertIsInstance(builder.call_args.args[1], qi._NoRedirect)
        req = opener.open.call_args.args[0]
        self.assertTrue(req.full_url.startswith("http://127.0.0.1:8888/search?"))
        self.assertIn("Python+unittest+%26+mocks", req.full_url)


if __name__ == "__main__":
    unittest.main()
