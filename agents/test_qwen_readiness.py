"""Regression tests for preflight guards."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import qwen_readiness as readiness


class ReadinessTests(unittest.TestCase):
    def test_flash_rejected_when_weights_and_headroom_exceed_memory(self):
        issue = readiness.model_memory_problem('qwen3.8-flash-next', 45_000, 31_000)
        self.assertIn('Flash-Next', issue)
        self.assertIsNone(readiness.model_memory_problem('qwen3.8-27b', 45_000, 31_000))

    def test_running_model_is_not_counted_a_second_time(self):
        self.assertIsNone(readiness.model_memory_problem('qwen3.8-27b', 0, 0, ['Qwen3.8-27B']))

    def test_docker_probe_runs_only_constant_version_in_empty_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {'runner': 'docker', 'docker_image': 'local-approved'}
            with patch.object(readiness.qwen_agent, '_run_process_tree', return_value={'exit_code': 127}) as run:
                issue = readiness.check_test_runtime('npm test', Path(tmp), cfg, {})
            self.assertIn('npm', issue)
            args, opts = run.call_args
            self.assertEqual(args[0], ['npm', '--version'])
            self.assertEqual(opts['sandbox_config'], cfg)
            self.assertNotEqual(opts['cwd'], Path(tmp))

    def test_os_reports_missing_test_command(self):
        with patch.object(readiness.shutil, 'which', return_value=None):
            issue = readiness.check_test_runtime('pytest -q', Path.cwd(), {'runner': 'os'}, {})
        self.assertIn("pytest", issue)

