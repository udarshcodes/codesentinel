"""Controlled API/SQLite checks for publication retry and capability isolation."""
import json
import uuid
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from api.db import get_connection
from api.job_manager import JobManager
from limiter import limiter
from main import app

SHA = "a" * 40
URL = "https://github.com/example/repo"


def seed(**overrides):
    task = str(uuid.uuid4())
    token = str(uuid.uuid4())
    JobManager.create_job(task, URL, token, SHA)
    state = {"status": "NEEDS_REVIEW", "pr_retry_safe": True, "pr_error": "Preflight failed",
             "last_completed_node": "pr_author", "commit_sha": SHA,
             "patches": [{"file": "app.py", "applied": True, "patch_text": "patch"}],
             "validation_results": [{"passed": True}], "security_verified": False}
    state.update(overrides)
    conn = get_connection()
    try:
        conn.execute("UPDATE jobs SET status = ?, pipeline_state = ?, dispatch_count = 3, worker_attempt_id = ? WHERE task_id = ?",
                     ("NEEDS_REVIEW", json.dumps(state), "old-attempt", task))
        conn.commit()
    finally:
        conn.close()
    return task, token


def headers(token):
    return {"Authorization": f"Bearer {token}"}


def retry(client, task, token):
    return client.post(f"/api/v1/job/{task}/retry-pr", headers=headers(token))


def test_publication_retry_claims_once_and_preserves_evidence(monkeypatch):
    from orchestrator import get_entry_node
    limiter.reset()
    task, token = seed()
    dispatch = AsyncMock()
    monkeypatch.setattr("api.routes.trigger_github_worker", dispatch)
    client = TestClient(app)
    first = retry(client, task, token)
    assert first.status_code == 200, first.text
    job = JobManager.get_job(task)
    assert job["status"] == "DISPATCHING"
    assert job["worker_attempt_id"] != "old-attempt"
    state = job["pipeline_state"]
    assert state["security_verified"] is False and state["validation_results"] == [{"passed": True}]
    assert state["pr_retry_requested"] is True and state["pr_retry_safe"] is False
    assert get_entry_node(state) == "pr_author"
    with pytest.raises(RuntimeError, match="finished pr_author"):
        get_entry_node({**state, "pr_retry_requested": False})
    assert retry(client, task, token).status_code == 409
    dispatch.assert_awaited_once()


@pytest.mark.parametrize("override", [
    {"pr_url": "https://github.com/example/repo/pull/1"},
    {"pr_retry_safe": False},
    {"pr_retry_safe": None},
    {"last_completed_node": "validator"},
    {"approval_decision": "rejected"},
    {"awaiting_approval": True},
    {"commit_sha": "b" * 40},
    {"patches": []},
])
def test_unsafe_retries_do_not_modify_job_or_dispatch(monkeypatch, override):
    limiter.reset()
    task, token = seed(**override)
    before = JobManager.get_job(task)
    dispatch = AsyncMock()
    monkeypatch.setattr("api.routes.trigger_github_worker", dispatch)
    response = retry(TestClient(app), task, token)
    assert response.status_code == 409, response.text
    after = JobManager.get_job(task)
    assert after["status"] == before["status"]
    assert after["pipeline_state"] == before["pipeline_state"]
    assert after["worker_attempt_id"] == before["worker_attempt_id"]
    dispatch.assert_not_called()


def test_view_and_retry_require_task_specific_bearer(monkeypatch):
    limiter.reset()
    task, token = seed()
    other, other_token = seed()
    dispatch = AsyncMock()
    monkeypatch.setattr("api.routes.trigger_github_worker", dispatch)
    client = TestClient(app)
    path = f"/api/v1/job/{task}/view"
    for auth in ({}, headers("wrong"), headers(other_token)):
        response = client.get(path, headers=auth)
        assert response.status_code == 401
        assert URL not in response.text
    assert client.get(path, headers=headers(token)).status_code == 200
    assert client.get(f"/api/v1/job/{other}/view", headers=headers(token)).status_code == 401
    assert retry(client, task, other_token).status_code == 401
    dispatch.assert_not_called()


@pytest.mark.asyncio
async def test_author_marks_only_proven_preflight_failure_retryable(monkeypatch):
    from agents.pr_author import agent_pr_author
    monkeypatch.setenv("GITHUB_TOKEN", "test-only")
    preflight = Mock(side_effect=RuntimeError("permission unavailable"))
    monkeypatch.setattr("tools.github_client.check_token_permissions", preflight)
    state = {"repo_url": URL, "commit_sha": SHA,
             "patches": [{"file": "app.py", "applied": True, "patch_text": "patch"}]}
    result = await agent_pr_author(state)
    assert result["pr_retry_safe"] is True
    assert result["pr_retry_requested"] is False
    assert not result["pr_url"]
    assert (await agent_pr_author({**state, "commit_sha": ""}))["pr_retry_safe"] is False
    assert (await agent_pr_author({**state, "patches": []}))["pr_retry_safe"] is False


