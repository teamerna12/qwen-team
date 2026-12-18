import unittest
from unittest import mock

import qwen_performance as perf


class PerformanceTests(unittest.TestCase):
    def test_gpu_keeps_zero_and_marks_unsupported_missing(self):
        device, = perf._gpu_rows('RTX 5000, 0, 896, 32760, 32, N/A, 0, 596.71\n')
        self.assertEqual(device["load"], 0)
        self.assertIsNone(device["encode"])
        self.assertEqual(device["decode"], 0)
        self.assertEqual(device["total_mib"], 32760)

    def test_reject_malformed_or_non_numeric_data(self):
        self.assertEqual(perf._gpu_rows("No devices were found"), [])
        for value in ("NaN", "Infinity", "-1", None):
            self.assertIsNone(perf._number(value))

    def test_cache_shares_one_collection(self):
        with mock.patch.object(perf, "_cache", None), mock.patch.object(perf, "_next_sample", 0), \
             mock.patch.object(perf, "_collect", return_value={"available": True}) as collect:
            self.assertEqual(perf.snapshot(), perf.snapshot())
            collect.assert_called_once()
