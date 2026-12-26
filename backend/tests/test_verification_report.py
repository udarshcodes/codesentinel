import unittest

from tools.verification_report import describe_post_repair_reviews, describe_rejected_attempts


class VerificationReportTests(unittest.TestCase):
    def test_reports_deferred_cycle_even_without_security_residuals(self):
        report = describe_post_repair_reviews({
            "deferred_cycle_issue_ids": [0, "0"],
            "investigated_issues": [{"id": 0, "original_finding": {
                "file": "pkg/a.py", "line": 1, "issue": "Circular import a -> b -> a"}}],
        })
        self.assertIn("Deferred dependency cycles (1)", report)
        self.assertIn("Circular import a -> b -> a (pkg/a.py:1)", report)
        self.assertNotIn("Post-repair verification diagnostics", report)

    def test_counts_unique_fallback_findings_preserving_each_diagnostic(self):
        state = {"security_retry_context": [
            {"kind": "compatibility_fallback", "issue_id": 0, "file": "app.js", "line": 5, "issue": "Legacy lookup"},
            {"kind": "compatibility_fallback", "issue_id": "0", "file": "app.js", "line": 9, "issue": "Missing row"},
            {"kind": "compatibility_fallback", "issue_id": 1, "file": "app.py", "line": 2, "issue": "Legacy Python adapter"},
            {"kind": "scanner_failure", "issue": "Scanner unavailable"},
        ]}
        report = describe_post_repair_reviews(state)
        self.assertIn("2 finding(s), 3 diagnostic site(s)", report)
        self.assertIn("app.js:5", report)
        self.assertIn("app.js:9", report)
        self.assertIn("app.py:2", report)
        self.assertIn("Coverage incomplete", report)

    def test_excludes_stale_evidence(self):
        self.assertEqual(describe_post_repair_reviews({
            "security_verification_pending": True,
            "deferred_cycle_issue_ids": [1],
            "security_retry_context": [{"issue": "stale residual"}],
        }), "")
        self.assertNotIn("Deferred dependency cycles", describe_post_repair_reviews({
            "deferred_cycle_issue_ids": [1], "security_infrastructure_error": True,
            "security_retry_context": [{"kind": "scanner_failure", "issue": "Scan unavailable"}],
        }))

    def test_rejected_attempt_history_distinguishes_later_application_and_redacts_source(self):
        state = [
            {"patch_id": 1, "file": "web/runtime.js", "applied": False,
             "error": "Search block not found in web/runtime.js:\npassword=PRIVATE_VALUE"},
            {"patch_id": 2, "file": "web/runtime.js", "applied": False,
             "error": "Ambiguous SEARCH block"},
            {"patch_id": "1", "file": "web/runtime.js", "applied": True},
            {"patch_id": 3, "file": "web/runtime.js", "applied": False,
             "error": "Batch compatibility fallback must remain intact"},
            {"patch_id": 3, "file": "web/runtime.js", "applied": True, "excluded_from_validation": True},
        ]
        report = describe_rejected_attempts(state)
        self.assertIn("Rejected patch attempts (3)", report)
        self.assertIn("finding 1, `web/runtime.js`: Search anchor not found in current source; later proposal applied", report)
        self.assertIn("finding 2, `web/runtime.js`: Search anchor is ambiguous; no later applied proposal", report)
        self.assertIn("Previously verified batch fallback; no later applied proposal", report)
        self.assertNotIn("PRIVATE_VALUE", report)
        self.assertEqual(describe_rejected_attempts([{"applied": True}]), "")
