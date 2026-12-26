import ast
import difflib
import tempfile
import unittest
from pathlib import Path

from tools.patch_applier import apply_patch
from tools.python_batch_evidence import batch_loading_patch, supported_batch_loop
from tools.test_evidence import collection_import_patch_ids, enrich_findings
from tools.pipeline_outcome import invalidated_security_evidence


SOURCE = """import sqlite3

def report(session):
    result = []
    for account in session.query_accounts():
        result.append((account.name, list(account.children)))
    return result
"""
TEST = """from app import report

def test_batch():
    class Account:
        def __init__(self, session, cached):
            self.name = "A"
            self.session = session
            self.cached = cached

        @property
        def children(self):
            if not self.cached:
                self.session.queries += 1
            return ["child"]

    class Session:
        def __init__(self):
            self.queries = 0

        def query_accounts(self, include_children=False):
            self.queries += 2 if include_children else 1
            return [Account(self, include_children) for _ in range(3)]

    session = Session()
    assert report(session) == [("A", ["child"])] * 3
    assert session.queries == 2
"""


class PythonRepairDependencyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = self.temp.name
        self.source_path = Path(self.repo, "app.py")
        self.source_path.write_text(SOURCE)
        Path(self.repo, "test_app.py").write_text(TEST)
        self.finding = enrich_findings(self.repo, [{
            "file": "app.py", "line": 6, "tool": "ast_perf_checker",
            "relationship_attribute": "children", "category": "performance",
        }], "FAILED test_app.py::test_batch - AssertionError")[0]

    def test_reject_undeclared_import_before_write(self):
        result = apply_patch("<<<SEARCH>>>\nimport sqlite3\n<<<REPLACE>>>\nimport sqlite3\nfrom sqlalchemy.orm import selectinload", self.repo, "app.py")
        self.assertFalse(result["success"])
        self.assertIn("sqlalchemy", result["stderr"])
        self.assertEqual(self.source_path.read_text(), SOURCE)

    def test_allow_standard_local_and_declared_imports(self):
        Path(self.repo, "helpers.py").write_text("VALUE = 1\n")
        Path(self.repo, "requirements.txt").write_text("SQLAlchemy>=2\n")
        result = apply_patch("<<<SEARCH>>>\nimport sqlite3\n<<<REPLACE>>>\nimport sqlite3\nimport pathlib\nimport helpers\nfrom sqlalchemy.orm import selectinload", self.repo, "app.py")
        self.assertTrue(result["success"], result["stderr"])

    def test_use_existing_batch_contract_and_preserve_output(self):
        repair = batch_loading_patch(SOURCE, self.finding)
        self.assertIsNotNone(repair)
        self.assertTrue(apply_patch(repair, self.repo, "app.py")["success"])
        repaired = self.source_path.read_text()
        self.assertIn(".bind(include_children=True)", repaired)
        self.assertIn("_cs_query(**_cs_options)", repaired)
        self.assertNotIn("sqlalchemy", repaired)
        tree = ast.parse(repaired)
        loop = next(n for n in ast.walk(tree) if isinstance(n, ast.For))
        self.assertIsNone(supported_batch_loop(tree, loop, "children", self.finding["test_evidence"]))
        # The compatibility path is not proof that every adapter batches.
        # Execute only the synthetic regression fixture under our control.
        scope = {}
        exec(compile(repaired, "app.py", "exec"), scope)
        exec(compile(TEST.replace("from app import report\n", ""), "test_app.py", "exec"), scope)
        scope["test_batch"]()
        class LegacySession:
            def query_accounts(self):
                from types import SimpleNamespace
                return [SimpleNamespace(name="A", children=["child"])]
        self.assertEqual(scope["report"](LegacySession()), [("A", ["child"])])
        class BrokenSession:
            def __init__(self):
                self.calls = 0
            def query_accounts(self, include_children=False):
                self.calls += 1
                raise TypeError("backend failure")
        broken = BrokenSession()
        with self.assertRaisesRegex(TypeError, "backend failure"):
            scope["report"](broken)
        self.assertEqual(broken.calls, 1)

    def test_no_batch_guess_without_query_count_contract(self):
        evidence = self.finding["test_evidence"]
        evidence["tests"][0]["source"] = evidence["tests"][0]["source"].replace("assert session.queries == 2", "assert True")
        self.assertIsNone(batch_loading_patch(SOURCE, self.finding))

    def test_collection_error_maps_only_added_import(self):
        changed = SOURCE.replace("import sqlite3", "import sqlite3\nfrom sqlalchemy.orm import selectinload")
        self.source_path.write_text(changed)
        diff = "".join(difflib.unified_diff(SOURCE.splitlines(True), changed.splitlines(True)))
        patches = [
            {"patch_id": 1, "file": "app.py", "diff": diff, "applied": True},
            {"patch_id": 2, "file": "app.py", "diff": "+    return result\n", "applied": True},
            {"patch_id": 3, "file": "other.py", "diff": diff, "applied": True},
            {"patch_id": 4, "file": "app.py", "diff": diff, "applied": False},
        ]
        logs = "test_app.py:1: in <module>\napp.py:2: in <module>\n    from sqlalchemy.orm import selectinload\nE   ModuleNotFoundError: No module named 'sqlalchemy'\n"
        self.assertEqual(collection_import_patch_ids(self.repo, logs, patches), [1])
        self.assertEqual(collection_import_patch_ids(self.repo, logs, patches[1:]), [])
        self.source_path.write_text(SOURCE)
        self.assertEqual(collection_import_patch_ids(self.repo, logs, patches), [])

    def test_invalidated_security_evidence_clears_stale_diagnostics(self):
        previous = {"security_verified": True, "security_retry_context": [{"issue": "old finding"}],
                    "security_retry_count": 2, "security_retry_issue_ids": [1]}
        current = {**previous, **invalidated_security_evidence()}
        self.assertFalse(current["security_verified"])
        self.assertTrue(current["security_verification_pending"])
        self.assertEqual(current["security_retry_context"], [])
        self.assertEqual(current["security_retry_issue_ids"], [])
        self.assertEqual(current["security_retry_count"], 2)


class PipelineDependencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_codegen_uses_test_contract_and_invalidates_prior_scan(self):
        from unittest.mock import AsyncMock, patch
        from agents.code_generator import agent_code_generator

        with tempfile.TemporaryDirectory() as repo:
            app = Path(repo, "app.py")
            app.write_text(SOURCE)
            Path(repo, "test_app.py").write_text(TEST)
            finding = enrich_findings(repo, [{
                "file": "app.py", "line": 6, "tool": "ast_perf_checker",
                "relationship_attribute": "children", "category": "performance",
            }], "FAILED test_app.py::test_batch - AssertionError")[0]
            state = {"repo_local_path": repo, "repair_plan": [{"issue_id": 1}],
                     "investigated_issues": [{"id": 1, "affected_files": ["app.py"], "original_finding": finding}],
                     "security_retry_context": [{"issue": "Old scan"}], "security_retry_issue_ids": [1],
                     "security_retry_count": 1}
            with patch("agents.code_generator.GROQ_API_KEYS", ["test"]), patch(
                    "agents.code_generator.invoke_llm", new=AsyncMock(side_effect=AssertionError("No model required"))) as llm:
                result = await agent_code_generator(state)
            llm.assert_not_awaited()
            self.assertTrue(result["patches"][0]["applied"])
            self.assertIn(".bind(include_children=True)", app.read_text())
            self.assertTrue(result["security_verification_pending"])
            self.assertEqual(result["security_retry_context"], [])

    async def test_validator_targets_import_introducing_repair_and_clears_old_scan(self):
        from unittest.mock import patch
        from agents.validator import agent_validator

        with tempfile.TemporaryDirectory() as repo:
            changed = SOURCE.replace("import sqlite3", "import sqlite3\nfrom sqlalchemy.orm import selectinload")
            Path(repo, "app.py").write_text(changed)
            Path(repo, "test_app.py").write_text(TEST)
            diff = "".join(difflib.unified_diff(SOURCE.splitlines(True), changed.splitlines(True)))
            def run(cmd, **kwargs):
                if "pytest" in cmd:
                    return {"status": "FAILED", "stdout": "app.py:2: in <module>\nE   ModuleNotFoundError: No module named 'sqlalchemy'\n", "stderr": ""}
                return {"status": "SUCCESS", "stdout": "", "stderr": ""}
            state = {"repo_local_path": repo, "patches": [
                {"patch_id": 5, "file": "app.py", "diff": diff, "applied": True},
                {"patch_id": 6, "file": "app.py", "diff": "+    return result\n", "applied": True}],
                "security_verified": True, "security_retry_context": [{"issue": "Stale vulnerability"}]}
            with patch("tools.project_dependencies.prepare_python_dependencies", return_value={"status": "ready"}), patch(
                    "agents.validator.run_sandboxed_subprocess", side_effect=run):
                result = await agent_validator(state)
            self.assertEqual(result["validation_results"][-1]["failed_issue_ids"], [5])
            self.assertFalse(result["security_verified"])
            self.assertTrue(result["security_verification_pending"])
            self.assertEqual(result["security_retry_context"], [])
