import unittest
import tempfile
from unittest.mock import AsyncMock, patch
from pathlib import Path

from tools.resource_evidence import go_resource_findings, java_resource_findings, js_resource_findings
from tools.contract_repairs import go_format_integer_patch, go_reader_resource_patch, java_reader_resource_patch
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

    def test_unreachable_or_uninvoked_cleanup_is_not_clearance(self):
        source = 'function bind(target, cb) {\n target.addEventListener("ready", cb);\n CLEANUP\n}'
        call = 'target.removeEventListener("ready", cb)'
        for cleanup in (
            f'if (false) {{ {call}; }}',
            f'function unused() {{ {call}; }}',
            f'return () => {{ if (false) {call}; }};',
            f'return () => {{ return; {call}; }};',
            f'return\n () => {{ {call}; }};',
            f'return () => {{ const unused = () => {call}; }};',
            f'return () => {{ {call}; }}; // valid disposer',
        ):
            findings = list(js_resource_findings(source.replace("CLEANUP", cleanup)))
            self.assertEqual(len(findings), 0 if "valid disposer" in cleanup else 1, cleanup)
        for cleanup in (f'{call};', f'return () => {call};'):
            self.assertEqual(list(js_resource_findings(source.replace("CLEANUP", cleanup))), [])
        self.assertEqual(len(list(js_resource_findings(source.replace('target.addEventListener', 'return target.addEventListener').replace("CLEANUP", f'{call};')))), 1)
        timer = 'function start(clock, cb) { const id = clock.setInterval(cb, 1); CLEANUP }'
        for cleanup in ('if (false) clock.clearInterval(id);',
                        'return () => { return; clock.clearInterval(id); };',
                        'function unused() { clock.clearInterval(id); }'):
            self.assertEqual(len(list(js_resource_findings(timer.replace("CLEANUP", cleanup)))), 1)
        self.assertEqual(list(js_resource_findings(timer.replace("CLEANUP", "return () => clock.clearInterval(id);"))), [])

    def test_java_conditional_and_unreachable_close_not_clearance(self):
        source = 'class A { void read() throws Exception { FileReader reader = new FileReader("x"); CLEANUP } }'
        for cleanup in ('if (false) { reader.close(); }',
                        'return; reader.close();',
                        'if (flag) return; reader.close();',
                        'try { use(reader); } finally { if (flag) reader.close(); }'):
            self.assertEqual(len(list(java_resource_findings(source.replace("CLEANUP", cleanup)))), 1)
        for cleanup in ('reader.close();', 'try { use(reader); } finally { reader.close(); }'):
            self.assertEqual(list(java_resource_findings(source.replace("CLEANUP", cleanup))), [])

    def test_go_defer_requires_success_path_and_matching_handle(self):
        source = """func read(path string) error {
    file, err := os.Open(path)
    if err != nil {
        return err
    }
    CLEANUP
    return nil
}"""
        for cleanup in (
            "if flag {\n        defer file.Close()\n    }",
            "return nil\n    defer file.Close()",
            "defer other.Close()",
            "/*\n    defer file.Close()\n    */",
            "func() {\n        defer file.Close()\n    }",
            "if flag { return nil }\n    defer file.Close()",
            "label: defer file.Close()",
            "}\nfunc another() {\n    defer file.Close()",
        ):
            with self.subTest(cleanup=cleanup):
                self.assertEqual(len(list(go_resource_findings(source.replace("CLEANUP", cleanup)))), 1)
        self.assertEqual(list(go_resource_findings(source.replace("CLEANUP", "defer file.Close()"))), [])
        delayed = source.replace("CLEANUP", "defer file.Close()").replace("if err != nil {", "if err != nil {\n\n\n")
        self.assertEqual(list(go_resource_findings(delayed)), [])
        self.assertEqual(list(go_resource_findings(delayed.replace("\n", "\r\n"))), [])

    def test_go_multiline_calls_and_http_response_cleanup(self):
        source = """func fetch(url string) error {
    response, err := http.Get(
        url,
    )
    if err != nil { return err }
    defer response.Body.Close()
    return nil
}"""
        self.assertEqual(list(go_resource_findings(source)), [])
        findings = list(go_resource_findings(source.replace("response.Body.Close()", "response.Close()")))
        self.assertEqual(len(findings), 1)
        self.assertIn("response.Body.Close()", findings[0]["issue"])
        self.assertEqual(findings[0]["line"], 2)

    def test_go_comments_and_raw_literals_are_not_resource_evidence(self):
        source = '/* file, err := os.Open(path) */\nvar example = `file, err := os.Open(path)`'
        self.assertEqual(list(go_resource_findings(source)), [])
        source = 'func read() {\n file, err := os.Open(path)\n text := `\n defer file.Close()\n `\n}'
        self.assertEqual(len(list(go_resource_findings(source))), 1)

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


