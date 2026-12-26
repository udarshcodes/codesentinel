"""Permission repairs must not expand privileges beyond reviewed evidence."""
import copy
from pathlib import Path
import tempfile
import unittest

from tools.contract_repairs import python_missing_method_call_patch
from tools.patch_applier import apply_patch
from tools.repair_scope import apply_scoped_patch
from tools.role_policy import role_policy_candidate
from tools.test_evidence import enrich_findings


SOURCE = '''def display_name(name):
    return name.strip

def can_edit_report(role):
    return role != "viewer"
'''
TEST_SOURCE = '''from app import can_edit_report, display_name
import unittest

class TestApp(unittest.TestCase):
    def test_roles(self):
        self.assertTrue(can_edit_report("admin"))
        self.assertTrue(can_edit_report("editor"))
        self.assertFalse(can_edit_report("viewer"))
        self.assertFalse(can_edit_report("guest"))

    def test_name(self):
        self.assertEqual(display_name("  Ada  "), "Ada")
'''


class RolePolicyRepairs(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        self.path = self.repo / "app.py"
        self.path.write_text(SOURCE)
        (self.repo / "tests").mkdir()
        (self.repo / "tests/test_app.py").write_text(TEST_SOURCE)
        found = enrich_findings(str(self.repo), [], "FAILED tests/test_app.py::TestApp::test_roles - AssertionError\n"
                                "FAILED tests/test_app.py::TestApp::test_name - AssertionError")
        self.role = next(f for f in found if f["symbol"] == "can_edit_report")
        self.trim = next(f for f in found if f["symbol"] == "display_name")
        self.state = {"investigated_issues": [{"id": 1, "original_finding": self.role}, {"id": 2, "original_finding": self.trim}],
                      "repair_plan": [{"issue_id": 1, "risk_level": "high-risk", "status": "approved", "role_policy_roles": ["admin", "editor"]}]}

    def apply(self, patch, issue=1, state=None):
        return apply_scoped_patch(apply_patch, self.state if state is None else state, patch, str(self.repo), "app.py", issue)

    def test_mapped_evidence_and_exact_approved_policy(self):
        recognized, patch, roles = role_policy_candidate(SOURCE, self.role)
        self.assertTrue(recognized)
        self.assertEqual(roles, ["admin", "editor"])
        self.assertFalse(self.apply(patch.replace("'editor'", "'editor', 'owner'"))["success"])
        self.assertEqual(self.path.read_text(), SOURCE)
        self.assertTrue(self.apply(patch)["success"])
        namespace = {}
        exec(compile(self.path.read_text(), "app.py", "exec"), namespace)
        allowed = namespace["can_edit_report"]
        for role in ("admin", "editor"):
            self.assertTrue(allowed(role))
        class EqualsAnything:
            def __eq__(self, other):
                return True
        for role in ("viewer", "guest", "owner", "manager", "ADMIN", "", None, EqualsAnything()):
            self.assertFalse(allowed(role))
        # An unrelated later patch may not undo or broaden the approved policy.
        self.assertFalse(self.apply("<<<SEARCH>>>\n'admin', 'editor'\n<<<REPLACE>>>\n'admin', 'editor', 'owner'\n<<<END>>>", issue=2)["success"])

    def test_approval_and_evidence_are_required(self):
        _, patch, _ = role_policy_candidate(SOURCE, self.role)
        for status in ("pending", "rejected"):
            state = copy.deepcopy(self.state)
            state["repair_plan"][0]["status"] = status
            self.assertFalse(self.apply(patch, state=state)["success"])
        state = copy.deepcopy(self.state)
        state["repair_plan"][0]["role_policy_roles"] = ["admin", "editor", "owner"]
        self.assertFalse(self.apply(patch, state=state)["success"])
        self.assertFalse(self.apply(patch, issue=2)["success"])
        for snippet in (
            'def test_roles(self):\n    self.assertTrue(can_edit_report("admin"))',
            'def test_roles(self):\n    self.assertTrue(can_edit_report("guest"))\n    self.assertFalse(can_edit_report("guest"))',
            'def test_roles(self):\n    self.assertTrue(can_edit_report("admin"))\n    self.assertFalse(can_edit_report("viewer"))',
        ):
            finding = copy.deepcopy(self.role)
            finding["test_evidence"]["tests"][0]["source"] = snippet
            self.assertEqual(role_policy_candidate(SOURCE, finding), (True, None, None))

    def test_strip_preserves_original_method_contract(self):
        patch = python_missing_method_call_patch(SOURCE, self.trim)
        self.assertTrue(self.apply(patch, issue=2)["success"])
        namespace = {}
        exec(compile(self.path.read_text(), "app.py", "exec"), namespace)
        trim = namespace["display_name"]
        for source, result in [("  Ada  ", "Ada"), ("  ", ""), ("", ""), ("\tAda\n", "Ada")]:
            self.assertEqual(trim(source), result)
        with self.assertRaises(AttributeError):
            trim(None)
        self.assertIsNone(python_missing_method_call_patch(SOURCE, {}))
