"""Regression tests for real remediation behavior, not only syntax or test scores."""
import shutil
import subprocess
import unittest

from tools.contract_repairs import (native_echo_patch, js_contract_patch, python_percentage_adjustment_patch, introduces_destructive_dom_clear,
                                    introduces_scanner_suppression)
from tools.finding_verification import scan_cleared_issues
from tools.pipeline_outcome import invalidated_security_evidence


def apply(source, patch):
    assert patch
    old, new = patch.split("<<<SEARCH>>>\n", 1)[1].split("\n<<<REPLACE>>>\n")
    return source.replace(old, new.removesuffix("\n<<<END>>>"), 1)


class ContractRepairs(unittest.TestCase):
    def test_shell_repair_preserves_captured_literal_output_without_spawn(self):
        source = 'import subprocess\n\ndef label(value):\n    return subprocess.run("echo " + value, shell=True, capture_output=True, text=True)\n'
        finding = {"file": "module.py", "tool": "bandit", "rule": "B602", "line": 4, "symbol": "label"}
        for candidate in (source, source.replace('"echo " + value, shell=True', '["echo", value], shell=False')):
            repaired = apply(candidate, native_echo_patch(candidate, finding))
            local = {}
            exec(compile(repaired, "module.py", "exec"), local)
            from unittest.mock import patch
            with patch("subprocess.run", side_effect=AssertionError("must not start a subprocess")):
                # Literal-label contract, intentionally not shell expansion,
                # echo option interpretation, or shell word splitting.
                for value in ("ordinary", "", "a & b", "-n", "  spaced  ", "a\nb", "café", "$HOME", "*", "'quoted'"):
                    with self.subTest(value=value, candidate=candidate):
                        result = local["label"](value)
                        self.assertIsInstance(result, subprocess.CompletedProcess)
                        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, value + "\n", ""))
                        expected_args = "echo " + value if "shell=True" in candidate else ["echo", value]
                        self.assertEqual(result.args, expected_args)
                        self.assertIsNone(result.check_returncode())

    def test_native_echo_abstains_for_other_commands_and_shadowing(self):
        snippet = 'import subprocess\ndef label(value):\n    return subprocess.run("echo " + value, shell=True, capture_output=True, text=True)\n'
        finding = {"file": "module.py", "rule": "B602", "line": 3}
        self.assertIsNone(native_echo_patch(snippet.replace("echo ", "date "), finding))
        self.assertIsNone(native_echo_patch(snippet.replace("label(value)", "label(value, subprocess)"), finding))
        self.assertIsNone(native_echo_patch(snippet.replace("text=True", "text=False"), finding))

    def test_percentage_adjustment_preserves_rounding_and_numeric_protocol(self):
        from decimal import Decimal
        from fractions import Fraction
        src = 'def net(amount, percentage):\n    return round(amount - percentage, 2)\n'
        evidence = {"suite": "Python", "file": "prices.py", "symbol": "net", "tests": [
            {"source": "def test_percentage(self):\n    self.assertEqual(net(250, 10), 225)"}]}
        finding = {"file": "prices.py", "symbol": "net", "tool": "pytest_baseline", "test_evidence": evidence}
        repaired = apply(src, python_percentage_adjustment_patch(src, finding))
        namespace = {}
        exec(compile(repaired, "prices.py", "exec"), namespace)
        net = namespace["net"]
        self.assertEqual(net(250, 10), 225)
        self.assertEqual(net(100, -10), 110)
        self.assertEqual(net(100, 125), -25)
        self.assertEqual(net(Decimal("250.10"), Decimal("10")), Decimal("225.09"))
        self.assertEqual(net(Fraction(250), Fraction(10)), Fraction(225))
        self.assertIn("round(amount - (amount * percentage / 100), 2)", repaired)
        self.assertIsNone(python_percentage_adjustment_patch(src, {**finding, "tool": "llm"}))
        self.assertIsNone(python_percentage_adjustment_patch(src, {**finding, "file": "other.py"}))
        self.assertIsNone(python_percentage_adjustment_patch(src.replace("percentage", "delta"), finding))
        self.assertIsNone(python_percentage_adjustment_patch(src.replace("amount - percentage", "amount * percentage"), finding))
        for test in ("def test_wrong(self):\n    self.assertEqual(net(250, 10), 240)",
                     "def test_not_distinguishing(self):\n    self.assertEqual(net(100, 10), 90)",
                     "def test_ambiguous(self):\n    self.assertEqual(net(250, 10), 111)"):
            self.assertIsNone(python_percentage_adjustment_patch(src, {**finding, "test_evidence": {**evidence, "tests": [{"source": test}]}}))
        conflicting = {**evidence, "tests": [*evidence["tests"], {"source": "def test_wrong():\n    assert net(250, 10) == 240"}]}
        self.assertIsNone(python_percentage_adjustment_patch(src, {**finding, "test_evidence": conflicting}))

    def test_text_rendering_and_precision_repairs(self):
        for src, symbol, test_src, expected in [
            ("export function write(node, label) {\n  node.innerHTML = label;\n}", "write",
             "assert.equal(node.textContent, label); assert.equal(node.innerHTML, '');", "node.textContent = label;"),
            ("export function amount(price, percentage) {\n  return price * percentage;\n}", "amount",
             'test("rate is a percentage", ...)', "return price * (percentage / 100);"),
        ]:
            evidence = {"symbol": symbol, "suite": "Node.js (package.json)", "tests": [{"source": test_src}]}
            repaired = apply(src, js_contract_patch(src, {"test_evidence": evidence}))
            self.assertIn(expected, repaired)
            self.assertIsNone(js_contract_patch(src, {}))
            if symbol == "write":
                bad = repaired.replace(expected, expected + '\n  node.innerHTML = "";')
                self.assertTrue(introduces_destructive_dom_clear("a.js", src, bad))
                self.assertFalse(introduces_destructive_dom_clear("a.js", bad, bad))

    @unittest.skipUnless(shutil.which("node"), "Node is required to execute JS regression")
    def test_arithmetic_parser_preserves_operator_precedence_and_rejects_invalid_tokens(self):
        source = "// Only arithmetic expressions are supported.\nfunction calculate(input) {\n  return eval(input);\n}"
        evidence = {"symbol": "calculate", "suite": "Node.js (package.json)",
                    "tests": [{"source": 'test("calculator rejects calls", () => assert.throws(() => calculate("Math.max(1, 2)")));'}]}
        repaired = apply(source, js_contract_patch(source, {"test_evidence": evidence}))
        script = repaired + """
const assert = require("node:assert/strict");
for (const [expression, expected] of [["2+3*4", 14], ["-2+3", 1], ["2*-3", -6],
  ["(2+3)*4", 20], ["2**3**2", 512], ["2**-2", 0.25], ["(-2)**2", 4], [".5+1e-1", 0.6]]) {
  assert.equal(calculate(expression), expected);
}
for (const expression of ["1+", "1. .", "2(3)", "3 4", "1++2", "-2**2", "Math.max(1, 2)", "", "()"]) {
  assert.throws(() => calculate(expression), SyntaxError);
}
"""
        subprocess.run(["node", "-e", script], check=True, timeout=15, capture_output=True, text=True)

    def test_suppression_guard(self):
        old = "value = 1 # nosec"
        self.assertFalse(introduces_scanner_suppression(old, old))
        self.assertTrue(introduces_scanner_suppression(old, old + "\n# nosec B602"))
        self.assertTrue(introduces_scanner_suppression("", "// eslint-disable-next-line no-eval"))

    def test_scan_clearance_is_per_finding_and_requires_covered_records(self):
        original = {"file": "a.py", "tool": "bandit", "rule": "B602", "line": 4,
                    "related_findings": [{"file": "a.py", "tool": "semgrep", "rule": "python-shell-command", "line": 4}]}
        manual = {"file": "a.py", "tool": "bandit", "rule": "B324", "line": 6}
        state = {"validation_results": [{"passed": True, "tests_executed": True}],
                 "repair_plan": [{"issue_id": 1}, {"issue_id": 2}],
                 "patches": [{"patch_id": i, "file": "a.py", "applied": True} for i in (1, 2)],
                 "investigated_issues": [{"id": 1, "original_finding": original},
                                         {"id": 2, "original_finding": manual, "remediation_mode": "manual_review"}]}
        coverage = {"bandit": ["a.py"], "semgrep": ["a.py"]}
        self.assertEqual(scan_cleared_issues(state, [manual], coverage), [1])
        self.assertEqual(scan_cleared_issues(state, [], {"bandit": ["a.py"]}), [])
        self.assertEqual(scan_cleared_issues(state, [{**original, "line": 99}], coverage), [])
        self.assertEqual(scan_cleared_issues(state, [{**manual, "rule": "B607"}], coverage), [])
        self.assertEqual(scan_cleared_issues({**state, "scanners_failed": True}, [], coverage), [])
        self.assertEqual(invalidated_security_evidence()["scan_cleared_issue_ids"], [])

    def test_dependency_requires_exact_clean_audited_pin(self):
        finding = {"file": "requirements.txt", "cve": "example", "package": "pkg", "ecosystem": "PyPI",
                   "current_version": "1.0", "recommended_version": "1.1"}
        state = {"validation_results": [{"passed": True, "tests_executed": True}],
                 "repair_plan": [{"issue_id": 1}], "patches": [{"patch_id": 1, "file": finding["file"], "applied": True}],
                 "investigated_issues": [{"id": 1, "original_finding": finding}]}
        self.assertEqual(scan_cleared_issues(state, [], {}), [])
        self.assertEqual(scan_cleared_issues(state, [], {}, [("requirements.txt", "PyPI", "pkg", "1.1")]), [1])
        self.assertEqual(scan_cleared_issues(state, [finding], {}, [("requirements.txt", "PyPI", "pkg", "1.1")]), [])


if __name__ == "__main__":
    unittest.main()