class GoReaderRepairTests(unittest.TestCase):
    SOURCE = """package sample

import (
    "io"
    "os"
)

func loadText(filename string) (string, error) {
    handle, failure := os.Open(filename)
    if failure != nil {
        return "", failure
    }
    payload, failure := io.ReadAll(handle)
    return string(payload), failure
}
"""
    FINDING = {"file": "source.go", "tool": "go_leak_detector",
               "symbol": "loadText", "line": 9}

    def test_cleanup_is_the_only_change_and_preserves_partial_read_result(self):
        candidate = go_reader_resource_patch(self.SOURCE, self.FINDING)
        expected = self.SOURCE.replace("    payload, failure :=", "    defer handle.Close()\n    payload, failure :=")
        with tempfile.TemporaryDirectory() as repo:
            path = Path(repo, "source.go")
            path.write_text(self.SOURCE)
            self.assertIsNotNone(candidate)
            self.assertTrue(apply_patch(candidate, repo, path.name)["success"])
            self.assertEqual(path.read_text(), expected)
            # No rewrite to return "", failure when ReadAll returns partial bytes.
            self.assertEqual(path.read_text().replace("    defer handle.Close()\n", ""), self.SOURCE)
        self.assertIsNone(go_reader_resource_patch(expected, self.FINDING))
        self.assertIsNotNone(go_reader_resource_patch(self.SOURCE.replace("    ", "\t"), self.FINDING))
        self.assertIsNotNone(go_reader_resource_patch(self.SOURCE.replace("func loadText", "// shifted\nfunc loadText"), self.FINDING))

    def test_abstains_for_unproved_ownership_or_imports(self):
        for source in (
            self.SOURCE.replace('    "os"', '    custom "os"'),
            self.SOURCE.replace('    "io"', '    . "io"'),
            self.SOURCE.replace("if failure != nil", "if failure == nil"),
            self.SOURCE.replace("return string(payload), failure", "return useHandle(handle), failure"),
            self.SOURCE.replace("    payload, failure :=", "    defer handle.Close()\n    payload, failure :="),
            self.SOURCE.replace("func loadText", "/*\nfunc loadText") + "*/",
            self.SOURCE.replace("func loadText", "var snippet = `\nfunc loadText") + "`",
            self.SOURCE + self.SOURCE[self.SOURCE.index("func loadText"):],
        ):
            with self.subTest(source=source):
                self.assertIsNone(go_reader_resource_patch(source, self.FINDING))
        self.assertIsNone(go_reader_resource_patch(self.SOURCE, {**self.FINDING, "tool": "llm"}))
        self.assertIsNone(go_reader_resource_patch(self.SOURCE, {**self.FINDING, "symbol": "unknown"}))


class GoReaderGeneratorTests(unittest.IsolatedAsyncioTestCase):
    async def test_generation_preserves_return_contract_without_llm(self):
        from agents.code_generator import agent_code_generator
        source = GoReaderRepairTests.SOURCE
        finding = GoReaderRepairTests.FINDING
        with tempfile.TemporaryDirectory() as repo:
            target = Path(repo, finding["file"])
            target.write_text(source)
            state = {
                "repo_local_path": repo,
                "repair_plan": [{"issue_id": 1, "status": "approved", "risk_level": "low-risk"}],
                "investigated_issues": [{"id": 1, "affected_files": [target.name], "original_finding": finding}],
            }
            with patch("agents.code_generator.GROQ_API_KEYS", ["test"]), patch(
                "agents.code_generator.invoke_llm", AsyncMock()
            ) as llm:
                result = await agent_code_generator(state)
            llm.assert_not_called()
            self.assertEqual(len(result["patches"]), 1)
            self.assertTrue(result["patches"][0]["applied"])
            self.assertEqual(target.read_text().replace("    defer handle.Close()\n", ""), source)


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
