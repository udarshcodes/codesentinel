"""Regressions for omitted projects and false-green test runner outcomes."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.test_evidence import collect_baseline_evidence, node_manifest_paths
from tools.test_suite_status import classify_test_suite_status
from tools.pipeline_outcome import pipeline_outcome


class RunnerCoverage(unittest.TestCase):
    def test_skipped_only_summaries_are_not_success(self):
        cases = [
            ("Python", "3 skipped in 0.02s"),
            ("Python", "2 xfailed in 0.25s"),
            ("Node.js (package.json)", "# tests 3\n# pass 0\n# fail 0\n# skipped 3"),
            ("Node.js (package.json)", "ℹ tests 2\nℹ pass 0\nℹ fail 0\nℹ todo 2"),
            ("Node.js (package.json)", "Tests: 4 skipped, 4 total"),
            ("Node.js (package.json)", "Tests  3 skipped (3)"),
            ("Rust", "test result: ok. 0 passed; 0 failed; 4 ignored; 0 measured;"),
        ]
        for label, output in cases:
            with self.subTest(label=label, output=output):
                self.assertEqual(classify_test_suite_status(label, {"status": "SUCCESS", "stdout": output}), "SKIPPED")

    def test_passes_with_some_skips_and_failures_with_masked_exit(self):
        cases = [
            ("Python", "1 skipped, 2 passed in 0.05s", "SUCCESS"),
            ("Python", "2 failed, 1 passed in 0.15s", "FAILED"),
            ("Node.js (package.json)", "# tests 3\n# pass 2\n# fail 0\n# skipped 1", "SUCCESS"),
            ("Node.js (package.json)", "# tests 3\n# pass 2\n# fail 1", "FAILED"),
            ("Node.js (package.json)", "Tests: 1 failed, 2 passed, 3 total", "FAILED"),
            ("Rust", "test result: ok. 2 passed; 0 failed; 1 ignored;", "SUCCESS"),
            ("Go", "ok sample/test 0.1s [no tests to run]", "NO_TESTS"),
            ("Go", "ok sample/test 0.1s [no tests to run]\nok sample/work 0.2s", "SUCCESS"),
        ]
        for label, output, expected in cases:
            with self.subTest(output=output):
                self.assertEqual(classify_test_suite_status(label, {"status": "SUCCESS", "stdout": output}), expected)

    def test_nested_manifest_discovery_does_not_enter_generated_or_fixture_trees(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("apps/service", "frontend", "node_modules/pkg", "vendor/pkg", "tests/fixtures/pkg", ".cache/pkg", "packages/shared"):
                folder = root / name
                folder.mkdir(parents=True)
                (folder / "package.json").write_text('{"scripts":{"test":"node --test"}}')
            (root / "package.json").write_text("{}")
            (root / "linked").symlink_to(root / "apps/service", target_is_directory=True)
            self.assertEqual(node_manifest_paths(directory),
                             ["frontend/package.json", "package.json", "apps/service/package.json", "packages/shared/package.json"])

    def test_nested_node_baseline_failure_maps_a_repository_relative_symbol(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "apps/service"
            project.mkdir(parents=True)
            (project / "package.json").write_text('{"scripts":{"test":"node --test"}}')
            (project / "math.js").write_text("export function total(x) { return x - 1; }\n")
            (project / "math.test.js").write_text('import {total} from "./math.js";\n'
                                                  'test("total", () => assert.equal(total(1), 1));\n')
            log = "not ok 1 - total\n  ---\n  location: '/sandbox/repo/math.test.js:2:1'\n  ...\n"
            with patch("tools.node_dependencies.prepare_node_dependencies", return_value={"status": "ready"}), patch(
                    "tools.sandbox_runner.run_sandboxed_subprocess", return_value={"status": "FAILED", "stdout": log}) as run:
                result = collect_baseline_evidence(directory, [], [])
            self.assertEqual(run.call_args.kwargs["cwd"], str(project))
            self.assertTrue(run.call_args.kwargs["read_only_repo"])
            self.assertEqual(result["baseline_test_suites"], [{"name": "Node.js (apps/service/package.json)", "status": "FAILED"}])
            self.assertEqual(result["static_findings"][0]["file"], "apps/service/math.js")

    def test_baseline_skipped_is_review_without_patches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "test_app.py").write_text("def test_app(): pass\n")
            with patch("tools.project_dependencies.prepare_python_dependencies", return_value={"status": "ready"}), patch(
                    "tools.sandbox_runner.run_sandboxed_subprocess", return_value={"status": "SUCCESS", "stdout": "1 skipped in 0.02s"}):
                state = collect_baseline_evidence(directory, [], [])
            self.assertEqual(state["baseline_test_status"], "SKIPPED")
            self.assertEqual(state["baseline_test_suites"], [{"name": "Python", "status": "SKIPPED"}])
            self.assertEqual(pipeline_outcome(state), "NEEDS_REVIEW")


class FinalCoverage(unittest.IsolatedAsyncioTestCase):
    async def test_nested_node_project_runs_even_when_unrelated_python_patch_passes(self):
        from agents.validator import agent_validator
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            nested = root / "apps/service"
            nested.mkdir(parents=True)
            (nested / "package.json").write_text('{"scripts":{"test":"node --test","build":"node build.js"}}')
            (root / "test_app.py").write_text("def test_app(): pass\n")
            (root / "app.py").write_text("x = 1\n")
            calls = []
            def run(command, **kwargs):
                calls.append((command, kwargs["cwd"]))
                if command == ["npm", "test"]:
                    return {"status": "FAILED", "stdout": "# tests 1\n# pass 0\n# fail 1", "stderr": ""}
                return {"status": "SUCCESS", "stdout": "1 passed in 0.01s", "stderr": ""}
            with patch("agents.validator.run_sandboxed_subprocess", side_effect=run), patch(
                    "tools.project_dependencies.prepare_python_dependencies", return_value={"status": "ready"}), patch(
                    "tools.node_dependencies.prepare_node_dependencies", return_value={"status": "ready"}):
                result = await agent_validator({"repo_local_path": directory, "patches": [{"file": "app.py", "applied": True}]})
            latest = result["validation_results"][-1]
            self.assertIn((["npm", "run", "build"], str(nested)), calls)
            self.assertIn((["npm", "test"], str(nested)), calls)
            self.assertFalse(latest["passed"])
            self.assertFalse(latest["workspace_validated"])
            self.assertEqual(latest["test_suites"][-1]["name"], "Node.js (apps/service/package.json)")

    async def test_prior_test_contract_cannot_disappear_or_become_empty(self):
        from agents.validator import agent_validator
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "app.py").write_text("x = 1\n")
            (root / "test_app.py").write_text("def test_app(): pass\n")
            label = "Node.js (package.json)"
            baseline = [{"name": "Python", "status": "SUCCESS"}, {"name": label, "status": "FAILED"}]
            for mode in ("missing", "empty", "skipped", "passing"):
                with self.subTest(mode=mode):
                    (root / "package.json").write_text(json.dumps({"scripts": {} if mode == "missing" else {"test": "node --test"}}))
                    def run(command, **kwargs):
                        if command == ["npm", "test"]:
                            logs = {"empty": "# tests 0\n# pass 0", "skipped": "# tests 1\n# pass 0\n# skipped 1", "passing": "# tests 1\n# pass 1"}
                            return {"status": "SUCCESS", "stdout": logs[mode], "stderr": ""}
                        return {"status": "SUCCESS", "stdout": "1 passed in 0.01s", "stderr": ""}
                    with patch("agents.validator.run_sandboxed_subprocess", side_effect=run), patch(
                            "tools.project_dependencies.prepare_python_dependencies", return_value={"status": "ready"}), patch(
                            "tools.node_dependencies.prepare_node_dependencies", return_value={"status": "ready"}):
                        result = await agent_validator({"repo_local_path": directory, "baseline_test_suites": baseline,
                                                        "patches": [{"file": "app.py", "applied": True}]})
                    latest = result["validation_results"][-1]
                    self.assertEqual(latest["passed"], mode == "passing")
                    self.assertEqual(latest["workspace_validated"], mode == "passing")
                    self.assertEqual(latest["tests_executed"], mode == "passing")
                    self.assertEqual(latest["suite_failed"], mode != "passing")
                    if mode in ("missing", "empty"):
                        self.assertIn("previously discovered test contract", latest["logs"])
