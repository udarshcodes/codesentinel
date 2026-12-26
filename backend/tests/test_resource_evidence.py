import unittest
import tempfile
from pathlib import Path

from tools.resource_evidence import java_resource_findings, js_resource_findings
from tools.contract_repairs import go_format_integer_patch, java_reader_resource_patch
from tools.patch_applier import apply_patch


class ResourceEvidenceTests(unittest.TestCase):
    def test_listener_cleanup_must_match_receiver_event_callback_and_capture(self):
        original = '''export function listen(target, callback) {
  target.addEventListener("ready", callback, true);
  return () => {};
}
function unrelated(target, callback) {
  target.removeEventListener("ready", callback, true);
}'''
        self.assertEqual(len(list(js_resource_findings(original))), 1)
        for cleanup in ('target.removeEventListener("ready", callback, false)',
                        'other.removeEventListener("ready", callback, true)',
                        'target.removeEventListener("other", callback, true)',
                        'target.removeEventListener("ready", another, true)',
                        '/* target.removeEventListener("ready", callback, true) */',
                        '"target.removeEventListener(ready, callback, true)"'):
            source = original.replace('return () => {};', 'return () => { ' + cleanup + '; };')
            self.assertEqual(len(list(js_resource_findings(source))), 1, cleanup)
        fixed = original.replace('return () => {};', 'return () => { target.removeEventListener("ready", callback, true); };')
        self.assertEqual(list(js_resource_findings(fixed)), [])

    def test_timer_cleanup_matches_handle_and_receiver(self):
        source = '''function start(clock, cb) {
  const id = clock.setInterval(cb, 100);
  return () => clock.clearInterval(other);
}
function stop(clock, id) {
  clock.clearInterval(id);
}'''
        self.assertEqual(len(list(js_resource_findings(source))), 1)
        self.assertEqual(list(js_resource_findings(source.replace('clearInterval(other)', 'clearInterval(id)'))), [])

    def test_java_owned_wrapper_is_one_finding_and_unrelated_close_is_not_evidence(self):
        source = '''import java.io.BufferedReader;
import java.io.FileReader;
class Example {
  String read(String path) throws Exception {
    BufferedReader reader = new BufferedReader(new FileReader(path));
    return reader.readLine();
  }
  void unrelated(FileReader reader) throws Exception {
    reader.close();
  }
}'''
        findings = list(java_resource_findings(source))
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["rule"], "java-resource-BufferedReader")
        fixed = source.replace('BufferedReader reader = new BufferedReader(new FileReader(path));\n    return reader.readLine();',
                               'try (\n      BufferedReader reader = new BufferedReader(new FileReader(path))) {\n      return reader.readLine();\n    }')
        self.assertEqual(list(java_resource_findings(fixed)), [])
        # Independent constructors remain distinct.
        extra = source.replace('return reader.readLine();', 'FileReader other = new FileReader(path);\n    return reader.readLine();')
        self.assertEqual(len(list(java_resource_findings(extra))), 2)
        self.assertEqual(len(list(java_resource_findings(source.replace('import java.io.FileReader;', '')))), 2)

    def test_comment_and_string_are_not_resource_allocations(self):
        self.assertEqual(list(js_resource_findings('// setInterval(cb, 1)\nlet s = "setTimeout(cb, 1)";')), [])
        self.assertEqual(list(java_resource_findings('// new FileReader(path)\nString s = "new FileReader(path)";')), [])


class GoFormatTests(unittest.TestCase):
    def test_native_vet_mismatch_uses_unique_function_and_preserves_rest(self):
        source = 'package example\nimport "fmt"\nfunc label(n int) string {\n    return fmt.Sprintf("%s", n)\n}\n'
        finding = {"file": "report.go", "tool": "go_vet", "symbol": "label",
                   "issue": "fmt.Sprintf format %s has arg n of wrong type int"}
        candidate = go_format_integer_patch(source, finding)
        self.assertIsNotNone(candidate)
        with tempfile.TemporaryDirectory() as repo:
            path = Path(repo, "report.go")
            path.write_text(source)
            self.assertTrue(apply_patch(candidate, repo, path.name)["success"])
            self.assertEqual(path.read_text(), source.replace('"%s"', '"%d"'))
        self.assertIsNone(go_format_integer_patch(source, {**finding, "tool": "llm"}))
        self.assertIsNone(go_format_integer_patch(source, {**finding, "symbol": "other"}))
        self.assertIsNone(go_format_integer_patch(source.replace('n int', 'n string'), finding))
        self.assertIsNone(go_format_integer_patch(source + source, finding))


class JavaReaderRepairTests(unittest.TestCase):
    def test_only_simple_owned_reader_is_repaired(self):
        source = """import java.io.BufferedReader;
import java.io.FileReader;
import java.io.IOException;
class Report {
    public static String getLine(String path) throws IOException {
        BufferedReader reader = new BufferedReader(new FileReader(path));
        return reader.readLine();
    }
}
"""
        finding = {"file": "Report.java", "tool": "memory_leak_checker", "symbol": "getLine",
                   **list(java_resource_findings(source))[0]}
        candidate = java_reader_resource_patch(source, finding)
        self.assertIsNotNone(candidate)
        with tempfile.TemporaryDirectory() as repo:
            path = Path(repo, "Report.java")
            path.write_text(source)
            self.assertTrue(apply_patch(candidate, repo, path.name)["success"])
            self.assertIn("try (BufferedReader reader", path.read_text())
            self.assertEqual(list(java_resource_findings(path.read_text())), [])
        self.assertIsNone(java_reader_resource_patch(source.replace("return reader.readLine();", "return null;"), finding))
        self.assertIsNone(java_reader_resource_patch(source.replace("import java.io.BufferedReader;", ""), finding))
