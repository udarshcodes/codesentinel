from unittest.mock import patch
import pytest
from agents.static_analysis import agent_static_analysis
from agents.bug_investigator import agent_bug_investigator


@pytest.mark.asyncio
async def test_python_dead_code_checks_cross_module_and_dynamic_references(tmp_path):
    import json
    (tmp_path / 'helpers.py').write_text(
        'def direct(): pass\ndef aliased(): pass\ndef qualified(): pass\n'
        'def callback(): pass\ndef exported(): pass\ndef unreachable(): pass\n'
        'class Service:\n    def public_method(self): pass\n'
        '__all__ = ["exported"]\n')
    (tmp_path / 'main.py').write_text(
        'from helpers import direct, aliased as other\nimport helpers\n'
        'direct()\nother()\nhelpers.qualified()\ngetattr(helpers, "callback")()\n')
    def report(command, **kwargs):
        output = {'results': []} if command[0] in ('semgrep', 'bandit') else []
        return {'status': 'SUCCESS', 'stdout': json.dumps(output), 'stderr': '', 'returncode': 0}
    with patch('agents.static_analysis.run_sandboxed_subprocess', side_effect=report):
        result = await agent_static_analysis({'repo_local_path': str(tmp_path)})
    dead = [f for f in result['static_findings'] if f.get('tool') == 'dead_code_detector']
    assert len(dead) == 1
    assert "'unreachable'" in dead[0]['issue']


@pytest.mark.asyncio
async def test_normal_test_assertions_and_public_lm_studio_placeholder_are_not_security_repairs(tmp_path):
    (tmp_path / 'test_app.py').write_text('def test_example():\n    assert True\n')
    (tmp_path / 'app.py').write_text('assert user_is_allowed\napi_key="lm-studio"\n')
    (tmp_path / 'secret.py').write_text('api_key="synthetic-test-secret-value"\n')
    def report(cmd, **kwargs):
        import json
        bandit = [{'filename': filename, 'test_id': 'B101', 'issue_text': 'Use of assert detected', 'issue_severity': 'LOW'} for filename in ('test_app.py', 'app.py')]
        output = {'results': bandit} if cmd[0] == 'bandit' else {'results': []}
        return {'status': 'SUCCESS', 'stdout': json.dumps(output) if cmd[0] in ('semgrep', 'bandit') else '[]' if cmd[0] == 'pylint' else '', 'stderr': '', 'returncode': 0}
    with patch.dict('os.environ', {'ENABLE_SONAR_SCAN': '0'}), patch('agents.static_analysis.run_sandboxed_subprocess', side_effect=report):
        result = await agent_static_analysis({'repo_local_path': str(tmp_path)})
    security = result['static_findings']
    assert not any(f.get('rule') == 'B101' and f['file'] == 'test_app.py' for f in security)
    assert any(f.get('rule') == 'B101' and f['file'] == 'app.py' for f in security)
    assert not any(f.get('tool') == 'secrets_scanner' and f['file'] == 'app.py' for f in security)
    assert any(f.get('tool') == 'secrets_scanner' and f['file'] == 'secret.py' for f in security)


@pytest.mark.asyncio
async def test_investigation_records_dismissals_and_preserves_critical_scanner_severity(tmp_path):
    (tmp_path / 'app.py').write_text('value = 1\n')
    findings = [{'file': 'app.py', 'issue': 'placeholder', 'severity': 'low'}, {'file': 'app.py', 'issue': 'real issue', 'severity': 'CRITICAL'}]
    responses = [{'decision': 'dismiss', 'reason': 'This is a public placeholder value.'}, {'id': 999, 'severity': 'high', 'description': 'real issue', 'affected_files': ['app.py']}]
    with patch('agents.bug_investigator.GROQ_API_KEYS', ['test']), patch('agents.bug_investigator.query_similar_fixes', return_value=[]), patch('agents.bug_investigator.query_codebase', return_value=[]), patch('agents.bug_investigator.invoke_llm', side_effect=responses):
        result = await agent_bug_investigator({'repo_local_path': str(tmp_path), 'repo_url': 'test', 'static_findings': findings})
    assert len(result['dismissed_findings']) == 1
    assert result['investigated_issues'][0]['severity'] == 'critical'
    assert result['investigated_issues'][0]['id'] == 1


@pytest.mark.asyncio
async def test_every_raw_finding_has_a_recorded_outcome(tmp_path):
    from unittest.mock import AsyncMock
    from tools.pipeline_outcome import pipeline_outcome
    from agents.repair_planner import agent_repair_planner
    findings = [
        {"file": "app.py", "issue": "Public placeholder"},
        {"file": "app.py", "issue": "Unusable response"},
        {"file": "app.py", "issue": "Failed request"},
        {"file": "style.css", "issue": "Quality advisory", "tool": "css_quality_checker"},
    ]
    responses = [{"decision": "dismiss", "reason": "Public placeholder"}, {}, RuntimeError("provider failure")]
    with patch("agents.bug_investigator.GROQ_API_KEYS", ["test"]), \
         patch("agents.bug_investigator.query_codebase", return_value=[]), \
         patch("agents.bug_investigator.retrieve_worker_memory", new=AsyncMock(return_value={})), \
         patch("agents.bug_investigator.invoke_llm", side_effect=responses):
        result = await agent_bug_investigator({"repo_local_path": str(tmp_path), "static_findings": findings})
    assert [item["finding_index"] for item in result["dismissed_findings"]] == [0]
    assert [item["finding_index"] for item in result["uninvestigated_findings"]] == [1, 2]
    assert [item["id"] for item in result["investigated_issues"]] == [3]
    plan = await agent_repair_planner(result)
    assert not plan["repair_plan"]
    assert "could not be investigated" in plan["pr_error"]
    assert pipeline_outcome({**result, **plan}) == "NEEDS_REVIEW"


@pytest.mark.asyncio
async def test_missing_credentials_do_not_silently_drop_findings(tmp_path):
    findings = [{"issue": "Needs investigation"}, {"issue": "CSS quality", "tool": "css_quality_checker"}]
    with patch("agents.bug_investigator.GROQ_API_KEYS", []):
        result = await agent_bug_investigator({"repo_local_path": str(tmp_path), "static_findings": findings})
    assert result["uninvestigated_findings"][0]["finding"] == findings[0]
    assert result["investigated_issues"][0]["original_finding"] == findings[1]
