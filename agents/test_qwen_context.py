import unittest
from unittest.mock import patch

import qwen_agent
import qwen_context as context


class ContextTests(unittest.TestCase):
    def test_diff_split_preserves_every_byte(self):
        one = "diff --git a/a b/a\n" + "+example\n" * 50
        two = one.replace("a/a b/a", "a/b b/b")
        self.assertEqual(context.chunks_for_review(one + two, 600), [one, two])
        with self.assertRaises(context.ContextBudgetError):
            context.chunks_for_review(one, 100)

    def test_exact_count_and_slot_output_reserve(self):
        request = {"messages": [], "max_tokens": 4096}
        def source(url, **kwargs):
            return {"tokens": list(range(300))} if url.endswith("/tokenize") else {"prompt": "exact"}
        good = context.prompt_guard(request, "", "coder", True, source, ("http://localhost", 4600))
        bad = context.prompt_guard(request, "", "coder", True, source, ("http://localhost", 4300))
        self.assertEqual(good["input_count"], 300)
        self.assertEqual(good["input_budget"], 376)
        self.assertTrue(good["fits"])
        self.assertFalse(bad["fits"])
        self.assertEqual(good["count_source"], "runtime_template_tokenizer")

    def test_never_send_required_overflow(self):
        audit = []
        with patch.object(qwen_agent, "_http_json") as http:
            with qwen_agent.context_role("coder", audit.append), self.assertRaises(context.ContextBudgetError):
                qwen_agent._call_chat([{"role": "user", "content": "ไทย" * 9000}], base_url="https://example.com")
            http.assert_not_called()
        self.assertFalse(audit[-1]["fits"])

    def test_evidence_matches_failures_not_repetitive_success(self):
        result = context.evidence_excerpt("passed test X\n" * 500 +
            "FAIL test_critical\n  File \"src/foo.py\", line 21\nAssertionError: expected 42 got 21\n"
            + "passed test X\n" * 500)
        self.assertIn("test_critical", result)
        self.assertIn("src/foo.py", result)
        self.assertIn("expected 42", result)
        self.assertLess(result.count("passed test X"), 10)

    def test_idle_swap_does_not_load_a_model_to_probe_it(self):
        urls = []
        def call(url, **kwargs):
            urls.append(url)
            return {"running": []}
        self.assertIsNone(context.locate_running_slot("http://127.0.0.1:8080", "inactive", call))
        self.assertEqual(len(urls), 1)
