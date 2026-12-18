import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import qwen_job_queue
import qwen_team_ui
from test_qwen_team import _no_proxy_request


class TestQueueStore(unittest.TestCase):
    def test_reorder_claim_exclusivity_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "jobs.sqlite3"
            q = qwen_job_queue.JobQueue(path)
            q.initialize(lambda *_: False)
            first = q.enqueue({"task": "one"})
            second = q.enqueue({"task": "two"})
            q.mutate(second, "up")
            self.assertIsNone(q.claim(123, 100))
            q.pause(False)
            self.assertEqual(q.claim(123, 100)[0], second)
            self.assertIsNone(q.claim(456, 200))
            q = qwen_job_queue.JobQueue(path)
            q.initialize(lambda *_: False)
            self.assertTrue(q.snapshot()["paused"])
            self.assertEqual(q.snapshot()["jobs"][0]["status"], "interrupted")
            q.pause(False)
            self.assertEqual(q.claim(123, 300)[0], first)
            self.assertIsNone(q.claim(123, 300))
            q.finish(first, launched=True)
            self.assertEqual([row["id"] for row in q.snapshot()["jobs"]], [second])

    def test_live_claim_is_not_cleared_by_second_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "jobs.sqlite3"
            a, b = (qwen_job_queue.JobQueue(path) for _ in range(2))
            a.initialize(lambda *_: True)
            job = a.enqueue({"task":"one"})
            a.pause(False)
            self.assertEqual(a.claim(123, 100)[0], job)
            b.initialize(lambda pid, started: pid == 123 and started == 100)
            self.assertEqual(b.snapshot()["jobs"][0]["status"], "claimed")
            b.pause(False)
            self.assertIsNone(b.claim(777, 200))


class TestQueueHttp(unittest.TestCase):
    def test_http_stop_clear_and_resume_never_launch_without_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            server = qwen_team_ui.create_server(host="127.0.0.1", port=0, token="queue-test-only",
                lock_path=root/"gpu", stop_latch_path=root/"STOP", recent_runs_path=root/"recent.json")
            base = "http://127.0.0.1:" + str(server.server_address[1])
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            headers = {"X-Qwen-Token":"queue-test-only","Origin":base,"Content-Type":"application/json"}
            started = threading.Event()
            released = threading.Event()
            class FakeProcess:
                pid = 1000
                returncode = 0
                def poll(self): return None if not released.is_set() else 0
                def communicate(self):
                    started.set()
                    released.wait(6)
                    return b"",b""
            def request(path, method, data):
                status, raw = _no_proxy_request(base+path, method, headers, data)
                return status, json.loads(raw)
            def job(**data):
                return request("/api/job-queue","POST",data)
            try:
                with patch.object(qwen_team_ui.subprocess, "Popen", return_value=FakeProcess()) as spawn:
                    self.assertEqual(_no_proxy_request(base+"/api/job-queue")[0],403)
                    self.assertEqual(job(action="enqueue",cwd=tmp,task="No cloud",enable_codex=True)[0],400)
                    good, state = job(action="enqueue",cwd=tmp,task="Local queue")
                    self.assertEqual(good,200)
                    self.assertTrue(state["paused"])
                    self.assertEqual(request("/api/stop","POST",{})[0],200)
                    self.assertEqual(job(action="resume")[0],423)
                    self.assertEqual(request("/api/stop","DELETE",{})[0],200)
                    self.assertTrue(request("/api/job-queue","GET",None)[1]["paused"])
                    spawn.assert_not_called()
                    self.assertEqual(job(action="resume")[0],200)
                    self.assertTrue(started.wait(4))
                    self.assertEqual(spawn.call_count,1)
                    argv = spawn.call_args.args[0]
                    self.assertIn("--local-only",argv)
                    self.assertIn("--no-pr",argv)
                    self.assertNotIn("--enable-codex",argv)
                    self.assertEqual(job(action="enqueue",cwd=tmp,task="Wait for first")[0],200)
                    self.assertEqual(job(action="pause")[0],200)
                    released.set()
                    self.assertEqual(spawn.call_count,1)
            finally:
                released.set()
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)
                deadline = time.monotonic()+3
                while any(j["status"]=="claimed" for j in server.jobs.snapshot()["jobs"]) and time.monotonic()<deadline:
                    time.sleep(0.02)
