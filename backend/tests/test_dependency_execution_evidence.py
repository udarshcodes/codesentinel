"""Execution evidence must come from trusted preparation, not parse/build success."""
import asyncio
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agents.validator import agent_validator
from tools.node_dependencies import prepare_node_dependencies
from tools.uv_lock_repair import verify_uv_lock


MANIFEST = '[project]\nname="example"\nversion="1.0.0"\ndependencies=["idna==3.10"]\n'
LOCK = 'version = 1\n[[package]]\nname="example"\nversion="1.0.0"\nsource={virtual="."}\n'


class DependencyExecutionEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)

    def node_fixture(self):
        (self.repo / "package.json").write_text(json.dumps({"dependencies": {"example": "1.0.0"}}))
        (self.repo / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "packages": {
            "": {"dependencies": {"example": "1.0.0"}},
            "node_modules/example": {"version": "1.0.0", "resolved": "https://registry.npmjs.org/example/-/example-1.0.0.tgz",
                                     "integrity": "sha512-example"}}}))

    def test_npm_evidence_distinguishes_new_install_and_cache(self):
        self.node_fixture()
        installs = []

        def run(command, **kwargs):
            if "npm" in command:
                self.assertIn("--ignore-scripts", command)
                self.assertIn("ci", command)
                self.assertNotIn(str(self.repo), " ".join(command))
                installs.append(command)
                (Path(kwargs["cwd"]) / "node_modules").mkdir()
            return SimpleNamespace(returncode=0, stdout="1 /deps/node_modules", stderr="")

        with patch("tools.node_dependencies._prepared", {}) as cache, patch("tools.node_dependencies.subprocess.run", side_effect=run):
            first = prepare_node_dependencies(str(self.repo))
            second = prepare_node_dependencies(str(self.repo))
            for workspace in cache.values():
                workspace.cleanup()
        self.assertEqual(len(installs), 1)
        self.assertEqual(first["status"], "ready")
        self.assertFalse(first["evidence"]["cached"])
        self.assertTrue(second["evidence"]["cached"])
        self.assertEqual(first["evidence"]["lock_sha256"], hashlib.sha256((self.repo / "package-lock.json").read_bytes()).hexdigest())

    def test_npm_mutated_lock_is_not_installation_evidence(self):
        self.node_fixture()

        def run(command, **kwargs):
            if "npm" in command:
                lock = Path(kwargs["cwd"]) / "package-lock.json"
                lock.write_text(lock.read_text() + "\n")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch("tools.node_dependencies.subprocess.run", side_effect=run):
            outcome = prepare_node_dependencies(str(self.repo))
        self.assertEqual(outcome["status"], "failed")
        self.assertNotIn("evidence", outcome)

    def uv_fixture(self):
        (self.repo / "pyproject.toml").write_text(MANIFEST)
        (self.repo / "uv.lock").write_text(LOCK)

    def test_uv_check_is_source_free_and_non_mutating(self):
        self.uv_fixture()

        def run(command, **kwargs):
            if "lock" in command:
                self.assertIn("--check", command)
                self.assertIn("--no-build", command)
                self.assertIn("--no-sources", command)
                self.assertNotIn(str(self.repo), " ".join(command))
            return SimpleNamespace(returncode=0, stdout="", stderr="Resolved 2 packages in 1ms")

        with patch("tools.uv_lock_repair.shutil.which", return_value="/trusted/uv"), patch(
            "tools.python_runtime.prepare_project_runtime", return_value=None
        ), patch("tools.uv_lock_repair.subprocess.run", side_effect=run):
            outcome = verify_uv_lock(str(self.repo), "pyproject.toml")
        self.assertEqual(outcome["status"], "ready")
        self.assertEqual(outcome["resolved_packages"], 2)
        self.assertEqual(outcome["lock_sha256"], hashlib.sha256(LOCK.encode()).hexdigest())
        self.assertEqual((self.repo / "uv.lock").read_text(), LOCK)

    def test_uv_failure_or_unexpected_mutation_is_not_a_pass(self):
        self.uv_fixture()
        for exit_code, mutate in [(1, False), (0, True)]:
            with self.subTest(exit_code=exit_code, mutate=mutate):
                def run(command, **kwargs):
                    if "lock" in command and mutate:
                        (Path(kwargs["cwd"]) / "uv.lock").write_text(LOCK + "\n")
                    return SimpleNamespace(returncode=exit_code, stdout="", stderr="")

                with patch("tools.uv_lock_repair.shutil.which", return_value="/trusted/uv"), patch(
                    "tools.python_runtime.prepare_project_runtime", return_value=None
                ), patch("tools.uv_lock_repair.subprocess.run", side_effect=run):
                    outcome = verify_uv_lock(str(self.repo), "pyproject.toml")
                self.assertEqual(outcome["status"], "failed")
                self.assertFalse(outcome["lock_consistent"])
                self.assertEqual((self.repo / "uv.lock").read_text(), LOCK)

    def test_validator_blocks_even_if_build_would_pass(self):
        self.uv_fixture()
        state = {"repo_local_path": str(self.repo), "patches": [{"file": "uv.lock", "applied": True}]}
        with patch("tools.project_dependencies.prepare_python_dependencies", return_value={"status": "image_ready"}), patch(
            "tools.uv_lock_repair.verify_uv_lock", return_value={"status": "failed", "exit_code": 1}
        ), patch("agents.validator.run_sandboxed_subprocess") as launch:
            result = asyncio.run(agent_validator(state))["validation_results"][-1]
        launch.assert_not_called()
        self.assertFalse(result["passed"])
        self.assertFalse(result["tests_executed"])
        self.assertEqual(result["dependency_evidence"][0]["status"], "failed")
        self.assertIn("[FAILED] pyproject.toml - uv lock verification", result["logs"])

    def test_validator_carries_real_preparation_records_to_diagnostics(self):
        self.node_fixture()
        self.uv_fixture()
        state = {"repo_local_path": str(self.repo), "patches": [
            {"file": "uv.lock", "applied": True}, {"file": "package-lock.json", "applied": True}]}
        npm = {"command": "npm ci --ignore-scripts", "cached": True, "lock_consistent": True}
        uv = {"command": "uv lock --check", "status": "ready", "lock_consistent": True}
        with patch("tools.project_dependencies.prepare_python_dependencies", return_value={"status": "image_ready"}), patch(
            "tools.uv_lock_repair.verify_uv_lock", return_value=uv
        ), patch("tools.node_dependencies.prepare_node_dependencies", return_value={"status": "ready", "evidence": npm}), patch(
            "agents.validator.run_sandboxed_subprocess", return_value={"status": "SUCCESS", "stdout": "1 passed", "stderr": ""}
        ):
            result = asyncio.run(agent_validator(state))["validation_results"][-1]
        self.assertTrue(result["passed"])
        self.assertEqual([record["command"] for record in result["dependency_evidence"]], [uv["command"], npm["command"]])
        self.assertIn("no new resolver/install executed", result["logs"])
        self.assertIn("locked npm installation", result["logs"])
