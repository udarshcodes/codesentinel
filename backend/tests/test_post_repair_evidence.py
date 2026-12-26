"""Regression checks for bounded arithmetic and positive post-repair evidence."""
import json
from pathlib import Path
import tempfile
import unittest

from tools.contract_repairs import python_arithmetic_patch
from tools.finding_verification import deferred_cycle_issues, scan_cleared_issues
from tools.go_scan_evidence import vetted_go_files
from tools.pipeline_outcome import invalidated_security_evidence, pipeline_outcome


class PostRepairEvidence(unittest.TestCase):
    def test_python_arithmetic_contract(self):
        source = '''def calculate(expression):
    """Evaluate arithmetic only; calls are not supported."""
    return eval(expression)
'''
        finding = {"tool": "bandit", "rule": "B307", "file": "formula.py", "line": 3}
        patch = python_arithmetic_patch(source, finding)
        self.assertIsNotNone(patch)
        old, new = patch.split("<<<SEARCH>>>\n", 1)[1].split("\n<<<REPLACE>>>\n")
        repaired = source.replace(old, new.removesuffix("\n<<<END>>>"))
        scope = {}
        exec(compile(repaired, "formula.py", "exec"), scope)
        calc = scope["calculate"]
        for formula, result in [("2 + 3 * 4", 14), (" 2 + 3\t", 5), ("-2**2", -4), ("2**-2", .25),
                                ("8//3", 2), ("7%3", 1), ("0**0", 1), ("2**3**2", 512)]:
            self.assertEqual(calc(formula), result)
        for formula in ("True", "len([1])", "1j", "1e999", "(-1)**0.5", "2**99999999",
                        "(2**1024)**1024", "9"*2000, "1+"*150+"1", "("*1100+"1"+")"*1100,
                        "1 +", "", None):
            with self.subTest(formula=str(formula)[:60]), self.assertRaises(ValueError):
                calc(formula)
        self.assertIsNone(python_arithmetic_patch(source.replace("arithmetic only", "arbitrary Python"), finding))
        self.assertIsNone(python_arithmetic_patch(source.replace("expression", "isinstance"), finding))
        self.assertIsNone(python_arithmetic_patch("eval = custom\n" + source, {**finding, "line": 4}))

    def test_go_coverage_compiled_files_only(self):
        with tempfile.TemporaryDirectory() as repo:
            module = Path(repo, "nested")
            module.mkdir()
            for file in ("report.go", "ignored.go", "report_test.go"):
                (module / file).write_text("package example\n")
            success = {"status": "SUCCESS", "returncode": 0, "stdout": "", "stderr": ""}
            package = {"Dir": "/sandbox/repo", "GoFiles": ["report.go"],
                       "IgnoredGoFiles": ["ignored.go"], "TestGoFiles": ["report_test.go"]}
            listing = {**success, "stdout": json.dumps(package)}
            self.assertEqual(vetted_go_files(repo, str(module), success, listing), {"nested/report.go"})
            self.assertEqual(vetted_go_files(repo, str(module), success, {**listing, "stdout_truncated": True}), set())
            self.assertEqual(vetted_go_files(repo, str(module), success, {**listing, "stdout": listing["stdout"]+"{"}), set())
            self.assertEqual(vetted_go_files(repo, str(module), success, {**listing, "stdout": json.dumps({**package, "Error": {"Err": "bad"}})}), set())
            self.assertEqual(vetted_go_files(repo, str(module), {**success, "status": "FAILED"}, listing), set())
            self.assertEqual(vetted_go_files(repo, str(module), success, {**listing, "stdout": json.dumps({**package, "GoFiles": ["../report.go"]})}), set())
            state = {"validation_results": [{"passed": True, "tests_executed": True}],
                     "repair_plan": [{"issue_id": 1}, {"issue_id": 2}],
                     "patches": [{"patch_id": i, "file": f"nested/{file}", "applied": True}
                                 for i, file in [(1, "report.go"), (2, "ignored.go")]],
                     "investigated_issues": [{"id": i, "original_finding": {"tool": "go_vet", "file": f"nested/{file}"}}
                                             for i, file in [(1, "report.go"), (2, "ignored.go")]]}
            self.assertEqual(scan_cleared_issues(state, [], {"go_vet": vetted_go_files(repo, str(module), success, listing)}), [1])
            self.assertEqual(scan_cleared_issues(state, [{"tool": "go_vet", "file": "nested/report.go"}],
                                                 {"go_vet": ["nested/report.go"]}), [])

    def test_deferred_cycle_is_not_resolved(self):
        original = {"tool": "circular_dep_checker", "file": "a.py",
                    "issue": "Circular dependency detected: a.py → b.py → a.py. Circular imports can cause ImportError"}
        deferred = {"tool": "deferred_cycle_checker", "file": "b.py",
                    "issue": "Deferred dependency cycle: b.py → a.py → b.py. No direct eager-import cycle found; review."}
        state = {"validation_results": [{"passed": True, "tests_executed": True}],
                 "repair_plan": [{"issue_id": 1}], "patches": [{"patch_id": 1, "file": "a.py", "applied": True}],
                 "investigated_issues": [{"id": 1, "original_finding": original}],
                 "security_verified": True, "pr_url": "example"}
        self.assertEqual(deferred_cycle_issues(state, [deferred]), [1])
        self.assertEqual(deferred_cycle_issues(state, []), [])
        self.assertEqual(deferred_cycle_issues(state, [deferred, original]), [])
        self.assertEqual(deferred_cycle_issues(state, [{**deferred, "issue": deferred["issue"].replace("a.py", "c.py")}]), [])
        self.assertEqual(deferred_cycle_issues({**state, "scanners_failed": True}, [deferred]), [])
        self.assertEqual(pipeline_outcome({**state, "deferred_cycle_issue_ids": [1]}), "NEEDS_REVIEW")
        self.assertEqual(invalidated_security_evidence()["deferred_cycle_issue_ids"], [])


if __name__ == "__main__":
    unittest.main()
