import tempfile
import unittest
from pathlib import Path

from tools.random_context import sampling_advisory

SOURCE = """import random

def sample_points():
    return random.random(), random.random()
"""
TEST = '''from unittest.mock import patch
from sampler import sample_points

class TestSampling:
    @patch("sampler.random.random", side_effect=[0.1, 0.9])
    def test_draws(self, draw):
        self.assertEqual(sample_points(), (0.1, 0.9))
        self.assertEqual(draw.call_count, 2)
'''
FINDING = {"file": "sampler.py", "line": 4, "symbol": "sample_points",
           "tool": "bandit", "rule": "B311", "severity": "LOW"}


class SamplingContextTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "sampler.py").write_text(SOURCE)
        (self.root / "test_sampler.py").write_text(TEST)

    def advisory(self, finding=FINDING):
        return sampling_advisory(str(self.root), finding)

    def test_direct_sampling_contract(self):
        self.assertTrue(self.advisory())
        self.assertFalse(self.advisory({**FINDING, "severity": "HIGH"}))
        self.assertFalse(self.advisory({**FINDING, "line": 1}))
        self.assertFalse(self.advisory({**FINDING, "symbol": "other"}))

    def test_unknown_production_consumer_blocks(self):
        self.assertTrue(self.advisory())
        (self.root / "consumer.py").write_text("from sampler import sample_points\nvalue = sample_points()\n")
        self.assertFalse(self.advisory())

    def test_sensitive_name_and_changed_shape_block(self):
        (self.root / "sampler.py").write_text(SOURCE.replace("sample_points", "sample_token"))
        (self.root / "test_sampler.py").write_text(TEST.replace("sample_points", "sample_token"))
        self.assertFalse(self.advisory({**FINDING, "symbol": "sample_token"}))
        (self.root / "sampler.py").write_text(SOURCE.replace("return random.random(), random.random()", "return random.random(), 0.9"))
        (self.root / "test_sampler.py").write_text(TEST)
        self.assertFalse(self.advisory())

    def test_test_name_or_comment_not_enough(self):
        for changed in (TEST.replace("self.assertEqual(draw.call_count, 2)", "pass"),
                        TEST.replace("side_effect=[0.1, 0.9]", "side_effect=[0.1, 0.1]"),
                        TEST.replace("sampler.random.random", "other.random.random"),
                        TEST.replace("sample_points(), (0.1, 0.9)", "sample_points(), (0.9, 0.1)")):
            with self.subTest(changed=changed):
                (self.root / "test_sampler.py").write_text(changed)
                self.assertFalse(self.advisory())

    def test_missing_oversize_or_symlink_test_blocks(self):
        test = self.root / "test_sampler.py"
        test.unlink()
        self.assertFalse(self.advisory())
        test.write_text(TEST + "\n#" + "x" * 200_000)
        self.assertFalse(self.advisory())
        test.unlink()
        (self.root / "evidence.txt").write_text(TEST)
        test.symlink_to("evidence.txt")
        self.assertFalse(self.advisory())

    def test_import_shadowing_blocks(self):
        (self.root / "sampler.py").write_text(SOURCE + "\nrandom = other\n")
        self.assertFalse(self.advisory())


if __name__ == "__main__":
    unittest.main()
