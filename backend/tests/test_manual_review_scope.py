"""Regression coverage: review-only credential changes cannot ride along with a fix."""
import tempfile
import unittest
from pathlib import Path

from tools.credential_evidence import python_credential_fallback_lines
from tools.patch_applier import apply_patch
from tools.pipeline_outcome import requires_manual_review, has_unresolved_advisories
from tools.repair_scope import apply_scoped_patch


SOURCE = '''import hashlib

def calculate(value):
    return eval(value)

def digest(value):
    return hashlib.md5(value.encode()).hexdigest()

def config():
    password = "synthetic-password"
    return password
'''


def proposal(old, new):
    return f"<<<SEARCH>>>\n{old}\n<<<REPLACE>>>\n{new}"


def state():
    return {"investigated_issues": [
        {"id": 1, "affected_files": ["app.py"], "original_finding": {"symbol": "calculate"}},
        {"id": 2, "severity": "HIGH", "category": "security", "remediation_mode": "manual_review",
         "original_finding": {"file": "app.py", "line": 7, "symbol": "digest", "rule": "B324"}},
        {"id": 3, "severity": "HIGH", "category": "security", "remediation_mode": "manual_review",
         "original_finding": {"file": "app.py", "line": 10, "symbol": "config", "rule": "B105"}},
    ], "repair_plan": [{"issue_id": 1, "risk_level": "low-risk"}]}


class ManualReviewScopeTests(unittest.TestCase):
    def test_unrelated_credential_edits_are_rejected_atomically(self):
        with tempfile.TemporaryDirectory() as repo:
            target = Path(repo) / "app.py"
            target.write_text(SOURCE)
            combined = proposal("return eval(value)", "return int(value)") + "\n" + proposal(
                "hashlib.md5(value.encode())", "hashlib.sha256(value.encode())")
            result = apply_scoped_patch(apply_patch, state(), combined, repo, "app.py")
            self.assertFalse(result["success"])
            self.assertIn("protected symbol digest", result["stderr"])
            self.assertEqual(target.read_text(), SOURCE)

    def test_scoped_repairs_and_line_shifts_preserve_manual_functions(self):
        with tempfile.TemporaryDirectory() as repo:
            target = Path(repo) / "app.py"
            target.write_text(SOURCE)
            allowed = proposal("    return eval(value)", "    # Parse numbers only\n    return int(value)")
            self.assertTrue(apply_scoped_patch(apply_patch, state(), allowed, repo, "app.py")["success"])
            updated = target.read_text()
            self.assertIn("return int(value)", updated)
            for replacement in ['password = os.getenv("PASSWORD", "synthetic-password")',
                                'password = "synthetic-password"  # nosec']:
                result = apply_scoped_patch(apply_patch, state(),
                    proposal('password = "synthetic-password"', replacement), repo, "app.py")
                self.assertFalse(result["success"])
                self.assertEqual(target.read_text(), updated)

    def test_ambiguous_or_unapproved_scopes_fail_closed(self):
        with tempfile.TemporaryDirectory() as repo:
            target = Path(repo) / "app.py"
            target.write_text(SOURCE)
            protected = state()
            del protected["investigated_issues"][1]["original_finding"]["symbol"]
            patch = proposal("return eval(value)", "return int(value)")
            self.assertFalse(apply_scoped_patch(apply_patch, protected, patch, repo, "app.py")["success"])
            self.assertEqual(target.read_text(), SOURCE)
            protected = state()
            protected["investigated_issues"][1].pop("remediation_mode")
            protected["repair_plan"].append({"issue_id": 2, "risk_level": "high-risk", "status": "pending"})
            patch = proposal("hashlib.md5", "hashlib.sha256")
            self.assertFalse(apply_scoped_patch(apply_patch, protected, patch, repo, "app.py")["success"])
            protected["repair_plan"][-1]["status"] = "approved"
            self.assertTrue(apply_scoped_patch(apply_patch, protected, patch, repo, "app.py")["success"])

    def test_persisted_manual_finding_patch_is_not_replayed(self):
        with tempfile.TemporaryDirectory() as repo:
            target = Path(repo) / "app.py"
            target.write_text(SOURCE)
            patch = proposal("return eval(value)", "return int(value)")
            self.assertFalse(apply_scoped_patch(apply_patch, state(), patch, repo, "app.py", issue_id=2)["success"])
            self.assertEqual(target.read_text(), SOURCE)

    def test_literal_environment_fallbacks_are_detected_without_values(self):
        source = '''import os as env
from os import getenv, environ
password = env.getenv("DB_PASSWORD", "secret-example")
token = getenv("ACCESS_TOKEN", default="token-example")
key = environ.get("API_KEY", "key-example")
safe = env.getenv("DB_PASSWORD")
empty = env.environ.get("DB_PASSWORD", "")
port = getenv("PORT", "8080")
'''
        self.assertEqual(python_credential_fallback_lines(source),
                         [(3, "Hardcoded password fallback"), (4, "Hardcoded secret/token fallback"),
                          (5, "Hardcoded secret/token fallback")])

    def test_unrated_and_explicit_review_findings_block_completion(self):
        self.assertTrue(requires_manual_review({"remediation_mode": "manual_review", "severity": "error"}))
        self.assertTrue(requires_manual_review({"remediation_mode": "manual_review", "severity": "medium", "review_required": True}))
        self.assertFalse(requires_manual_review({"remediation_mode": "manual_review", "severity": "warning"}))
        self.assertTrue(has_unresolved_advisories({"investigated_issues": [{"remediation_mode": "manual_review"}]}))


if __name__ == "__main__":
    unittest.main()
