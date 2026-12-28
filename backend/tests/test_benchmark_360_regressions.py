"""Regression cases from the first 360-degree benchmark (PR #26)."""
import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from agents.dependency_analyzer import agent_dependency_analyzer
from agents.validator import agent_validator
from tools.credential_evidence import literal_credential_file_path
from tools.test_evidence import collect_baseline_evidence, suite_failure_targets


TS_LOG = "frontend/types.ts(2,3): error TS2322: Type 'string' is not assignable to type 'number'."


class Benchmark360Regressions(unittest.TestCase):
    def test_build_failure_preserves_independent_suites_and_stdout(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "package.json").write_text('{"scripts":{"build":"tsc --noEmit","test":"node --test"},"devDependencies":{"typescript":"5.8.3"}}')
            (root / "tsconfig.json").write_text("{}")
            (root / "frontend").mkdir()
            (root / "frontend/types.ts").write_text('export function reportId(): number {\n  return "wrong";\n}\n')
            (root / "app.py").write_text("value = 1\n")
            (root / "test_app.py").write_text("def test_app(): assert True\n")
            calls = []
            def run(cmd, **kwargs):
                calls.append(cmd)
                if cmd == ["npm", "run", "build"]:
                    return {"status": "FAILED", "stdout": TS_LOG, "stderr": ""}
                return {"status": "SUCCESS", "stdout": "", "stderr": ""}
            with patch("tools.project_dependencies.prepare_python_dependencies", return_value={"status":"ready"}), \
                 patch("tools.node_dependencies.prepare_node_dependencies", return_value={"status":"ready"}), \
                 patch("agents.validator.run_sandboxed_subprocess", side_effect=run):
                result = asyncio.run(agent_validator({"repo_local_path": temp, "patches": [
                    {"patch_id": 1, "file": "app.py", "applied": True}]}))
            latest = result["validation_results"][-1]
            self.assertTrue(latest["build_failed"])
            self.assertFalse(latest["passed"])
            self.assertIn(TS_LOG, latest["logs"])
            self.assertIn(["npm", "test"], calls)
            self.assertTrue(any("pytest" in cmd for cmd in calls))
            self.assertEqual({s["name"]: s["status"] for s in latest["test_suites"]},
                             {"TypeScript build (package.json)": "FAILED", "Python": "SUCCESS", "Node.js (package.json)": "SUCCESS"})

    def test_compiler_diagnostic_targets_implementation_not_oracle(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "frontend").mkdir()
            (root / "frontend/types.ts").write_text('export function reportId(): number {\n  return "wrong";\n}\n')
            (root / "frontend/types.test.ts").write_text('function fake() {\n  return "wrong";\n}\n')
            (root / "package.json").write_text('{"scripts":{"build":"tsc --noEmit"},"devDependencies":{"typescript":"5.8.3"}}')
            (root / "tsconfig.json").write_text("{}")
            result = suite_failure_targets(temp, TS_LOG + "\n" + TS_LOG.replace("types.ts", "types.test.ts") + "\n" + TS_LOG.replace("frontend/", "../"), "TypeScript build (package.json)")
            self.assertEqual([(t["file"], t["symbol"]) for t in result], [("frontend/types.ts", "reportId")])
            with patch("tools.node_dependencies.prepare_node_dependencies", return_value={"status":"ready"}), \
                 patch("tools.sandbox_runner.run_sandboxed_subprocess", return_value={"status":"FAILED","stdout":TS_LOG,"stderr":""}) as runner:
                baseline = collect_baseline_evidence(temp, [], [])
            self.assertTrue(runner.call_args.kwargs["read_only_repo"])
            self.assertEqual(baseline["static_findings"][0]["tool"], "typescript_build_baseline")
            self.assertEqual(baseline["static_findings"][0]["file"], "frontend/types.ts")

    def test_nested_dependency_paths_preserved(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ("maven", "gradle", "go", "rust"):
                (root / name).mkdir()
            (root / "maven/pom.xml").write_text("<project><dependencies><dependency><groupId>example</groupId><artifactId>widget</artifactId><version>1.0.0</version></dependency></dependencies></project>")
            (root / "gradle/build.gradle").write_text("dependencies { implementation 'example:other:1.0.0' }")
            (root / "go/go.mod").write_text("module example.invalid/test\nrequire example.invalid/widget v1.0.0\n")
            (root / "rust/Cargo.toml").write_text('[dependencies]\nexample-widget="1.0.0"\n')
            async def osv(packages):
                return {p["name"]: [{"id": "TEST-vulnerability"}] for p in packages}
            response = type("Response", (), {"status_code":404})()
            with patch("httpx.AsyncClient.get", new=AsyncMock(return_value=response)), \
                 patch("tools.osv_client.batch_query_osv", side_effect=osv), \
                 patch("tools.osv_client.fetch_vuln_details", new=AsyncMock(return_value={})):
                result = asyncio.run(agent_dependency_analyzer({"repo_local_path":temp}))
            self.assertEqual({x["file"] for x in result["dependency_findings"]},
                             {"maven/pom.xml", "gradle/build.gradle", "go/go.mod", "rust/Cargo.toml"})

    def test_pathlib_credential_file_control_and_ambiguous_uses(self):
        source = 'from pathlib import Path\ndef check():\n    password_file = "local-demo-password.txt"\n    return Path(password_file).is_file()\n'
        self.assertTrue(literal_credential_file_path(source, 3))
        self.assertFalse(literal_credential_file_path(source.replace("return Path(password_file).is_file()", "return (Path(password_file).is_file(), password_file)"), 3))
        self.assertFalse(literal_credential_file_path(source.replace("def check():", "def check(Path):"), 3))
        self.assertFalse(literal_credential_file_path(source.replace("from pathlib import Path", "from custom import Path"), 3))


if __name__ == "__main__":
    unittest.main()
