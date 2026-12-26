"""Regression cases for a real multi-finding benchmark worker run."""
import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from agents.bug_investigator import _group_findings
from agents.code_generator import agent_code_generator
from agents.repair_planner import agent_repair_planner
from agents.static_analysis import agent_static_analysis
from api.job_manager import JobManager
from orchestrator import get_entry_node
from tools.pipeline_outcome import pipeline_outcome


@pytest.mark.asyncio
@pytest.mark.parametrize("node_name", ["repair_planner", "code_generator"])
async def test_planner_pause_persists_valid_state_before_approval_event(monkeypatch, node_name):
    import worker
    snapshots = []
    events = []
    fixes = [{"fix_id": "fix1", "issue_id": 0, "risk_level": "high-risk", "status": "pending"}]

    async def graph(state):
        update = {"repair_plan": fixes, "awaiting_approval": True, "approval_decision": None}
        if node_name == "code_generator":
            update.update({"code_generation_deferred": True, "patches": []})
        yield {node_name: update}
        pytest.fail("Graph advanced before approval")

    async def persist(path, payload):
        status = payload["status"]
        state = copy.deepcopy(payload["pipeline_state"])
        # Validate each actual worker request against the backend's strict contract.
        JobManager.validate_state_consistency(None, "test", status, state)
        snapshots.append((status, state))
        return SimpleNamespace(status_code=200, text="OK")

    async def event(status, name, data):
        if name == "approval_required":
            assert snapshots[-1][0] == "WAITING_FOR_APPROVAL"
            JobManager._validate_event_semantics(status, status, name, data, json.dumps(snapshots[-1][1]))
        if name == "agent_complete":
            assert snapshots[-1][0] == status == "RUNNING"
        events.append(name)

    monkeypatch.setattr(worker, "TASK_ID", "test")
    monkeypatch.setattr(worker, "REPO_URL", "https://github.com/test/repo")
    monkeypatch.setattr(worker, "BACKEND_URL", "https://example.invalid")
    monkeypatch.setattr(worker, "WORKER_ATTEMPT_ID", "attempt")
    monkeypatch.setattr(worker, "authenticated_get", AsyncMock(return_value=SimpleNamespace(status_code=200, json=lambda: {"pipeline_state": None})))
    monkeypatch.setattr(worker, "authenticated_post", persist)
    monkeypatch.setattr(worker, "post_event", event)
    monkeypatch.setattr(worker, "heartbeat_loop", AsyncMock())
    monkeypatch.setattr(worker, "langgraph_app", SimpleNamespace(astream=graph))
    monkeypatch.setattr("tools.sandbox_runner.check_sandbox_capabilities", lambda: None)
    await worker.run_worker()
    assert [status for status, _ in snapshots] == ["RUNNING", "WAITING_FOR_APPROVAL"]
    assert snapshots[-1][1]["approval_payload"]["fix_id"] == "fix1"
    if node_name == "repair_planner":
        assert events[-2:] == ["agent_complete", "approval_required"]
    else:
        assert events[-1] == "approval_required"
        assert "agent_complete" not in events
        assert snapshots[-1][1]["code_generation_deferred"] is True
        assert snapshots[-1][1].get("last_completed_node") != "code_generator"


@pytest.mark.asyncio
async def test_pending_and_rejected_high_risk_repairs_never_call_codegen(tmp_path):
    (tmp_path / "app.py").write_text("value = 1\n")
    state = {"repo_local_path": str(tmp_path), "repair_plan": [
        {"issue_id": 0, "risk_level": "high-risk", "status": "pending"},
        {"issue_id": 1, "risk_level": "high-risk", "status": "rejected"}],
        "investigated_issues": [{"id": i, "affected_files": ["app.py"]} for i in range(2)]}
    with patch("agents.code_generator.GROQ_API_KEYS", ["test"]), patch("agents.code_generator.invoke_llm", AsyncMock()) as invoke:
        result = await agent_code_generator(state)
    invoke.assert_not_called()
    assert not result.get("patches")
    assert (tmp_path / "app.py").read_text() == "value = 1\n"


def test_second_approved_fix_resumes_generation_then_validation():
    state = {"last_completed_node": "code_generator", "repair_plan": [
        {"issue_id": 0, "risk_level": "high-risk", "status": "approved"},
        {"issue_id": 1, "risk_level": "high-risk", "status": "approved"}],
        "patches": [{"patch_id": 0, "applied": True}]}
    assert get_entry_node(state) == "code_generator"
    state["patches"].append({"patch_id": 1, "applied": True})
    assert get_entry_node(state) == "validator"


