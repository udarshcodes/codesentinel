"""Exercise real Node contracts and approval-resume retry behavior."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from tools.contract_repairs import js_contract_patch
from tools.patch_applier import apply_patch
from tools.test_evidence import enrich_findings

SOURCE = """export function subscribe(target, listener) {
  target.addEventListener("change", listener, true);
  return () => {};
}
export function schedule(clock, callback) {
  const handle = clock.setInterval(callback, 250);
  return () => handle;
}
export function nothing() {
  return () => {};
}
"""
TEST = """import assert from "node:assert/strict";
import test from "node:test";
import {subscribe, schedule} from "./app.js";
test("same callback and capture flag are removed", () => {
  const calls = [];
  const target = {
    addEventListener(...args) { calls.push(args); },
    removeEventListener(...args) { calls.push(args); }
  };
  const listener = () => {};
  subscribe(target, listener)();
  assert.deepEqual(calls, [["change", listener, true], ["change", listener, true]]);
});
test("supplied clock cancels original handle", () => {
  const cancelled = [];
  const fakeClock = {
    setInterval() { return 17; },
    clearInterval(id) { cancelled.push(id); }
  };
  schedule(fakeClock, () => {})();
  assert.deepEqual(cancelled, [17]);
});
"""
FAILURES = """not ok 1 - listener
  location: '/sandbox/repo/app.test.js:4:1'
not ok 2 - timer
  location: '/sandbox/repo/app.test.js:14:1'
