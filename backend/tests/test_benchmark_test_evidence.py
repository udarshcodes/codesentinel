from unittest.mock import AsyncMock, patch

import pytest

from agents.bug_investigator import agent_bug_investigator
from agents.repair_planner import agent_repair_planner
from agents.validator import agent_validator
from tools.test_evidence import enrich_findings, failed_patch_ids, pytest_failure_targets


@pytest.fixture
def project(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "app/orders.py").write_text("def total(value):\n    return value - 1\n\ndef mean(values):\n    return sum(values) / len(values)\n")
    (tmp_path / "tests/test_orders.py").write_text(
        "from app.orders import total, mean\n\n"
        "def test_total():\n    assert total(5) == 5\n\n"
        "def test_mean():\n    assert mean([]) == 0\n\n"
        "def test_ambiguous():\n    assert total(5) == mean([5])\n"
    )
    return tmp_path


FAILED = """FAILED tests/test_orders.py::test_total - AssertionError
FAILED tests/test_orders.py::test_mean - ZeroDivisionError
FAILED tests/test_orders.py::test_ambiguous - AssertionError
FAILED ../../outside.py::test_x - AssertionError
"""


def test_baseline_maps_only_unambiguous_local_implementation_symbols(project):
    targets = pytest_failure_targets(str(project), FAILED)
    assert {(t["file"], t["symbol"]) for t in targets} == {("app/orders.py", "total"), ("app/orders.py", "mean")}
    assert "assert total(5) == 5" in targets[0]["tests"][0]["source"]
    scanner = {"file": "app/orders.py", "line": 2, "issue": "existing scanner finding"}
    enriched = enrich_findings(str(project), [scanner], FAILED)
    assert len(enriched) == 2
    assert enriched[0]["test_evidence"]["symbol"] == "total"
    assert enriched[1]["tool"] == "pytest_baseline"
    assert enriched[1]["symbol"] == "mean"


@pytest.mark.asyncio
async def test_baseline_covers_source_without_static_findings_and_does_not_modify_repo(project):
    vuln = {"file": "package.json", "ecosystem": "npm", "package": "example", "cve": "GHSA-example",
            "recommended_version": "1.2.0", "current_version": "1.0.0", "issue": "Vulnerable dependency", "severity": "HIGH"}
    with patch("tools.project_dependencies.prepare_python_dependencies", return_value={"status": "ready"}), patch(
        "tools.sandbox_runner.run_sandboxed_subprocess", return_value={"status": "FAILED", "stdout": FAILED}
    ) as run, patch("agents.bug_investigator.invoke_llm", AsyncMock()) as llm:
        result = await agent_bug_investigator({"repo_local_path": str(project), "dependency_findings": [vuln]})
    assert run.call_args.kwargs["read_only_repo"] is True
    assert len(result["static_findings"]) == 2
    assert len(result["investigated_issues"]) == 3
    assert not result["dismissed_findings"]
    llm.assert_not_called()


@pytest.mark.asyncio
async def test_mixed_planner_cannot_drop_verified_dependency(project):
    issue = {"id": 12, "description": "Vulnerable dependency", "original_finding": {
        "ecosystem": "npm", "package": "example", "current_version": "1.0.0", "recommended_version": "1.2.0"}}
    other = {"id": 13, "description": "Functional failure"}
    with patch("agents.repair_planner.GROQ_API_KEYS", ["test"]), patch("agents.repair_planner.invoke_llm", AsyncMock(return_value=[
        {"issue_id": 13, "proposed_action": "Fix arithmetic", "risk_level": "low-risk"}
    ])):
        result = await agent_repair_planner({"investigated_issues": [issue, other]})
    assert {fix["issue_id"] for fix in result["repair_plan"]} == {12, 13}
    assert not result["unplanned_issue_ids"]


@pytest.mark.asyncio
async def test_validator_runs_all_recognized_ecosystems_even_with_pytest_hint(project):
    (project / "package.json").write_text('{"scripts":{"test":"node --test"}}')
    (project / "go.mod").write_text("module sample\n")
    (project / "Cargo.toml").write_text('[package]\nname="sample"\nversion="0.1.0"\n')
    commands = []

    def run(cmd, **kwargs):
        commands.append(cmd)
        if "pytest" in cmd:
            return {"status": "FAILED", "stdout": FAILED, "stderr": ""}
        if cmd[:2] == ["cargo", "test"]:
            return {"status": "SUCCESS", "stdout": "2 passed; 0 failed\nrunning 0 tests", "stderr": ""}
        return {"status": "SUCCESS", "stdout": "1 passed", "stderr": ""}

    evidence = enrich_findings(str(project), [], FAILED)
    issues = [{"id": 1, "original_finding": evidence[0]}, {"id": 2, "original_finding": evidence[1]}]
    patches = [{"patch_id": 1, "file": "app/orders.py", "applied": True},
               {"patch_id": 2, "file": "app/orders.py", "applied": True},
               {"patch_id": 3, "file": "package.json", "applied": True}]
    with patch("agents.validator.run_sandboxed_subprocess", side_effect=run), patch(
        "tools.project_dependencies.prepare_python_dependencies", return_value={"status": "ready"}
    ), patch("tools.node_dependencies.prepare_node_dependencies", return_value={"status": "ready"}):
        result = await agent_validator({"repo_local_path": str(project), "patches": patches, "investigated_issues": issues,
                                        "knowledge_graph": {"test_framework": "pytest"},
                                        "touched_symbols": {str(p["patch_id"]): {} for p in patches}})
    latest = result["validation_results"][-1]
    assert [suite["status"] for suite in latest["test_suites"]] == ["FAILED", "SUCCESS", "SUCCESS", "SUCCESS"]
    assert ["npm", "test"] in commands and ["go", "test", "./..."] in commands and ["cargo", "test"] in commands
    assert latest["failed_issue_ids"] == [1, 2]
    assert "last_failure_reason" not in result["touched_symbols"]["3"]
    assert not latest["passed"]


