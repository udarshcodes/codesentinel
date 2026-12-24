import tempfile
import unittest
from pathlib import Path

from tools.knowledge_graph import build_knowledge_graph
from tools.patch_applier import apply_patch
from tools.remediations import deferred_cycle_import_patch, repository_allows_cycle_deferral


class DeferredCycleRepairTests(unittest.TestCase):
    def test_eager_cycle_repaired_without_hiding_runtime_edge(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pkg").mkdir()
            source = "import pkg.b as b\n\ndef run():\n    return b.value()\n"
            (root / "pkg/a.py").write_text(source)
            (root / "pkg/b.py").write_text("import pkg.a as a\n\ndef value():\n    return 1\n")
            files = ["pkg/a.py", "pkg/b.py"]
            self.assertTrue(build_knowledge_graph(tmp).to_dict()["eager_cycles"])
            self.assertTrue(repository_allows_cycle_deferral(tmp, files[0], source, files))
            repair = deferred_cycle_import_patch(source, files[0], files)
            self.assertTrue(apply_patch(repair, tmp, files[0])["success"])
            graph = build_knowledge_graph(tmp).to_dict()
            self.assertEqual(graph["eager_cycles"], [])
            self.assertTrue(graph["cycles"])
            self.assertIn("deferred_import", {edge["relationship"] for edge in graph["edges"]})
            self.assertIn("    import pkg.b as b\n", (root / files[0]).read_text())

    def test_import_time_use_refuses_automatic_deferral(self):
        source = "import pkg.b as b\nvalue = b.value()\n"
        self.assertIsNone(deferred_cycle_import_patch(source, "pkg/a.py", ["pkg/a.py", "pkg/b.py"]))

    def test_decorated_function_refuses_automatic_deferral(self):
        source = "import pkg.b as b\n@b.decorator\ndef run():\n    return b.value()\n"
        self.assertIsNone(deferred_cycle_import_patch(source, "pkg/a.py", ["pkg/a.py", "pkg/b.py"]))

    def test_external_alias_use_blocks_deferral(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pkg").mkdir()
            source = "import pkg.b as b\n\ndef run():\n    return b.value()\n"
            (root / "pkg/a.py").write_text(source)
            (root / "pkg/b.py").write_text("def value():\n    return 1\n")
            (root / "consumer.py").write_text("from pkg.a import b\n")
            self.assertFalse(repository_allows_cycle_deferral(tmp, "pkg/a.py", source, ["pkg/a.py", "pkg/b.py"]))
