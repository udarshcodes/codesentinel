"""Exercise the actual patch, not only the original happy-path test."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tools.batch_compatibility import js_batch_loading_patch, compatibility_residual, compatibility_residual_issue_id
from tools.finding_verification import scan_cleared_issues
from tools.patch_applier import apply_patch
from tools.repair_scope import apply_scoped_patch
from tools.test_evidence import enrich_findings, anchor_finding_symbols


SOURCE = """export async function retrieve(db, ids) {
  const results = [];
  for (const id of ids) {
    results.push(await db.findUnique({ id }));
  }
  return results;
}
"""
TEST = """import { retrieve } from './app.js';
test("batch query", async () => {
  let calls = 0;
  const adapter = {
    async findUnique({ id }) { calls++; return { id }; },
    async findMany({ ids }) { calls++; return ids.map(id => ({ id })).reverse(); }
  };
  assert.deepEqual(await retrieve(adapter, [3, 1, 2]), [{ id: 3 }, { id: 1 }, { id: 2 }]);
  assert.equal(calls, 1);
});
"""


class BatchCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = self.temp.name
        self.path = Path(self.repo, "app.js")
        self.path.write_text(SOURCE)
        Path(self.repo, "app.test.js").write_text(TEST)
        self.finding = enrich_findings(self.repo, [{"file": "app.js", "line": 4, "tool": "js_perf_checker"}],
                                      "not ok 1 - batch query\n  location: '/sandbox/repo/app.test.js:2:1'\n",
                                      "Node.js (package.json)")[0]
        self.state = {"repo_local_path": self.repo, "investigated_issues": [{"id": 1, "original_finding": self.finding}],
                      "repair_plan": [{"issue_id": 1}], "patches": [],
                      "validation_results": [{"passed": True, "tests_executed": True,
                                               "test_suites": [{"name": "Node.js (package.json)", "status": "SUCCESS"}]}]}

    def apply_candidate(self):
        candidate = js_batch_loading_patch(SOURCE, self.finding)
        self.assertIsNotNone(candidate)
        self.assertTrue(apply_scoped_patch(apply_patch, self.state, candidate, self.repo, "app.js", 1)["success"])
        self.state["patches"].append({"patch_id": 1, "file": "app.js", "applied": True, "patch_text": candidate})
        return candidate

    @unittest.skipUnless(shutil.which("node"), "Node runtime required")
    def test_batch_and_legacy_contracts(self):
        self.apply_candidate()
        script = self.path.read_text() + """
import assert from 'node:assert/strict';
let single = 0, batch = 0;
const legacy = { async findUnique({id}) { single++; return id === 7 ? null : {id}; } };
const adapter = { ...legacy, async findMany({ids}) {
  batch++;
  return ids.filter(id => id !== 7).map(id => ({id})).reverse();
}};
assert.deepEqual(await retrieve(adapter, [3,1,3]), [{id:3},{id:1},{id:3}]);
assert.equal(batch, 1); assert.equal(single, 0);
assert.deepEqual(await retrieve(legacy, [2,7]), [{id:2}, null]);
assert.equal(single, 2);
assert.deepEqual(await retrieve(adapter, [7,3]), [null,{id:3}]);
assert.equal(single, 3); assert.equal(batch, 2);
assert.deepEqual(await retrieve(adapter, new Set([4,1])), [{id:4},{id:1}]);
assert.equal(single, 5); assert.equal(batch, 2);
assert.deepEqual(await retrieve(null, []), []);
const failure = new Error("batch failure");
await assert.rejects(retrieve({...adapter, async findMany(){throw failure;}}, [2]), error => error === failure);
assert.equal(single, 5);
"""
        result = subprocess.run(["node", "--input-type=module"], input=script, text=True, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_reject_unguarded_batch_and_protect_later_compatibility(self):
        unsafe = "<<<SEARCH>>>\n" + SOURCE.strip() + "\n<<<REPLACE>>>\nexport async function retrieve(db, ids) { return db.findMany({ids}); }\n<<<END>>>"
        self.assertFalse(apply_scoped_patch(apply_patch, self.state, unsafe, self.repo, "app.js", 1)["success"])
        self.assertEqual(self.path.read_text(), SOURCE)
        self.apply_candidate()
        after = self.path.read_text()
        self.assertFalse(apply_scoped_patch(apply_patch, self.state,
            "<<<SEARCH>>>\n&& typeof db.findMany === \"function\"\n<<<REPLACE>>>\n\n<<<END>>>",
            self.repo, "app.js", 2)["success"])
        self.assertEqual(self.path.read_text(), after)

    def test_fallback_remains_unresolved_and_is_not_guessed(self):
        self.apply_candidate()
        source = self.path.read_text()
        line = next(n for n, text in enumerate(source.splitlines(), 1) if "await db.findUnique" in text)
        residual = anchor_finding_symbols(self.repo, [{"file": "app.js", "line": line, "tool": "js_perf_checker"}])[0]
        self.assertTrue(compatibility_residual(self.state, residual))
        self.assertFalse(compatibility_residual(self.state, {**residual, "line": 999}))
        self.assertEqual(scan_cleared_issues(self.state, [residual], {"js_perf_checker": ["app.js"]}), [])
        self.state["validation_results"][0]["test_suites"][0]["status"] = "FAILED"
        self.assertFalse(compatibility_residual(self.state, residual))
        self.finding["test_evidence"]["tests"][0]["source"] = TEST.replace("assert.equal(calls, 1);", "")
        self.assertIsNone(js_batch_loading_patch(SOURCE, self.finding))

    def test_maps_multiple_fallback_sites_to_issue_zero_and_rejects_ambiguous_or_failed_evidence(self):
        self.state["investigated_issues"][0]["id"] = 0
        self.state["repair_plan"][0]["issue_id"] = 0
        candidate = js_batch_loading_patch(SOURCE, self.finding)
        self.assertTrue(apply_scoped_patch(apply_patch, self.state, candidate, self.repo, "app.js", 0)["success"])
        self.state["patches"].append({"patch_id": 0, "file": "app.js", "applied": True, "patch_text": candidate})
        lines = [n for n, text in enumerate(self.path.read_text().splitlines(), 1)
                 if "await db.findUnique" in text]
        self.assertEqual(len(lines), 2)
        for line in lines:
            residual = anchor_finding_symbols(self.repo, [{"file": "app.js", "line": line,
                                                           "tool": "js_perf_checker"}])[0]
            self.assertEqual(compatibility_residual_issue_id(self.state, residual), 0)
            self.assertTrue(compatibility_residual(self.state, residual))
        self.state["validation_results"][0]["failed_issue_ids"] = ["0"]
        self.assertIsNone(compatibility_residual_issue_id(self.state, residual))
        self.state["validation_results"][0]["failed_issue_ids"] = []
        self.assertIsNone(compatibility_residual_issue_id({**self.state, "scanners_failed": True}, residual))
        self.state["investigated_issues"].append({"id": 2, "original_finding": self.finding})
        self.state["patches"].append({"patch_id": 2, "file": "app.js", "applied": True, "patch_text": candidate})
        self.assertIsNone(compatibility_residual_issue_id(self.state, residual))
