"""Controlled Docker CLI lifecycle checks; actual isolation remains in test_sandbox.py."""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools.sandbox_runner import run_sandboxed_subprocess


class SandboxCleanupLifecycleTests(unittest.TestCase):
    def run_controlled(self, cleanup, script="print('actual command output')", **kwargs):
        # Only replace the Docker CLI, not Popen, pipe readers or process waiting.
        real_popen = subprocess.Popen
        with tempfile.TemporaryDirectory() as repo, \
                patch.dict(os.environ, {"ENVIRONMENT": "development", "GITHUB_TOKEN": "test-only"}), \
                patch("tools.auth.is_lease_lost", return_value=False), \
                patch("tools.sandbox_runner.is_docker_available", return_value=True), \
                patch("tools.sandbox_runner.subprocess.Popen", side_effect=lambda *a, **kw:
                      real_popen([sys.executable, "-c", script], **kw)) as launch, \
                patch("tools.sandbox_runner.subprocess.run", side_effect=cleanup) as remove, \
                patch("time.sleep"):
            result = run_sandboxed_subprocess(["python", "-c", script], repo_path=repo, **kwargs)
        # The attached streams still deliver output; disabling daemon logs
        # prevents an untrusted process from bypassing the capture byte cap.
        self.assertIn("--log-driver=none", launch.call_args.args[0])
        for call in remove.call_args_list:
            self.assertEqual(call.args[0][:3], ["docker", "rm", "-f"])
            self.assertGreater(call.kwargs["timeout"], 0)
            self.assertLessEqual(call.kwargs["timeout"], 20)
            self.assertNotIn("GITHUB_TOKEN", call.kwargs["env"])
        return result, remove.call_count

    def test_cleanup_timeout_cannot_report_success(self):
        def timeout(*args, **kwargs):
            raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

        result, attempts = self.run_controlled(timeout)
        self.assertEqual(attempts, 2)
        self.assertEqual(result["status"], "ERROR")
        self.assertNotEqual(result["returncode"], 0)
        self.assertFalse(result["container_cleaned"])
        self.assertTrue(result["docker_cli_reaped"])
        self.assertIn("cleanup could not be verified", result["error"])
        self.assertIn("actual command output", result["stdout"])

    def test_cleanup_retry_can_confirm_absence(self):
        failure = subprocess.TimeoutExpired(["docker", "rm"], 20)
        absent = subprocess.CompletedProcess([], 1, "", "Error: No such container")
        result, attempts = self.run_controlled([failure, absent])
        self.assertEqual(attempts, 2)
        self.assertEqual(result["status"], "SUCCESS")
        self.assertTrue(result["container_cleaned"])
        self.assertTrue(result["docker_cli_reaped"])

    def test_timeout_remains_timeout_after_confirmed_cleanup(self):
        removed = subprocess.CompletedProcess([], 0, "", "")
        result, attempts = self.run_controlled(
            [removed], script="import time; time.sleep(10)", timeout=0.1)
        self.assertEqual(attempts, 1)
        self.assertEqual(result["status"], "TIMEOUT")
        self.assertTrue(result["container_cleaned"])
        self.assertTrue(result["docker_cli_reaped"])

    def test_failure_reason_survives_full_stderr_budget(self):
        denied = subprocess.CompletedProcess([], 1, "", "daemon denied")
        result, attempts = self.run_controlled(
            [denied, denied], script="import sys; sys.stderr.write('x' * 4096)", max_output_bytes=128)
        self.assertEqual(attempts, 2)
        self.assertEqual(result["status"], "ERROR")
        self.assertTrue(result["stderr_truncated"])
        self.assertLessEqual(len(result["stderr"]), 128)
        self.assertIn("cleanup could not be verified", result["stderr"])


if __name__ == "__main__":
    unittest.main()
