"""Regression coverage for evidence-backed Rust integer mean repairs."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tools.contract_repairs import rust_unsigned_mean_patch
from tools.patch_applier import apply_patch
from tools.test_evidence import enrich_findings, protected_inline_tests_changed


SOURCE = """pub fn mean(samples: &[u32]) -> Option<u32> {
    Some(samples.iter().sum::<u32>() / samples.len() as u32)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normal() {
        assert_eq!(mean(&[2, 4]), Some(3));
    }

    #[test]
    fn empty() {
        assert_eq!(mean(&[]), None);
    }
}
"""


class RustMeanRepair(unittest.TestCase):
    def finding(self, source=SOURCE, failed="empty"):
        with tempfile.TemporaryDirectory() as repo:
            Path(repo, "lib.rs").write_text(source)
            findings = enrich_findings(repo, [], f"test tests::{failed} ... FAILED\n", "Rust")
        self.assertEqual(len(findings), 1)
        return findings[0]

    def repaired(self):
        patch = rust_unsigned_mean_patch(SOURCE, self.finding())
        self.assertIsNotNone(patch)
        with tempfile.TemporaryDirectory() as repo:
            path = Path(repo, "lib.rs")
            path.write_text(SOURCE)
            result = apply_patch(patch, repo, "lib.rs")
            self.assertTrue(result["success"], result["stderr"])
            return path.read_text()

    def test_real_mapped_evidence_repairs_mean_without_editing_inline_tests(self):
        repaired = self.repaired()
        self.assertIn("pub fn mean(samples: &[u32]) -> Option<u32>", repaired)
        self.assertIn("if samples.is_empty()", repaired)
        self.assertIn("map(|&value| value as u128).sum::<u128>()", repaired)
        self.assertIn("samples.len() as u128", repaired)
        self.assertFalse(protected_inline_tests_changed("lib.rs", SOURCE, repaired))
        self.assertIsNone(rust_unsigned_mean_patch(repaired, self.finding()))

    def test_abstains_without_matching_empty_contract_or_exact_source(self):
        finding = self.finding()
        self.assertIsNone(rust_unsigned_mean_patch(SOURCE, {}))
        self.assertIsNone(rust_unsigned_mean_patch(SOURCE, self.finding(failed="normal")))
        changed_contract = SOURCE.replace("mean(&[]), None", "mean(&[]), Some(0)")
        self.assertIsNone(rust_unsigned_mean_patch(changed_contract, self.finding(changed_contract)))
        self.assertIsNone(rust_unsigned_mean_patch(SOURCE.replace("sum::<u32>", "sum::<u64>"), finding))
        self.assertIsNone(rust_unsigned_mean_patch(SOURCE, {**finding, "file": "another.rs"}))
        self.assertIsNone(rust_unsigned_mean_patch(SOURCE, {**finding, "tool": "rustc"}))

    @unittest.skipUnless(shutil.which("rustc"), "Rust compiler required for runtime regression")
    def test_debug_and_release_preserve_mean_at_u32_limits(self):
        # Extra cases live in a disposable fixture, never in scanned repo tests.
        source = self.repaired() + """
#[test]
fn numeric_boundaries() {
    assert_eq!(mean(&[u32::MAX, u32::MAX]), Some(u32::MAX));
    assert_eq!(mean(&[u32::MAX, 0]), Some(u32::MAX / 2));
    assert_eq!(mean(&[1, 2]), Some(1));
    assert_eq!(mean(&[0]), Some(0));
}
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "lib.rs")
            path.write_text(source)
            binary = Path(directory, "tests")
            for flags in ([], ["-O"]):
                subprocess.run(["rustc", "--edition=2021", "--test", *flags,
                                str(path), "-o", str(binary)], check=True,
                               capture_output=True, timeout=60)
                subprocess.run([str(binary)], check=True, capture_output=True, timeout=15)


if __name__ == "__main__":
    unittest.main()