def test_failure_does_not_blame_unrelated_last_patch(project):
    evidence = enrich_findings(str(project), [], FAILED)
    patches = [{"patch_id": 1, "file": "app/orders.py", "applied": True},
               {"patch_id": 99, "file": "requirements.txt", "applied": True}]
    assert failed_patch_ids(str(project), FAILED, patches, [{"id": 1, "original_finding": evidence[0]}]) == [1]


def test_unattributed_failure_finishes_for_review():
    from orchestrator import OrchestratorAgent
    assert OrchestratorAgent.route_after_validator({
        "validation_results": [{"passed": False, "suite_failed": True, "retryable_failures": False}],
        "patches": [{"patch_id": 1, "applied": True}],
    }) == "pr_author"


@pytest.mark.asyncio
async def test_requirements_are_validated_after_successful_preparation(tmp_path):
    (tmp_path / "requirements.txt").write_text("example==1.2.0\n")
    with patch("tools.project_dependencies.prepare_python_dependencies", return_value={"status": "ready"}), patch(
        "agents.validator.run_sandboxed_subprocess", return_value={"status": "SUCCESS", "stdout": "2 passed", "stderr": ""}
    ):
        result = await agent_validator({"repo_local_path": str(tmp_path), "patches": [
            {"patch_id": 1, "file": "requirements.txt", "applied": True}
        ]})
    latest = result["validation_results"][-1]
    assert latest["passed"] and latest["files_passed"] == 1


@pytest.mark.asyncio
async def test_omitted_baseline_repair_is_planned_and_permission_change_requires_approval():
    issue = {"id": 1, "description": "Failure in can_edit_report", "original_finding": {
        "tool": "pytest_baseline", "test_evidence": {"tests": [{"source": "assert not can_edit_report('guest')"}]}}}
    with patch("agents.repair_planner.GROQ_API_KEYS", ["test"]), patch("agents.repair_planner.invoke_llm", AsyncMock(return_value=[])):
        result = await agent_repair_planner({"investigated_issues": [issue], "task_id": "test"})
    assert result["repair_plan"][0]["risk_level"] == "high-risk"
    assert result["awaiting_approval"] is True


def test_read_only_baseline_never_falls_back_to_writable_host_execution():
    from tools.sandbox_runner import run_sandboxed_subprocess
    with patch("tools.sandbox_runner.is_docker_available", return_value=False), patch(
        "tools.sandbox_runner.run_isolated_subprocess"
    ) as host_run:
        result = run_sandboxed_subprocess(["python", "-m", "pytest"], cwd="/tmp", read_only_repo=True)
    assert result["status"] == "UNAVAILABLE"
    host_run.assert_not_called()


def test_unmapped_baseline_failure_never_claims_clean_completion():
    from tools.pipeline_outcome import pipeline_outcome
    assert pipeline_outcome({"baseline_test_status": "FAILED"}) == "NEEDS_REVIEW"
    assert pipeline_outcome({"baseline_test_status": "UNAVAILABLE"}) == "NEEDS_REVIEW"


@pytest.mark.asyncio
async def test_eval_to_function_patch_is_rejected_and_original_restored(tmp_path):
    from agents.code_generator import agent_code_generator
    original = "export function calculate(expression) {\n  return eval(expression);\n}\n"
    source = tmp_path / "calculator.js"
    source.write_text(original)
    proposal = '<<<SEARCH>>>\n  return eval(expression);\n<<<REPLACE>>>\n  return Function("return (" + expression + ")")();\n'
    state = {"repo_local_path": str(tmp_path),
             "investigated_issues": [{"id": 1, "affected_files": ["calculator.js"]}],
             "repair_plan": [{"issue_id": 1, "risk_level": "low-risk", "status": "pending"}]}
    with patch("agents.code_generator.GROQ_API_KEYS", ["test"]), patch(
        "agents.code_generator.invoke_llm", AsyncMock(return_value=proposal)
    ):
        result = await agent_code_generator(state)
    assert source.read_text() == original
    assert result["patches"][0]["applied"] is False
    assert "dynamic code execution" in result["patches"][0]["error"]
