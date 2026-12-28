"""Source-backed repairs do not require a model-generated patch."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tools.contract_repairs import js_contract_patch
from tools.patch_applier import apply_patch


class StringInvocationContract(unittest.TestCase):
    source = ('export function clean(value) { return value.trim; }\n'
              'export function padding(value) { return value; }\n')
    path = "nested/labels.mjs"

    def finding(self, assertion='assert.equal(clean("  demo  "), "demo");'):
        return {"tool": "node_test_baseline", "file": self.path, "symbol": "clean",
                "test_evidence": {"file": self.path, "symbol": "clean",
                                  "suite": "Node.js (nested/package.json)",
                                  "tests": [{"source": 'test("cleans text", () => {\n  '
                                             + assertion + '\n});'}]}}

    def test_literal_evidence_produces_strict_patch_and_preserves_neighbor(self):
        patch = js_contract_patch(self.source, self.finding())
        self.assertIsNotNone(patch)
        with tempfile.TemporaryDirectory() as repo:
            target = Path(repo, self.path)
            target.parent.mkdir()
            target.write_text(self.source)
            result = apply_patch(patch, repo, self.path)
            self.assertTrue(result["success"], result)
            self.assertEqual(target.read_text(), self.source.replace("value.trim;", "value.trim();"))
            if shutil.which("node"):
                script = ('import assert from "node:assert/strict";\n'
                          + target.read_text()
                          + 'assert.equal(clean("  demo  "), "demo");\n'
                          + 'assert.equal(clean("  a b  "), "a b");\n'
                          + 'assert.equal(clean(""), "");\n'
                          + 'assert.equal(padding("  x  "), "  x  ");\n')
                subprocess.run(["node", "--input-type=module", "-e", script],
                               check=True, timeout=15, capture_output=True)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for nested test execution")
    def test_real_nested_failure_maps_to_repair_and_passes(self):
        from tools.test_evidence import enrich_findings
        with tempfile.TemporaryDirectory() as repo:
            directory = Path(repo, "nested")
            directory.mkdir()
            (directory / "package.json").write_text('{"type":"module"}')
            impl = directory / "labels.mjs"
            impl.write_text(self.source)
            test = directory / "labels.test.mjs"
            test.write_text('import {test} from "node:test";\n'
                            'import assert from "node:assert/strict";\n'
                            'import {clean, padding} from "./labels.mjs";\n'
                            'test("cleans text", () => {\n'
                            '  assert.equal(clean("  demo  "), "demo");\n'
                            '});\n'
                            'test("padding stays unchanged", () => {\n'
                            '  assert.equal(padding("  x  "), "  x  ");\n'
                            '});\n')
            original_test = test.read_bytes()
            command = ["node", "--test", "--test-reporter=tap", "labels.test.mjs"]
            baseline = subprocess.run(command, cwd=directory, text=True, capture_output=True, timeout=15)
            self.assertNotEqual(baseline.returncode, 0)
            logs = (baseline.stdout + baseline.stderr).replace(str(directory) + "/", "/sandbox/repo/")
            findings = enrich_findings(repo, [], logs, "Node.js (nested/package.json)")
            self.assertEqual([(f["file"], f["symbol"]) for f in findings], [(self.path, "clean")])
            patch = js_contract_patch(impl.read_text(), findings[0])
            self.assertTrue(apply_patch(patch, repo, self.path)["success"])
            passed = subprocess.run(command, cwd=directory, text=True, capture_output=True, timeout=15)
            self.assertEqual(passed.returncode, 0, passed.stdout + passed.stderr)
            self.assertEqual(test.read_bytes(), original_test)

    def test_abstains_without_matching_literal_contract(self):
        for assertion in ('assert.equal(clean("  demo  "), "  demo  ");',
                          'assert.equal(clean(input), "demo");',
                          'assert.equal(typeof clean("demo"), "function");',
                          'assert.equal(other(" demo "), "demo");'):
            with self.subTest(assertion=assertion):
                self.assertIsNone(js_contract_patch(self.source, self.finding(assertion)))
        for source in (self.source.replace("trim;", "trim();"),
                       self.source.replace("trim;", "slice;"),
                       self.source.replace("trim;", "trim.call;"),
                       self.source + self.source):
            self.assertIsNone(js_contract_patch(source, self.finding()))
        self.assertIsNone(js_contract_patch(self.source, {**self.finding(), "file": "other.mjs"}))
        self.assertIsNone(js_contract_patch(self.source, {**self.finding(), "tool": "llm"}))
        finding = self.finding()
        finding["test_evidence"]["tests"].append({"source": 'assert.equal(clean(" x "), " x ");'})
        self.assertIsNone(js_contract_patch(self.source, finding))


if __name__ == "__main__":
    unittest.main()
