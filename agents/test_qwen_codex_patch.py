import json
from pathlib import Path
import tempfile
import unittest

import qwen_codex_patch as patch


class ScopedCodexPatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.file = self.root / "invoice.py"
        self.file.write_bytes(b"old = 1\r\n")
        self.frozen = patch.snapshots(self.root, ["invoice.py"], {"invoice.py"}, lambda _: False, lambda _: False)

    def propose(self, name="invoice.py", content="new = 2\n"):
        return {"summary": "replace", "edits": [{"path": name, "content": content}]}

    def test_valid_patch_preserves_line_endings(self):
        self.assertEqual(patch.apply(self.root, self.propose(), self.frozen, lambda _: False), ["invoice.py"])
        self.assertEqual(self.file.read_bytes(), b"new = 2\r\n")

    def test_outside_protected_and_unlisted_unchanged(self):
        for name in ("../invoice.py", ".git/config", "other.py", ".qwen-team.json", "invoice.py:ads"):
            with self.subTest(path=name), self.assertRaises(ValueError):
                patch.apply(self.root, self.propose(name), self.frozen, lambda _: False)
        self.assertEqual(self.file.read_bytes(), b"old = 1\r\n")

    def test_conflict_and_secret_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "secret"):
            patch.snapshots(self.root, ["invoice.py"], {"invoice.py"}, lambda _: False, lambda _: True)
        self.file.write_text("already changed\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "changed since"):
            patch.apply(self.root, self.propose(), self.frozen, lambda _: False)
        self.assertIn("already changed", self.file.read_text())

    def test_reject_all_when_second_edit_is_not_allowed(self):
        proposal = self.propose()
        proposal["edits"].append({"path": "not-approved.py", "content": "nothing\n"})
        with self.assertRaises(ValueError):
            patch.apply(self.root, proposal, self.frozen, lambda _: False)
        self.assertEqual(self.file.read_bytes(), b"old = 1\r\n")