def test_deferred_generation_resumes_even_if_previously_approved_repairs_were_attempted():
    state = {"last_completed_node": "code_generator", "repair_plan": [
        {"issue_id": 0, "risk_level": "high-risk", "status": "approved"},
        {"issue_id": 1, "risk_level": "high-risk", "status": "pending"},
        {"issue_id": 2, "risk_level": "low-risk", "status": "approved"}],
        "patches": [{"patch_id": 0, "applied": True}]}
    assert get_entry_node(state) == "code_generator"
    state["code_generation_deferred"] = True
    state["repair_plan"][1]["status"] = "approved"
    state["patches"].append({"patch_id": 1, "applied": True})
    assert get_entry_node(state) == "code_generator"
    state["code_generation_deferred"] = False
    assert get_entry_node(state) == "validator"


@pytest.mark.asyncio
async def test_large_plan_batches_keep_all_ids_and_ignore_model_approval():
    issues = [{"id": i, "description": "Auth bug " + str(i) + "x" * 1000} for i in range(20)]
    async def invoke(prompt, **kwargs):
        batch = json.loads(prompt.split("Given these investigated issues:\n", 1)[1].split("\n\nPropose", 1)[0])
        return [{"issue_id": issue["id"], "proposed_action": "Fix access check", "risk_level": "low-risk", "status": "approved", "fix_id": "fake"} for issue in batch]
    with patch("agents.repair_planner.GROQ_API_KEYS", ["test"]), patch("agents.repair_planner.invoke_llm", side_effect=invoke):
        result = await agent_repair_planner({"investigated_issues": issues, "task_id": "test"})
    assert {p["issue_id"] for p in result["repair_plan"]} == set(range(20))
    assert len({p["fix_id"] for p in result["repair_plan"]}) == 20
    assert all(p["status"] == "pending" and p["risk_level"] == "high-risk" for p in result["repair_plan"])
    assert result["awaiting_approval"]
    assert pipeline_outcome({"unplanned_issue_ids": [12]}) == "NEEDS_REVIEW"


def test_group_equivalent_scanner_rules_but_not_distinct_vulnerabilities():
    findings = [
        {"file": "app.py", "line": 9, "rule": "python-eval-untrusted", "tool": "semgrep", "severity": "CRITICAL"},
        {"file": "app.py", "line": 9, "rule": "B307", "tool": "bandit", "severity": "HIGH"},
        {"file": "app.py", "line": 10, "rule": "B307", "tool": "bandit"},
        {"file": "app.py", "line": 9, "rule": "B602", "tool": "bandit"},
        {"file": "pkg/a.py", "line": 1, "tool": "circular_dep_checker", "issue": "Circular dependency detected: pkg.a → pkg.b. Circular imports can cause ImportError"},
        {"file": "pkg/a.py", "package": "Internal Architecture", "issue": "Circular import detected: pkg.a -> pkg.b"},
        {"file": "pkg/b.py", "rule": "R0401", "tool": "pylint", "issue": "Cyclic import (pkg.b -> pkg.a)"},
    ]
    primary, duplicates = _group_findings(findings)
    assert set(primary) == {0, 2, 3, 4}
    assert set(duplicates) == {1, 5, 6}
    assert primary[0]["related_findings"] == [findings[1]]
    assert primary[0]["severity"] == "CRITICAL"


@pytest.mark.asyncio
async def test_rust_test_functions_and_internal_symlinks_are_not_confirmed_defects(tmp_path):
    (tmp_path / "lib.rs").write_text("fn obsolete_value() {}\n#[test]\nfn ordinary_average() {}\n#[tokio::test]\nasync fn async_test() {}\n")
    (tmp_path / "style.css").write_text(".panel { color: red; }")
    (tmp_path / "linked.css").symlink_to("style.css")
    (tmp_path / "outside.css").symlink_to("../outside.css")
    with patch("agents.static_analysis.run_sandboxed_subprocess", return_value={"status": "SUCCESS", "stdout": '{"results": []}', "stderr": ""}):
        findings = (await agent_static_analysis({"repo_local_path": str(tmp_path)}))["static_findings"]
    dead = [f["issue"] for f in findings if f["tool"] == "dead_code_detector"]
    assert any("obsolete_value" in issue for issue in dead)
    assert not any("ordinary_average" in issue or "async_test" in issue for issue in dead)
    links = {f["file"]: f for f in findings if f["tool"] == "symlink_checker"}
    assert links["linked.css"]["severity"] == "LOW"
    assert links["outside.css"]["severity"] == "HIGH"
    assert all(f["remediation_mode"] == "manual_review" for f in links.values())
