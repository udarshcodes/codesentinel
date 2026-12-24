"""Regressions for security findings and retries observed on polyglot repositories."""
from unittest.mock import AsyncMock, patch

import pytest

from tools.regex_evidence import python_redos_lines, simple_redos_patch
from tools.patch_applier import apply_patch
from tools.remediations import introduces_legacy_ast_api


def test_regex_evidence_and_narrow_repair(tmp_path):
    source = '''import re
# (b+)+
def matches(text):
    return re.fullmatch(r"(a+)+", text) is not None
def captures(text):
    return re.fullmatch(r"(b+)+", text)
pattern = "(c+)+"
'''
    assert python_redos_lines(source) == ([4, 6], [7])
    assert simple_redos_patch(source, "captures") is None
    proposal = simple_redos_patch(source, "matches", 100)
    assert proposal
    target = tmp_path / "app.py"
    target.write_text(source)
    assert apply_patch(proposal, str(tmp_path), "app.py")["success"]
    updated = target.read_text()
    assert python_redos_lines(updated) == ([6], [7])
    import ast
    import re
    matches = next(node for node in ast.parse(updated).body
                   if isinstance(node, ast.FunctionDef) and node.name == "matches")
    calls = [node for node in ast.walk(matches) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Attribute) and node.func.attr == "fullmatch"]
    assert len(calls) == 1
    pattern = calls[0].args[0].value
    assert pattern == "(a+)"
    for value in ("", "a", "aa", "ab", "abc", "a\n", "A"):
        assert bool(re.fullmatch(pattern, value)) == bool(re.fullmatch(r"(a+)+", value))
    assert 'return re.fullmatch(r"(b+)+", text)' in updated


def test_deprecated_ast_references_are_not_introduced():
    before = "import ast as a\ndef parse(n):\n    return isinstance(n, a.Constant)\n"
    after = before + "def old(n):\n    return isinstance(n, a.Num)\n"
    assert introduces_legacy_ast_api("app.py", before, after)
    assert not introduces_legacy_ast_api("app.py", after, after)
    assert not introduces_legacy_ast_api("app.py", before, before + "# a.Num\n")


@pytest.mark.asyncio
async def test_redos_cannot_be_dismissed_and_has_planner_fallback(tmp_path):
    from agents.bug_investigator import agent_bug_investigator
    from agents.repair_planner import agent_repair_planner
    (tmp_path / "app.py").write_text('import re\ndef check(text):\n    return re.fullmatch(r"(a+)+", text) is not None\n')
    finding = {"file": "app.py", "line": 3, "tool": "redos_checker", "rule": "nested-quantifiers",
               "category": "security", "severity": "HIGH", "issue": "Nested quantifiers"}
    with patch("agents.bug_investigator.invoke_llm", new=AsyncMock(return_value={"decision": "dismiss", "reason": "demo"})) as llm:
        result = await agent_bug_investigator({"repo_local_path": str(tmp_path), "static_findings": [finding]})
    llm.assert_not_called()
    assert not result["dismissed_findings"]
    assert result["investigated_issues"][0]["original_finding"]["symbol"] == "check"
    with patch("agents.repair_planner.GROQ_API_KEYS", ["test"]), patch("agents.repair_planner.invoke_llm", new=AsyncMock(return_value=[])):
        plan = await agent_repair_planner(result)
    assert len(plan["repair_plan"]) == 1
    assert "regex" in plan["repair_plan"][0]["proposed_action"]


@pytest.mark.asyncio
async def test_security_retry_tracks_new_subprocess_rule_and_deduplicates_password(tmp_path):
    from agents.security_verifier import agent_security_verifier
    (tmp_path / "app.py").write_text(
        'import subprocess\n\ndef label(text):\n    return subprocess.run(["echo", text])\n\n'
        'def other(text):\n    return subprocess.run(["echo", text])\n\n'
        'def settings():\n    password = "not-used-in-test"\n    return password\n')
    def f(rule, line, tool="bandit", issue="Unsafe subprocess"):
        return {"file": "app.py", "line": line, "rule": rule, "tool": tool,
                "category": "security", "severity": "HIGH", "issue": issue}
    shell = {**f("B602", 2), "symbol": "label"}
    unrelated = {**f("B602", 8), "symbol": "third"}
    scan = {"static_findings": [f("B607", 4), f("B607", 7),
                               f("B105", 10, issue="Possible hardcoded password (value redacted)."),
                               f("", 10, "secrets_scanner", "Hardcoded password detected on line 10.")]}
    with patch("agents.security_verifier.agent_static_analysis", new=AsyncMock(return_value=scan)):
        result = await agent_security_verifier({
            "repo_local_path": str(tmp_path), "validation_results": [{"passed": True}],
            "patches": [{"file": "app.py", "patch_id": 1, "applied": True}],
            "repair_plan": [{"issue_id": 1}, {"issue_id": 2}],
            "investigated_issues": [{"id": 1, "original_finding": shell}, {"id": 2, "original_finding": unrelated}],
        })
    assert not result["security_verified"]
    assert result["security_retry_issue_ids"] == [1]
    assert len(result["security_retry_context"]) == 3
    assert any(finding.get("related_findings") for finding in result["security_retry_context"])


