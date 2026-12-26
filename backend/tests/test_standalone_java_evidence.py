"""Standalone Java baseline, immutable test contracts and validation coverage."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from tools.contract_repairs import java_string_content_patch
from tools.test_evidence import (
    collect_baseline_evidence, enrich_findings, failed_patch_ids,
    is_test_file, standalone_java_suites, suite_failure_targets,
)

SOURCE = '''public class Formatter {
    public static boolean blank(String text) {
        return text == "";
    }
    public static boolean other(String text) {
        return text != null;
    }
}
'''
TEST = '''public class FormatterTest {
    public static void main(String[] args) {
        if (!Formatter.blank(new String(new char[0]))) {
            throw new AssertionError("Expected value equality");
        }
    }
}
'''
FAILURE = ('Exception in thread "main" java.lang.AssertionError: Expected value equality\n'
           '\tat FormatterTest.main(FormatterTest.java:4)\n')
LABEL = 'Java (java/FormatterTest.java)'


class StandaloneJavaEvidence(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        (self.repo / 'java').mkdir()
        self.source = self.repo / 'java/Formatter.java'
        self.test = self.repo / 'java/FormatterTest.java'
        self.source.write_text(SOURCE)
        self.test.write_text(TEST)

    def test_discovery_uses_fixed_script_positional_paths_and_protected_tests(self):
        label, command = standalone_java_suites(str(self.repo))[0]
        self.assertEqual(label, LABEL)
        self.assertEqual(command[:2], ['sh', '-c'])
        self.assertEqual(command[-3:], ['./java/Formatter.java', './java/FormatterTest.java', 'FormatterTest'])
        self.assertIn('-proc:none', command[2])
        self.assertTrue(is_test_file('java/FormatterTest.java'))
        self.assertFalse(is_test_file('java/Formatter.java'))
        (self.repo / 'java/pom.xml').write_text('<project/>')
        self.assertEqual(standalone_java_suites(str(self.repo)), [])

    def test_failed_assertion_maps_only_direct_implementation_and_repairs_value_equality(self):
        findings = enrich_findings(str(self.repo), [], FAILURE, LABEL)
        self.assertEqual(len(findings), 1)
        finding = findings[0]
        self.assertEqual((finding['tool'], finding['file'], finding['symbol']),
                         ('java_test_baseline', 'java/Formatter.java', 'blank'))
        self.assertIn('return "".equals(text);', java_string_content_patch(SOURCE, finding))
        self.assertIsNone(java_string_content_patch(SOURCE.replace('==', '!='), finding))
        self.assertIsNone(java_string_content_patch(SOURCE, {**finding, 'test_evidence': {}}))
        issues = [{'id': 1, 'original_finding': finding},
                  {'id': 2, 'original_finding': {'symbol': 'other'}}]
        patches = [{'patch_id': i, 'file': 'java/Formatter.java'} for i in (1, 2)]
        self.assertEqual(failed_patch_ids(str(self.repo), FAILURE, patches, issues, LABEL), [1])
        self.assertEqual(suite_failure_targets(str(self.repo), FAILURE.replace(':4)', ':99)'), LABEL), [])
        self.assertEqual(suite_failure_targets(str(self.repo), FAILURE.replace('AssertionError', 'NullPointerException'), LABEL), [])
        self.test.write_text(TEST.replace('!Formatter.blank(', 'Formatter.other("") && !Formatter.blank('))
        self.assertEqual(suite_failure_targets(str(self.repo), FAILURE, LABEL), [])

    def test_discovery_rejects_symlinks_and_unsupported_tests(self):
        self.test.unlink()
        self.test.symlink_to(self.source)
        self.assertEqual(standalone_java_suites(str(self.repo)), [])
        self.test.unlink()
        self.test.write_text(TEST.replace('public static void main', 'public void main'))
        self.assertEqual(standalone_java_suites(str(self.repo)), [])

    def test_baseline_reports_unavailable_and_not_passed_without_jdk(self):
        with patch('tools.sandbox_runner.run_sandboxed_subprocess', return_value={
            'status': 'FAILED', 'returncode': 127, 'stderr': ''
        }) as runner:
            result = collect_baseline_evidence(str(self.repo), [], [])
        self.assertEqual(result['baseline_test_status'], 'UNAVAILABLE')
        self.assertTrue(runner.call_args.kwargs['read_only_repo'])
        self.assertEqual(result['static_findings'], [])

    def test_baseline_executes_java_even_with_other_manifests(self):
        (self.repo / 'go.mod').write_text('module example.invalid/test\n')
        def run(command, **kwargs):
            self.assertTrue(kwargs['read_only_repo'])
            return {'status': 'FAILED', 'stdout': FAILURE} if command[0] == 'sh' else {'status': 'SUCCESS'}
        with patch('tools.sandbox_runner.run_sandboxed_subprocess', side_effect=run):
            result = collect_baseline_evidence(str(self.repo), [], [])
        self.assertEqual(result['baseline_test_status'], 'FAILED')
        self.assertEqual(result['static_findings'][0]['tool'], 'java_test_baseline')


class JavaValidatorEvidence(unittest.IsolatedAsyncioTestCase):
    async def test_generator_uses_evidence_without_editing_test(self):
        from agents.code_generator import agent_code_generator
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / 'java').mkdir()
            implementation = repo / 'java/Formatter.java'
            test = repo / 'java/FormatterTest.java'
            implementation.write_text(SOURCE)
            test.write_text(TEST)
            finding = enrich_findings(directory, [], FAILURE, LABEL)[0]
            original_test = test.read_bytes()
            with patch('agents.code_generator.GROQ_API_KEYS', ['test']), patch(
                    'agents.code_generator.invoke_llm', AsyncMock()) as llm:
                result = await agent_code_generator({
                    'repo_local_path': directory, 'investigated_issues': [
                        {'id': 1, 'affected_files': [finding['file']], 'original_finding': finding},
                        {'id': 2, 'affected_files': ['java/FormatterTest.java']}],
                    'repair_plan': [{'issue_id': 1, 'risk_level': 'low-risk'},
                                    {'issue_id': 2, 'risk_level': 'low-risk'}]})
            llm.assert_not_called()
            self.assertTrue(result['patches'][0]['applied'])
            self.assertEqual(len(result['patches']), 1)
            self.assertIn('return "".equals(text);', implementation.read_text())
            self.assertEqual(test.read_bytes(), original_test)

    async def test_final_validation_blocks_java_failure_and_reports_success_after_repair(self):
        from agents.validator import agent_validator
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / 'java').mkdir()
            (repo / 'java/Formatter.java').write_text(SOURCE)
            (repo / 'java/FormatterTest.java').write_text(TEST)
            finding = enrich_findings(directory, [], FAILURE, LABEL)[0]
            state = {'repo_local_path': directory,
                     'patches': [{'patch_id': 1, 'file': finding['file'], 'applied': True}],
                     'investigated_issues': [{'id': 1, 'original_finding': finding}]}
            for status in ('FAILED', 'SUCCESS', 'UNAVAILABLE'):
                def run(command, **kwargs):
                    if command[0] == 'sh':
                        self.assertTrue(kwargs['read_only_repo'])
                        return {'status': status, 'stdout': '', 'stderr': FAILURE if status == 'FAILED' else ''}
                    return {'status': 'SUCCESS', 'stderr': '', 'stdout': ''}
                with patch('agents.validator.run_sandboxed_subprocess', side_effect=run), patch(
                        'tools.project_dependencies.prepare_python_dependencies', return_value={'status': 'ready'}):
                    result = await agent_validator(state)
                latest = result['validation_results'][-1]
                self.assertEqual(latest['test_suites'][0]['name'], LABEL)
                self.assertEqual(latest['test_suites'][0]['status'], status)
                self.assertEqual(latest['passed'], status == 'SUCCESS')
                self.assertEqual(latest['failed_issue_ids'], [1] if status == 'FAILED' else [])
