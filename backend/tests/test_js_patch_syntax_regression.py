"""Scan 7 reproduction: a bad proposal must never become verified JavaScript."""
import asyncio
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agents.validator import agent_validator, node_syntax_failure_ids
from tools.patch_applier import apply_patch


BASE = 'export function greeting(name) {\n  return "Hello, " + username;\n}\n'
BROKEN = BASE.replace('username;', 'name;\n>>>')
FIXED = BASE.replace('username;', 'name;')


def proposal(old, new, end=True):
    return f"<<<SEARCH>>>\n{old.rstrip(chr(10))}\n<<<REPLACE>>>\n{new.rstrip(chr(10))}" + ("\n<<<END>>>" if end else "")


class PatchProtocolRegressionTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.file = self.root / "logic.js"
        self.file.write_text(BASE)

    def test_scan7_orphan_rejected_without_mutating_source(self):
        result = apply_patch(proposal(BASE, BROKEN), str(self.root), self.file.name)
        self.assertFalse(result["success"])
        self.assertIn("orphan marker", result["stderr"])
        self.assertEqual(self.file.read_text(), BASE)

    def test_malformed_second_block_or_trailing_text_rejects_whole_proposal(self):
        for suffix in ("\n>>>", "\n<<<SEARCH>>>\nreturn name;\n<<<REPLACE>>>>\nreturn 0;",
                       "\n<<<SEARCH>>>\nreturn name;", "\n<<<REPLACE>>>\nno",
                       "\nunrecognized prose", "\n<<<END>>>"):
            with self.subTest(suffix=suffix):
                self.file.write_text(BASE)
                result = apply_patch(proposal(BASE, FIXED) + suffix, str(self.root), self.file.name)
                self.assertFalse(result["success"])
                self.assertEqual(self.file.read_text(), BASE)

    def test_incomplete_wrapper_is_rejected(self):
        text = "```text\n" + proposal(BASE, FIXED)
        result = apply_patch(text, str(self.root), self.file.name)
        self.assertFalse(result["success"])
        self.assertIn("Unclosed patch wrapper", result["stderr"])
        self.assertEqual(self.file.read_text(), BASE)

    def test_rejection_summary_attributes_protocol_failure_without_source(self):
        from tools.verification_report import describe_rejected_attempts
        summary = describe_rejected_attempts([{"patch_id": 2, "file": "logic.js",
                                                 "applied": False, "error": "Malformed patch delimiter: orphan marker."}])
        self.assertIn("Malformed patch delimiter", summary)
        self.assertNotIn("orphan marker", summary)

    def test_clean_retry_and_journal_replay_preserve_inline_bit_shift(self):
        original = "const n = x >> 1;\n"
        updated = "const n = x >>> 1;\n"
        for end in (True, False):
            with self.subTest(end=end):
                self.file.write_text(original)
                text = proposal(original, updated, end)
                self.assertTrue(apply_patch(text, str(self.root), self.file.name)["success"])
                self.assertEqual(self.file.read_text(), updated)
                self.file.write_text(original)
                self.assertTrue(apply_patch(text, str(self.root), self.file.name)["success"])
                self.assertEqual(self.file.read_text(), updated)

    def test_protocol_looking_literal_and_shell_here_string_are_not_truncated(self):
        for original, updated in [
            ('const s = "old";\n', 'const s = "<<<END>>>";\n'),
            ('echo old\n', 'cat <<< "hello"\n'),
        ]:
            with self.subTest(updated=updated):
                self.file.write_text(original)
                self.assertTrue(apply_patch(proposal(original, updated), str(self.root), self.file.name)["success"])
                self.assertEqual(self.file.read_text(), updated)

    def test_explicit_search_can_remove_existing_orphan(self):
        self.file.write_text(BROKEN)
        self.assertTrue(apply_patch(proposal(BROKEN, FIXED), str(self.root), self.file.name)["success"])
        self.assertEqual(self.file.read_text(), FIXED)

    def test_markers_inside_complete_outer_wrapper_and_multiple_blocks(self):
        self.file.write_text("const a = 1;\nconst b = 2;\n")
        text = "```text\n" + proposal("const a = 1;", "const a = 3;") + "\n" + proposal(
            "const b = 2;", "const b = 4;", False) + "\n```"
        self.assertTrue(apply_patch(text, str(self.root), self.file.name)["success"])
        self.assertEqual(self.file.read_text(), "const a = 3;\nconst b = 4;\n")


class NodeSyntaxRegressionTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "package.json").write_text('{"type":"module","scripts":{"build":"tsc --noEmit","test":"node --test"}}')
        (self.root / "logic.js").write_text(BROKEN)
        (self.root / "other.js").write_text("export const value = 1;\n")
        self.state = {"repo_local_path": str(self.root), "patches": [
            {"patch_id": 1, "file": "logic.js", "applied": True, "diff": "@@ -1 +1 @@\n+export function greeting(name) {"},
            {"patch_id": 2, "file": "logic.js", "applied": True, "diff": "@@ -2 +2,2 @@\n-  return username;\n+  return name;\n+>>>"},
            {"patch_id": 3, "file": "other.js", "applied": True},
        ]}

    def validate(self, run):
        with patch("tools.project_dependencies.prepare_python_dependencies", return_value={"status": "not_required"}), patch(
            "tools.node_dependencies.prepare_node_dependencies", return_value={"status": "ready"}
        ), patch("agents.validator.run_sandboxed_subprocess", side_effect=run):
            return asyncio.run(agent_validator(self.state))

    def test_unrelated_successful_build_cannot_cover_node_syntax_failure(self):
        calls = []
        def run(cmd, **kwargs):
            calls.append(cmd)
            if cmd == ["node", "--check", "logic.js"]:
                return {"status": "FAILED", "stdout": "", "stderr": "/sandbox/repo/logic.js:3\n>>>\n^^^\nSyntaxError: Unexpected token '>>>'"}
            return {"status": "SUCCESS", "stdout": "", "stderr": ""}
        result = self.validate(run)
        report = result["validation_results"][-1]
        self.assertFalse(report["passed"])
        self.assertFalse(report["workspace_validated"])
        self.assertFalse(report["build_failed"])
        self.assertEqual(report["files_passed"], 1)
        self.assertEqual(report["failed_issue_ids"], [2])
        self.assertTrue(report["retryable_failures"])
        self.assertEqual(result["retry_count"], 1)
        self.assertIn("[FAILED] logic.js", report["logs"])
        self.assertNotIn("[PASSED] logic.js", report["logs"])
        self.assertNotIn("[DEFERRED] logic.js", report["logs"])
        self.assertEqual(calls.count(["node", "--check", "logic.js"]), 1)
        self.assertIn(["npm", "run", "build"], calls)

    def test_rejected_proposal_keeps_retry_target_without_marking_applied_file_invalid(self):
        (self.root / "logic.js").write_text(BASE)
        rejected = apply_patch(proposal(BASE, BROKEN), str(self.root), "logic.js")
        self.assertFalse(rejected["success"])
        self.state["patches"] = [
            {"patch_id": 2, "file": "logic.js", "applied": False, "error": rejected["stderr"]},
            {"patch_id": 3, "file": "other.js", "applied": True},
        ]
        result = self.validate(lambda *a, **kw: {"status": "SUCCESS", "stdout": "", "stderr": ""})
        report = result["validation_results"][-1]
        self.assertFalse(report["passed"])
        self.assertTrue(report["workspace_validated"])
        self.assertEqual(report["rejected_issue_ids"], [2])
        self.assertEqual(report["failed_issue_ids"], [2])
        self.assertTrue(report["retryable_failures"])
        self.assertEqual(result["retry_count"], 1)
        self.assertEqual((self.root / "logic.js").read_text(), BASE)

    def test_commonjs_import_error_is_not_a_deferred_build(self):
        (self.root / "script.cjs").write_text("import fs from 'node:fs';\n")
        self.state["patches"] = [{"patch_id": 5, "file": "script.cjs", "applied": True}]
        def run(cmd, **kwargs):
            if cmd == ["node", "--check", "script.cjs"]:
                return {"status": "FAILED", "stdout": "", "stderr": "SyntaxError: Cannot use import statement outside a module"}
            return {"status": "SUCCESS", "stdout": "", "stderr": ""}
        report = self.validate(run)["validation_results"][-1]
        self.assertFalse(report["passed"])
        self.assertEqual(report["failed_issue_ids"], [5])
        self.assertNotIn("[DEFERRED] script.cjs", report["logs"])

    def test_ambiguous_source_attribution_stays_within_affected_file(self):
        ids = node_syntax_failure_ids(str(self.root), "logic.js", "SyntaxError: unexpected", self.state["patches"])
        self.assertEqual(ids, [1, 2])

    @unittest.skipUnless(shutil.which("node"), "Requires local Node parser")
    def test_actual_node_parser_rejects_bad_source_and_accepts_repaired_source(self):
        def run(cmd, **kwargs):
            if cmd[:2] == ["node", "--check"]:
                proc = subprocess.run(cmd, cwd=self.root, capture_output=True, text=True, timeout=10)
                return {"status": "SUCCESS" if proc.returncode == 0 else "FAILED", "stdout": proc.stdout, "stderr": proc.stderr}
            return {"status": "SUCCESS", "stdout": "", "stderr": ""}
        first = self.validate(run)["validation_results"][-1]
        self.assertFalse(first["passed"])
        self.assertEqual(first["failed_issue_ids"], [2])
        self.assertTrue(apply_patch(proposal(BROKEN, FIXED), str(self.root), "logic.js")["success"])
        second = self.validate(run)["validation_results"][-1]
        self.assertTrue(second["passed"])
        self.assertEqual(second["files_passed"], 2)
        self.assertIn("[PASSED] logic.js - syntax OK", second["logs"])
