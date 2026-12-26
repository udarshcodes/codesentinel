"""Unused declaration warnings from multiple scanners are corroborating evidence."""
import unittest

from tools.finding_identity import _finding_identity, _group_findings
from tools.pipeline_outcome import requires_manual_review


def heuristic(path, symbol, line=7):
    return {"file": path, "line": line, "tool": "dead_code_detector",
            "category": "quality", "severity": "LOW",
            "issue": f"Function '{symbol}' appears to be unused (dead code). Consider removing it."}


def eslint(path, symbol, line=7):
    return {"file": path, "line": line, "tool": "eslint", "rule": "no-unused-vars",
            "category": "quality", "severity": "MEDIUM",
            "issue": f"'{symbol}' is defined but never used."}


def clippy(path, symbol, line=7):
    return {"file": path, "line": line, "tool": "cargo_clippy", "rule": "dead_code",
            "category": "quality", "severity": "MEDIUM",
            "issue": f"function `{symbol}` is never used"}


class UnusedEvidenceGrouping(unittest.TestCase):
    def test_both_languages_preserve_native_and_heuristic_evidence(self):
        findings = [
            heuristic("app.js", "oldLabel"), eslint("app.js", "oldLabel"),
            clippy("lib.rs", "unused"), heuristic("lib.rs", "unused"),
        ]
        primary, duplicates = _group_findings(findings)
        self.assertEqual(set(primary), {1, 2})
        self.assertEqual(set(duplicates), {0, 3})
        self.assertEqual(primary[1]["related_findings"], [findings[0]])
        self.assertEqual(primary[2]["related_findings"], [findings[3]])
        self.assertEqual(primary[1]["severity"], "MEDIUM")
        self.assertEqual(primary[2]["severity"], "MEDIUM")
        self.assertEqual(primary[1]["remediation_mode"], "manual_review")
        self.assertEqual(primary[2]["remediation_mode"], "manual_review")
        self.assertEqual(duplicates[0]["duplicate_of"], 1)
        self.assertEqual(duplicates[3]["duplicate_of"], 2)
        # New grouping is advisory evidence, never a security clearance identity.
        self.assertIsNone(_finding_identity(primary[1]))
        self.assertIsNone(_finding_identity(primary[2]))

    def test_distinct_names_paths_rules_locations_and_test_contracts_stay_separate(self):
        base = heuristic("app.js", "oldLabel")
        candidates = [
            eslint("app.js", "parameter"),
            eslint("file.js", "oldLabel"),
            eslint("app.js", "oldLabel", line=8),
            {**eslint("app.js", "oldLabel"), "rule": "no-undef"},
            {**eslint("app.js", "oldLabel"), "issue": "'oldLabel' is assigned a value but never used."},
            {**eslint("app.js", "oldLabel"), "test_evidence": {"symbol": "oldLabel"}},
            {**eslint("app.js", "oldLabel"), "category": "security"},
            clippy("app.js", "oldLabel"),
        ]
        for candidate in candidates:
            with self.subTest(candidate=candidate):
                primary, duplicates = _group_findings([base, candidate])
                self.assertEqual(set(primary), {0, 1})
                self.assertEqual(duplicates, {})
        rust = heuristic("lib.rs", "unused")
        for candidate in [
            {**clippy("lib.rs", "unused"), "issue": "struct `unused` is never constructed"},
            clippy("lib.rs", "other"),
        ]:
            self.assertEqual(set(_group_findings([rust, candidate])[0]), {0, 1})

    def test_ambiguous_same_line_declarations_are_not_grouped(self):
        native = eslint("app.js", "oldLabel")
        findings = [heuristic("app.js", "oldLabel"), native, dict(native)]
        primary, duplicates = _group_findings(findings)
        self.assertEqual(set(primary), {0, 1, 2})
        self.assertEqual(duplicates, {})
        self.assertEqual(set(_group_findings([native, dict(native)])[0]), {0, 1})

    def test_high_severity_native_warning_not_downgraded(self):
        native = {**eslint("app.js", "oldLabel"), "severity": "HIGH"}
        primary, _ = _group_findings([heuristic("app.js", "oldLabel"), native])
        self.assertEqual(primary[1]["severity"], "HIGH")
        self.assertTrue(requires_manual_review({"original_finding": primary[1],
                                               "remediation_mode": "manual_review"}))


if __name__ == "__main__":
    unittest.main()