def test_concurrent_retry_requests_dispatch_at_most_once(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    limiter.reset()
    task, token = seed()
    dispatch = AsyncMock()
    monkeypatch.setattr("api.routes.trigger_github_worker", dispatch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: retry(TestClient(app), task, token).status_code, range(2)))
    assert sorted(results) == [200, 409]
    dispatch.assert_awaited_once()


def test_input_rejections_never_queue_or_dispatch(monkeypatch):
    limiter.reset()
    monkeypatch.setattr(limiter, "enabled", False)
    dispatch = AsyncMock()
    monkeypatch.setattr("api.routes.trigger_github_worker", dispatch)
    create = Mock(wraps=JobManager.create_job)
    monkeypatch.setattr(JobManager, "create_job", create)
    client = TestClient(app)
    for url in ("not-a-url", "https://example.invalid/org/repo", "https://github.com/org/repo/tree/main"):
        response = client.post("/api/v1/analyze", json={"repo_url": url})
        assert response.status_code == 400
    create.assert_not_called()
    dispatch.assert_not_called()


def test_rate_limited_request_does_not_create_a_third_job(monkeypatch):
    limiter.reset()
    prior = limiter.enabled
    limiter.enabled = True
    dispatch = AsyncMock()
    monkeypatch.setattr("api.routes.trigger_github_worker", dispatch)
    create = Mock(wraps=JobManager.create_job)
    monkeypatch.setattr(JobManager, "create_job", create)
    try:
        client = TestClient(app)
        responses = [client.post("/api/v1/analyze", json={"repo_url": URL}) for _ in range(3)]
        assert [r.status_code for r in responses] == [200, 200, 429]
        assert responses[0].json()["task_id"] != responses[1].json()["task_id"]
        assert create.call_count == 2
        assert dispatch.await_count == 2
    finally:
        limiter.enabled = prior
        limiter.reset()


@pytest.mark.asyncio
async def test_ambiguous_push_failure_cannot_be_retried(tmp_path, monkeypatch):
    from agents import pr_author
    analyzed = tmp_path / "analyzed"
    analyzed.mkdir()
    workspace = tmp_path / "trusted"
    workspace.mkdir()
    (workspace / "app.py").write_text("value = 1\n")
    monkeypatch.setenv("GITHUB_TOKEN", "test-only")
    monkeypatch.setattr("tools.github_client.check_token_permissions", Mock())
    monkeypatch.setattr("tools.github_client.create_trusted_pr_workspace", Mock(return_value=str(workspace)))
    monkeypatch.setattr("tools.github_client.prepare_repo_for_push", Mock(return_value={
        "branch_name": "agent/fix", "push_repo_url": URL, "repo_name": "example/repo",
        "base_branch": "main", "base_sha": SHA}))
    monkeypatch.setattr("tools.auth.is_lease_lost", lambda: False)
    def git_result(cmd, **kwargs):
        return {"status": "SUCCESS", "stdout": SHA if "rev-parse" in cmd else "app.py\n"}
    monkeypatch.setattr(pr_author, "run_isolated_subprocess", git_result)
    push = Mock(side_effect=RuntimeError("Network response lost during push"))
    monkeypatch.setattr("tools.github_client.commit_and_push", push)
    publish = Mock()
    monkeypatch.setattr("tools.github_client.open_pull_request", publish)
    result = await pr_author.agent_pr_author({
        "repo_url": URL, "commit_sha": SHA, "repo_local_path": str(analyzed),
        "patches": [{"file": "app.py", "applied": True,
                     "patch_text": "<<<SEARCH>>>\nvalue = 1\n<<<REPLACE>>>\nvalue = 2\n<<<END>>>"}]})
    assert "Network response lost" in result["pr_error"]
    assert not result["pr_retry_safe"]
    push.assert_called_once()
    publish.assert_not_called()


@pytest.mark.asyncio
async def test_worker_consumes_retry_before_publication_and_fails_closed(monkeypatch):
    from types import SimpleNamespace
    from orchestrator import get_entry_node
    import worker
    post = AsyncMock(return_value=SimpleNamespace(status_code=200))
    monkeypatch.setattr(worker, "authenticated_post", post)
    state = {"last_completed_node": "pr_author", "pr_retry_requested": True}
    await worker.consume_publication_retry(state)
    saved = post.call_args.args[1]["pipeline_state"]
    assert saved["pr_retry_requested"] is False and saved["pr_retry_safe"] is False
    assert get_entry_node(state) == "pr_author"
    with pytest.raises(RuntimeError):
        get_entry_node(saved)
    post.return_value = SimpleNamespace(status_code=409)
    with pytest.raises(SystemExit) as failure:
        await worker.consume_publication_retry(state)
    assert failure.value.code == 153