@pytest.mark.asyncio
async def test_credential_evidence_requires_review_without_llm_dismissal(tmp_path):
    from agents.bug_investigator import agent_bug_investigator
    from tools.pipeline_outcome import has_unresolved_advisories
    finding = {"file": "app.py", "line": 3, "tool": "bandit", "rule": "B324",
               "category": "security", "severity": "HIGH", "issue": "Weak digest"}
    with patch("agents.bug_investigator.invoke_llm", new=AsyncMock(return_value={"decision": "dismiss", "reason": "demo"})) as llm:
        result = await agent_bug_investigator({"repo_local_path": str(tmp_path), "static_findings": [finding]})
    llm.assert_not_called()
    assert not result["dismissed_findings"]
    assert result["investigated_issues"][0]["review_required"]
    assert has_unresolved_advisories(result)


@pytest.mark.asyncio
async def test_bandit_password_report_redacts_value_and_keeps_distinct_same_line_rules(tmp_path):
    import json
    from agents.static_analysis import agent_static_analysis
    (tmp_path / "app.py").write_text('password = "fixture-value-that-must-not-appear"\n')

    def report(cmd, **kwargs):
        entries = [
            {"filename": "app.py", "line_number": 1, "test_id": "B105",
             "issue_text": "Possible hardcoded password: 'fixture-value-that-must-not-appear'"},
            {"filename": "app.py", "line_number": 1, "test_id": "B106",
             "issue_text": "Possible hardcoded password: 'fixture-value-that-must-not-appear'"},
        ]
        output = {"results": entries if cmd[0] == "bandit" else []} if cmd[0] in {"bandit", "semgrep"} else []
        return {"status": "SUCCESS", "stdout": json.dumps(output), "stderr": "", "returncode": 0}

    with patch("agents.static_analysis.run_sandboxed_subprocess", side_effect=report):
        result = await agent_static_analysis({"repo_local_path": str(tmp_path)})
    assert {f["rule"] for f in result["static_findings"] if f["tool"] == "bandit"} == {"B105", "B106"}
    assert "fixture-value-that-must-not-appear" not in json.dumps(result["static_findings"])


@pytest.mark.asyncio
async def test_manual_security_review_cannot_be_cleared_by_clean_rescan(tmp_path):
    from agents.security_verifier import agent_security_verifier
    (tmp_path / "app.py").write_text("def value():\n    return 1\n")
    state = {
        "repo_local_path": str(tmp_path),
        "validation_results": [{"passed": True}],
        "patches": [{"file": "app.py", "patch_id": 1, "applied": True}],
        "repair_plan": [{"issue_id": 1}],
        "investigated_issues": [{"id": 2, "category": "security", "severity": "HIGH",
                                 "remediation_mode": "manual_review", "review_required": True,
                                 "description": "Credential digest requires review",
                                 "original_finding": {"file": "app.py", "line": 2, "symbol": "value", "rule": "B324"}}],
    }
    with patch("agents.security_verifier.agent_static_analysis", new=AsyncMock(return_value={"static_findings": []})):
        result = await agent_security_verifier(state)
    assert not result["security_verified"]
    assert not result["security_retryable"]
    assert result["security_retry_context"][0]["kind"] == "manual_review"


def test_pr_description_prioritizes_manual_blockers_over_advisories():
    from agents.pr_author import describe_manual_findings
    issues = [{"severity": "LOW", "remediation_mode": "manual_review", "description": f"Advisory {i}"}
              for i in range(30)]
    issues += [{"severity": "HIGH", "remediation_mode": "manual_review", "description": "Credential needs review",
                "original_finding": {"file": "settings.py", "line": 27}}]
    report = describe_manual_findings({"investigated_issues": issues})
    assert "Blocking findings requiring manual review (1)" in report
    assert "Credential needs review (settings.py:27)" in report
    assert report.index("Credential needs review") < report.index("Advisory 0")
    assert "10 additional findings" in report


@pytest.mark.asyncio
async def test_code_generator_rejects_unapproved_credential_change(tmp_path):
    from agents.code_generator import agent_code_generator
    source = "def calc(value):\n    return eval(value)\n\ndef credentials():\n    password = 'synthetic-password'\n    return password\n"
    (tmp_path / "app.py").write_text(source)
    state = {"repo_local_path": str(tmp_path),
             "repair_plan": [{"issue_id": 1, "risk_level": "low-risk"}],
             "investigated_issues": [
                 {"id": 1, "affected_files": ["app.py"], "original_finding": {"symbol": "calc"}},
                 {"id": 2, "category": "security", "severity": "HIGH", "remediation_mode": "manual_review",
                  "affected_files": ["app.py"], "original_finding": {"file": "app.py", "symbol": "credentials"}}]}
    proposal = ("<<<SEARCH>>>\nreturn eval(value)\n<<<REPLACE>>>\nreturn int(value)\n"
                "<<<SEARCH>>>\npassword = 'synthetic-password'\n<<<REPLACE>>>\npassword = None")
    with patch("agents.code_generator.GROQ_API_KEYS", ["test"]), patch(
            "agents.code_generator.invoke_llm", new=AsyncMock(return_value=proposal)):
        result = await agent_code_generator(state)
    assert not result["patches"][0]["applied"]
    assert "protected symbol credentials" in result["patches"][0]["error"]
    assert (tmp_path / "app.py").read_text() == source
