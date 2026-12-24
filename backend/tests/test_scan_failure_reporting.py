from unittest.mock import AsyncMock, patch

import httpx
import pytest
from agents.static_analysis import agent_static_analysis
from tools.osv_client import batch_query_osv


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [
    httpx.Response(503),
    httpx.Response(200, json={"results": []}),
])
async def test_osv_unavailable_or_incomplete_is_not_clean(response):
    with patch("httpx.AsyncClient.post", new=AsyncMock(return_value=response)):
        result = await batch_query_osv([{"name": "requests", "version": "2.32.3", "ecosystem": "PyPI"}])
    assert result is None


@pytest.mark.asyncio
async def test_failed_scanner_without_report_is_not_clean(tmp_path):
    with patch("agents.static_analysis.run_sandboxed_subprocess", return_value={
        "status": "FAILED", "stdout": "", "stderr": "Configuration could not load", "returncode": 2
    }):
        result = await agent_static_analysis({"repo_local_path": str(tmp_path)})
    assert result["scanners_failed"] is True


@pytest.mark.asyncio
async def test_incomplete_scan_cannot_verify_a_patch(tmp_path):
    from agents.security_verifier import agent_security_verifier
    with patch("agents.security_verifier.agent_static_analysis", new=AsyncMock(return_value={
        "static_findings": [], "scanners_failed": True
    })):
        result = await agent_security_verifier({
            "repo_local_path": str(tmp_path), "validation_results": [{"passed": True}],
            "patches": [{"file": "app.py", "applied": True}]
        })
    assert result["security_verified"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize('category,verified', [('quality', True), ('security', False), ('', False)])
async def test_security_gate_distinguishes_style_from_security_findings(tmp_path, category, verified):
    from agents.security_verifier import agent_security_verifier
    finding = {'file': 'app.py', 'category': category, 'issue': 'Existing finding'}
    with patch('agents.security_verifier.agent_static_analysis', new=AsyncMock(return_value={
        'static_findings': [finding], 'scanners_failed': False
    })):
        result = await agent_security_verifier({
            'repo_local_path': str(tmp_path), 'validation_results': [{'passed': True}],
            'patches': [{'file': 'app.py', 'applied': True}]
        })
    assert result['security_verified'] is verified


@pytest.mark.asyncio
async def test_function_length_heuristic_stays_visible_without_automatic_refactor(tmp_path):
    from agents.bug_investigator import agent_bug_investigator
    finding = {'tool': 'long_method_detector', 'file': 'app.py', 'category': 'quality',
               'severity': 'LOW', 'issue': 'Function exceeds the heuristic length limit'}
    with patch('agents.bug_investigator.GROQ_API_KEYS', ['test']), patch('agents.bug_investigator.context_cache.get', return_value=None), patch('agents.bug_investigator.invoke_llm', new=AsyncMock()) as llm:
        result = await agent_bug_investigator({'repo_local_path': str(tmp_path), 'static_findings': [finding]})
    llm.assert_not_called()
    assert result['investigated_issues'][0]['remediation_mode'] == 'manual_review'


@pytest.mark.asyncio
async def test_go_vet_findings_are_not_infrastructure_errors(tmp_path):
    (tmp_path / "go.mod").write_text("module example\n")
    (tmp_path / "example.go").write_text("package example\n")
    def report(cmd, **kwargs):
        if cmd == ["go", "vet", "./..."]:
            return {"status": "FAILED", "returncode": 1, "stdout": "",
                    "stderr": "# example\n./example.go:1:2: fmt.Printf format mismatch\n"}
        return {"status": "SUCCESS", "returncode": 0, "stdout": '{"results":[]}', "stderr": ""}
    with patch("agents.static_analysis.run_sandboxed_subprocess", side_effect=report):
        result = await agent_static_analysis({"repo_local_path": str(tmp_path)})
    assert not result["scanners_failed"]
    assert any(f["tool"] == "go_vet" and f["file"] == "example.go" for f in result["static_findings"])


@pytest.mark.asyncio
async def test_missing_clippy_reports_coverage_and_preserves_residual_findings(tmp_path):
    from agents.security_verifier import agent_security_verifier
    from orchestrator import OrchestratorAgent
    (tmp_path / "Cargo.toml").write_text('[package]\nname="example"\n')
    def report(cmd, **kwargs):
        if cmd[0:2] == ["cargo", "clippy"]:
            return {"status": "FAILED", "returncode": 1, "stdout": "",
                    "stderr": "error: 'cargo-clippy' is not installed for the toolchain '1.75.0-x86_64-unknown-linux-gnu'"}
        return {"status": "SUCCESS", "returncode": 0, "stdout": '{"results":[]}', "stderr": ""}
    with patch("agents.static_analysis.run_sandboxed_subprocess", side_effect=report):
        scan = await agent_static_analysis({"repo_local_path": str(tmp_path)})
    assert scan["scanners_failed"]
    assert any("Clippy is missing" in f["issue"] for f in scan["scanner_failures"])
    scan["static_findings"].append({"file": "lib.rs", "category": "security", "issue": "Residual vulnerability"})
    with patch("agents.security_verifier.agent_static_analysis", new=AsyncMock(return_value=scan)):
        result = await agent_security_verifier({
            "repo_local_path": str(tmp_path), "validation_results": [{"passed": True}],
            "patches": [{"file": "lib.rs", "applied": True}]
        })
    assert not result["security_verified"]
    assert result["security_infrastructure_error"]
    assert any(f.get("kind") == "scanner_failure" for f in result["security_retry_context"])
    assert any(f["issue"] == "Residual vulnerability" for f in result["security_retry_context"])
    assert OrchestratorAgent.route_after_security(result) == "pr_author"


@pytest.mark.asyncio
@pytest.mark.parametrize("rule,verified", [("B404", True), ("B603", False), ("B602", False)])
async def test_import_notice_does_not_suppress_call_level_security_findings(tmp_path, rule, verified):
    from agents.security_verifier import agent_security_verifier
    finding = {"file": "app.py", "tool": "bandit", "rule": rule, "severity": "LOW", "category": "security"}
    with patch("agents.security_verifier.agent_static_analysis", new=AsyncMock(return_value={"static_findings": [finding]})):
        result = await agent_security_verifier({
            "repo_local_path": str(tmp_path), "validation_results": [{"passed": True}],
            "patches": [{"file": "app.py", "applied": True}]
        })
    assert result["security_verified"] is verified


@pytest.mark.asyncio
async def test_partial_validation_rescans_untouched_security_findings(tmp_path):
    from agents.security_verifier import agent_security_verifier
    from orchestrator import OrchestratorAgent
    finding = {"file": "unmodified.py", "category": "security", "tool": "bandit", "rule": "B602", "issue": "Unsafe shell execution"}
    with patch("agents.security_verifier.agent_static_analysis", new=AsyncMock(return_value={"static_findings": [finding]})) as scan:
        result = await agent_security_verifier({"repo_local_path": str(tmp_path), "patches": [{"file": "app.py", "applied": True}],
            "validation_results": [{"passed": False, "workspace_validated": True}]})
    scan.assert_awaited_once()
    assert not result["security_verified"]
    assert finding in result["security_retry_context"]
    assert OrchestratorAgent.route_after_security(result) == "pr_author"


@pytest.mark.asyncio
async def test_real_execution_sink_cannot_be_dismissed_as_unused_demo(tmp_path):
    from agents.bug_investigator import agent_bug_investigator
    (tmp_path / "app.py").write_text("import subprocess\ndef label(value):\n    return subprocess.run(value, shell=True)\n")
    f = {"file": "app.py", "line": 3, "tool": "bandit", "rule": "B602", "category": "security", "severity": "HIGH", "issue": "Unsafe shell execution"}
    with patch("agents.bug_investigator.GROQ_API_KEYS", ["test"]), patch("agents.bug_investigator.invoke_llm", new=AsyncMock(return_value={"decision": "dismiss", "reason": "unused demo"})) as llm:
        result = await agent_bug_investigator({"repo_local_path": str(tmp_path), "static_findings": [f]})
    llm.assert_not_called()
    assert not result["dismissed_findings"]
    assert result["investigated_issues"][0]["category"] == "security"


@pytest.mark.asyncio
async def test_clippy_summary_is_not_a_source_finding(tmp_path):
    import json
    (tmp_path / "Cargo.toml").write_text('[package]\nname="example"\n')
    (tmp_path / "lib.rs").write_text("fn unused() {}\n")
    outputs = [
        {"reason": "compiler-message", "message": {"level": "warning", "message": "1 warning emitted", "spans": []}},
        {"reason": "compiler-message", "message": {"level": "warning", "message": "function unused", "code": {"code": "dead_code"},
          "spans": [{"is_primary": True, "file_name": "lib.rs", "line_start": 1}]}},
    ]
    def report(cmd, **kwargs):
        output = "\n".join(json.dumps(v) for v in outputs) if cmd[:2] == ["cargo", "clippy"] else '{"results":[]}'
        return {"status": "SUCCESS", "returncode": 0, "stdout": output, "stderr": ""}
    with patch("agents.static_analysis.run_sandboxed_subprocess", side_effect=report):
        result = await agent_static_analysis({"repo_local_path": str(tmp_path)})
    clippy = [f for f in result["static_findings"] if f["tool"] == "cargo_clippy"]
    assert len(clippy) == 1 and clippy[0]["file"] == "lib.rs" and clippy[0]["rule"] == "dead_code"
