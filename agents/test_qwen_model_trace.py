"""Exercise the opt-in trace against a synthetic loopback model server."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
from unittest.mock import patch

import qwen_agent
import qwen_team


class TraceHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        req = self.rfile.read(int(self.headers["Content-Length"]))
        status = 500 if json.loads(req)["model"] == "fail" else 200
        body = json.dumps({"error": {"message": "synthetic backend detail"}} if status == 500
                          else {"choices": [{"message": {"content": "synthetic reply"}}]}).encode()
        self.send_response(status)
        self.send_header("Set-Cookie", "private=not-logged")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ModelTraceTests(unittest.TestCase):
    def test_full_chat_trace_with_http_error_and_no_headers(self):
        with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), TraceHandler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            url = f"http://127.0.0.1:{server.server_port}/v1/chat/completions?secret=not-logged"
            path = Path(tmp) / "trace.jsonl"
            text = "synthetic source content " * 1000
            payload = {"model": "ok", "messages": [{"role": "user", "content": text}]}
            try:
                qwen_agent._http_json(url, payload)
                self.assertFalse(path.exists())
                with qwen_agent.model_http_trace(path):
                    qwen_agent._http_json(url, payload)
                    with self.assertRaises(urllib.error.HTTPError) as caught:
                        qwen_agent._http_json(url, {**payload, "model": "fail"})
                    self.assertIn(b"synthetic backend detail", caught.exception.read())
                    with patch.object(urllib.request, "urlopen") as external:
                        external.return_value.__enter__.return_value.read.return_value = b"{}"
                        qwen_agent._http_json("https://example.invalid/v1/chat/completions", payload)
                qwen_agent._http_json(url, payload)
            finally:
                server.shutdown()
                thread.join(timeout=2)
            raw = path.read_text(encoding="utf-8")
            rows = [json.loads(line) for line in raw.splitlines()]
            self.assertEqual([r["event"] for r in rows], ["request", "response", "request", "http_error"])
            self.assertEqual(rows[0]["payload"]["messages"][0]["content"], text)
            self.assertEqual(rows[0]["request_id"], rows[1]["request_id"])
            self.assertIn("synthetic reply", rows[1]["body"])
            self.assertEqual(rows[3]["status"], 500)
            self.assertIn("synthetic backend detail", rows[3]["body"])
            self.assertNotIn("not-logged", raw)

    def test_pipeline_uses_default_trace_and_keeps_previous_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            ctx = qwen_team.RunContext(
                run_id="normal-run", task="synthetic", repo_dir=repo,
                workspace_dir=repo, run_dir=repo / "run", branch="qwen/synthetic",
                base_ref="HEAD", base_sha="", use_worktree=False, worktree_gitdir=None,
                extra_env={}, policy={}, state={"status": "running", "stage": "plan"},
            )
            def execute(_ctx):
                return {"trace": qwen_agent.active_model_http_trace()}

            with patch.object(qwen_team, "MODEL_TRACE_ROOT", root / "private"), patch.object(
                qwen_team, "RECENT_RUNS_PATH", root / "recent.json"
            ), patch.object(qwen_team, "_execute_state_machine", side_effect=execute), patch.dict(
                os.environ, {"QWEN_MODEL_TRACE": ""}
            ):
                first = qwen_team._run_with_terminal_state(ctx)["trace"]
                resumed = qwen_team._run_with_terminal_state(ctx)["trace"]
                with patch.dict(os.environ, {"QWEN_MODEL_TRACE": "off"}):
                    self.assertIsNone(qwen_team._run_with_terminal_state(ctx)["trace"])
            self.assertTrue(first.is_file() and resumed.is_file())
            self.assertTrue(first.is_relative_to((root / "private").resolve()))
            self.assertNotEqual(first, resumed)
            self.assertEqual(ctx.state["model_trace_files"], [str(first), str(resumed)])