"""


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.source = self.repo / "app.js"
        self.source.write_text(SOURCE)
        (self.repo / "app.test.js").write_text(TEST)
        (self.repo / "package.json").write_text('{"type":"module"}')
        self.findings = enrich_findings(str(self.repo), [
            {"file": "app.js", "line": 2, "tool": "memory_leak_checker"},
            {"file": "app.js", "line": 6, "tool": "memory_leak_checker"},
        ], FAILURES, "Node.js (package.json)")

    def test_mapped_repair_uses_unique_full_function_and_preserves_other_disposer(self):
        for finding in self.findings:
            candidate = js_contract_patch(self.source.read_text(), finding)
            self.assertIsNotNone(candidate)
            self.assertTrue(apply_patch(candidate, str(self.repo), "app.js")["success"])
        repaired = self.source.read_text()
        self.assertIn('target.removeEventListener("change", listener, true)', repaired)
        self.assertIn('clock.clearInterval(handle)', repaired)
        self.assertIn('function nothing() {\n  return () => {};\n}', repaired)
        self.assertIsNone(js_contract_patch(repaired, self.findings[0]))
        self.assertEqual((self.repo / "app.test.js").read_text(), TEST)

    @unittest.skipUnless(shutil.which("node"), "Node runtime required")
    def test_native_node_contracts(self):
        before = subprocess.run(["node", "--test", "app.test.js"], cwd=self.repo,
                                capture_output=True, text=True, timeout=20)
        self.assertNotEqual(before.returncode, 0)
        self.test_mapped_repair_uses_unique_full_function_and_preserves_other_disposer()
        after = subprocess.run(["node", "--test", "app.test.js"], cwd=self.repo,
                               capture_output=True, text=True, timeout=20)
        self.assertEqual(after.returncode, 0, after.stdout + after.stderr)

    def test_abstains_without_contract_or_with_dynamic_registration(self):
        finding = self.findings[0]
        self.assertIsNone(js_contract_patch(SOURCE, {**finding, "test_evidence": {}}))
        for source in (SOURCE.replace('"change"', 'getEvent()'),
                       SOURCE.replace('listener, true', 'listener, options()'),
                       SOURCE.replace('return () => {};', 'return () => notify();'),
                       SOURCE + SOURCE):
            self.assertIsNone(js_contract_patch(source, finding))


class RetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_pending_approval_defers_same_file_repairs_until_all_approved(self):
        from agents.code_generator import agent_code_generator
        from tools.repair_scope import repair_scope_guard

        with tempfile.TemporaryDirectory() as repo:
            root = Path(repo)
            source = root / "app.js"
            source.write_text(SOURCE)
            (root / "app.test.js").write_text(TEST)
            (root / "package.json").write_text('{"type":"module"}')
            findings = enrich_findings(repo, [
                {"file": "app.js", "line": 2, "tool": "memory_leak_checker"},
                {"file": "app.js", "line": 6, "tool": "memory_leak_checker"},
            ], FAILURES, "Node.js (package.json)")
            state = {
                "repo_local_path": repo,
                "repair_plan": [
                    {"issue_id": 0, "risk_level": "low-risk", "status": "approved"},
                    {"issue_id": 1, "risk_level": "high-risk", "status": "pending"},
                ],
                "investigated_issues": [
                    {"id": i, "affected_files": ["app.js"], "original_finding": f}
                    for i, f in enumerate(findings)
                ],
                "patches": [],
            }
            # Reproduce the original protection: unrelated JS edits are rejected
            # while a high-risk repair in the same file remains pending.
            guard = repair_scope_guard(state, "app.js")
            self.assertIsNotNone(guard(SOURCE, SOURCE + "\n// change"))
            with patch("agents.code_generator.GROQ_API_KEYS", ["test"]), patch(
                "agents.code_generator.invoke_llm", AsyncMock()
            ) as llm:
                deferred = await agent_code_generator(state)
                self.assertTrue(deferred["code_generation_deferred"])
                self.assertEqual(deferred["patches"], [])
                self.assertEqual(source.read_text(), SOURCE)
                llm.assert_not_called()

                state["repair_plan"][1]["status"] = "approved"
                result = await agent_code_generator({**state, **deferred})
                self.assertFalse(result["code_generation_deferred"])
                self.assertEqual([p["patch_id"] for p in result["patches"]], [0, 1])
                self.assertTrue(all(p["applied"] for p in result["patches"]))
                llm.assert_not_called()
                self.assertEqual((root / "app.test.js").read_text(), TEST)
                if shutil.which("node"):
                    run = subprocess.run(["node", "--test", "app.test.js"], cwd=root,
                                         capture_output=True, text=True, timeout=20)
                    self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    async def test_approval_resume_does_not_repeat_rejected_patch_but_validation_can_retry(self):
        from agents.code_generator import agent_code_generator
        with tempfile.TemporaryDirectory() as repo:
            path = Path(repo, "sample.js")
            path.write_text("const value = 1;\n")
            failed = {"patch_id": "1", "file": "sample.js", "applied": False, "error": "bad anchor"}
            state = {"repo_local_path": repo, "patches": [failed],
                     "repair_plan": [{"issue_id": 1}, {"issue_id": 2, "risk_level": "high-risk", "status": "approved"}],
                     "investigated_issues": [{"id": i, "affected_files": ["sample.js"]} for i in (1, 2)]}
            candidate = "<<<SEARCH>>>\nconst value = 1;\n<<<REPLACE>>>\nconst value = 2;\n<<<END>>>"
            with patch("agents.code_generator.GROQ_API_KEYS", ["test"]), patch(
                "agents.code_generator.invoke_llm", AsyncMock(return_value=candidate)
            ) as llm:
                result = await agent_code_generator(state)
                self.assertEqual(llm.await_count, 1)
                self.assertEqual([p["patch_id"] for p in result["patches"]], ["1", 2])
                llm.reset_mock()
                llm.return_value = candidate.replace("value = 1", "value = 2").replace("value = 2;\n<<<END", "value = 3;\n<<<END")
                result = await agent_code_generator({**state, **result, "validation_results": [
                    {"passed": False, "failed_issue_ids": ["1"]}]})
                self.assertEqual(llm.await_count, 1)
                self.assertEqual(result["patches"][-1]["patch_id"], 1)
                self.assertTrue(result["patches"][-1]["applied"])
