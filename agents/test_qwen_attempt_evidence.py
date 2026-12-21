from __future__ import annotations

from pathlib import Path
import os
import subprocess
import tempfile
import unittest

from qwen_attempt_evidence import (
    EvidenceError, attempt_diff, checkpoint_attempt, fingerprint_attempt, log_excerpt,
)


class AttemptEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name).resolve()
        self.git("init", "-q")
        self.git("config", "user.name", "Evidence test")
        self.git("config", "user.email", "evidence@example.invalid")
        self.git("config", "core.autocrlf", "false")
        self.write("source.txt", b"base\n")
        self.write("delete.txt", b"remove me\n")
        self.write(".gitignore", b"ignored/\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD").strip().decode()

    def git(self, *args):
        result = subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)
        return result.stdout

    def write(self, path, content):
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content)

    def checkpoint(self):
        return checkpoint_attempt(self.repo, run_id="fixture-1", attempt=1, base=self.base)

    def test_complete_immutable_diff_and_unmodified_index(self):
        self.write("source.txt", b"index version\n")
        self.git("add", "source.txt")
        self.write("source.txt", b"working version\n")
        self.write("new path/ไทย.txt", "ทดสอบ\n".encode())
        (self.repo / "delete.txt").unlink()
        real_index = (self.repo / ".git" / "index").read_bytes()
        evidence = self.checkpoint()
        self.assertEqual(evidence.base, self.base)
        self.assertEqual(set(evidence.changed_paths), {"source.txt", "new path/ไทย.txt", "delete.txt"})
        self.assertEqual(evidence.diff_sha256, fingerprint_attempt(self.repo, base=self.base))
        self.assertEqual(self.git("rev-parse", "HEAD").strip().decode(), self.base)
        self.assertEqual(real_index, (self.repo / ".git" / "index").read_bytes())
        diff = attempt_diff(self.repo, evidence.to_dict())
        self.assertIn("+working version", diff)
        self.assertIn("+ทดสอบ", diff)
        self.assertIn("-remove me", diff)
        self.assertNotIn("+index version", diff)
        self.write("source.txt", b"later dirty worktree\n")
        self.write(".gitattributes", b"source.txt -diff\n")
        self.assertNotEqual(evidence.diff_sha256, fingerprint_attempt(self.repo, base=self.base))
        self.assertEqual(diff, attempt_diff(self.repo, evidence))
        with self.assertRaises(EvidenceError):
            self.checkpoint()
        self.assertEqual(self.git("rev-parse", evidence.ref).strip().decode(), evidence.checkpoint)

    def test_ignores_git_excludes_and_runtime_caches(self):
        self.write(".git/info/exclude", b"local-only.txt\n")
        for path in ("ignored/a.txt", "local-only.txt", ".qwen-team/runs/1/state.json",
                     ".pytest_cache/v/cache/lastfailed", "some/__pycache__/code.pyc"):
            self.write(path, b"must not appear\n")
        evidence = self.checkpoint()
        self.assertEqual(evidence.changed_paths, ())
        self.assertEqual(attempt_diff(self.repo, evidence), "")

    def test_refuses_unignored_credentials_and_staged_runtime(self):
        self.write("private/.env", b"example\n")
        with self.assertRaisesRegex(EvidenceError, "Protected"):
            self.checkpoint()
        (self.repo / "private" / ".env").unlink()
        self.write(".qwen-team/state.json", b"{}\n")
        self.git("add", "-f", ".qwen-team/state.json")
        with self.assertRaisesRegex(EvidenceError, "Protected"):
            self.checkpoint()
        self.assertEqual(self.git("for-each-ref", "refs/qwen-attempts"), b"")

    def test_refuses_link(self):
        path = self.repo / "link"
        try:
            path.symlink_to(self.repo / "source.txt")
        except OSError:
            self.skipTest("Host does not grant symlink creation.")
        with self.assertRaisesRegex(EvidenceError, "Linked"):
            self.checkpoint()

    @unittest.skipUnless(os.name == "nt", "Windows reparse-point check")
    def test_refuses_junction(self):
        with tempfile.TemporaryDirectory() as outside:
            (Path(outside) / "not-candidate.txt").write_bytes(b"must not read outside the checkout")
            junction = self.repo / "junction"
            subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), outside],
                           check=True, capture_output=True)
            try:
                with self.assertRaisesRegex(EvidenceError, "Linked"):
                    self.checkpoint()
            finally:
                junction.rmdir()

    def test_no_git_clean_filter_execution(self):
        self.write(".gitattributes", b"new.txt filter=mustnotrun\n")
        self.git("config", "filter.mustnotrun.clean", "false")
        self.git("config", "filter.mustnotrun.required", "true")
        self.write("new.txt", b"new raw bytes\n")
        self.assertIn("+new raw bytes", attempt_diff(self.repo, self.checkpoint()))

    def test_crlf_checkout_does_not_create_false_content_change(self):
        self.write("source.txt", b"base\r\n")
        evidence = self.checkpoint()
        self.assertEqual(evidence.changed_paths, ())

    def test_modified_evidence_ref_and_hash_are_rejected(self):
        evidence = self.checkpoint()
        data = evidence.to_dict()
        data["diff_sha256"] = "1" * 64
        with self.assertRaisesRegex(EvidenceError, "hash"):
            attempt_diff(self.repo, data)
        self.git("update-ref", evidence.ref, self.base)
        with self.assertRaisesRegex(EvidenceError, "pinned"):
            attempt_diff(self.repo, evidence)

    def test_log_excerpt_bounds_and_keeps_tail(self):
        self.assertEqual(log_excerpt(b"A\x00B"), "A B")
        self.assertLessEqual(len(log_excerpt("x" * 1000 + "END", limit=30)), 30)
        self.assertTrue(log_excerpt("x" * 1000 + "END", limit=30).endswith("END"))
        self.assertEqual(log_excerpt("ข้อความไทย", limit=3), "ไทย")


if __name__ == "__main__":
    unittest.main()
