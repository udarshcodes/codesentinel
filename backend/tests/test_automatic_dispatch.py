import pytest
import os
import httpx
from fastapi.testclient import TestClient
from unittest.mock import patch, MagicMock, AsyncMock
import sqlite3
from api.db import get_connection
from main import app
from api.job_manager import JobManager

client = TestClient(app)

@pytest.fixture(autouse=True)
def setup_db():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM jobs")
    cursor.execute("DELETE FROM job_events")
    cursor.execute("DELETE FROM approval_credentials")
    conn.commit()
    conn.close()
    yield

@pytest.mark.asyncio
async def test_new_analysis_creates_new_task_and_dispatches_worker():
    # We want to test the full lifecycle via the API, intercepting the HTTP request to GitHub.
    pinned_sha = "b" * 40
    with (
        patch("api.routes.httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get,
        patch("api.routes.httpx.AsyncClient.post", new_callable=AsyncMock) as mock_post,
    ):
        mock_get.return_value = httpx.Response(200, json={"sha": pinned_sha})
        # Mock a successful GitHub Actions dispatch
        mock_response = MagicMock()
        mock_response.status_code = 204
        mock_post.return_value = mock_response

        # We need GITHUB_TOKEN to trigger
        with patch.dict(os.environ, {"GITHUB_TOKEN": "fake_token", "WORKER_REPO": "udarshcodes/codesentinel"}):
            # 1. New analysis creates new task
            response = client.post("/api/v1/analyze", json={
                "repo_url": "https://github.com/udarshcodes/portfolio"
            })
            assert response.status_code == 200
            data = response.json()
            
            task_id = data.get("task_id")
            assert task_id is not None
            assert len(data.get("tasks", [])) > 0
            
            worker_attempt_id = data["tasks"][0]["worker_attempt_id"]
            assert worker_attempt_id is not None

            # Check DB state
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT status, worker_attempt_id, commit_sha FROM jobs WHERE task_id = ?", (task_id,))
            row = cursor.fetchone()
            conn.close()
            
            # The job was created as WAITING_FOR_DISPATCH and claimed atomically -> DISPATCHING
            assert row is not None
            db_status, db_worker_attempt_id, db_commit_sha = row
            assert db_status == "DISPATCHING"
            assert db_worker_attempt_id == worker_attempt_id
            assert db_commit_sha == pinned_sha
            mock_get.assert_awaited_once()
            assert mock_get.call_args.args[0] == "https://api.github.com/repos/udarshcodes/portfolio/commits/HEAD"

            # 3. New analysis dispatches GitHub Worker
            assert mock_post.called

            # Check the arguments passed to httpx.post
            call_args = mock_post.call_args
            url = call_args[0][0]
            assert "udarshcodes/codesentinel" in url
            
            kwargs = call_args[1]
            json_payload = kwargs.get("json", {})
            assert json_payload.get("ref") == "main"
            
            inputs = json_payload.get("inputs", {})
            
            # 4. Workflow dispatch receives the exact task_id
            assert inputs.get("task_id") == task_id
            
            # 5. Workflow dispatch receives the exact worker_attempt_id
            assert inputs.get("worker_attempt_id") == worker_attempt_id
            assert inputs.get("commit_sha") == pinned_sha


@pytest.mark.parametrize(("requested_sha", "response"), [
    (None, httpx.Response(404)),
    (None, httpx.Response(200, json={"sha": "not-a-sha"})),
    ("abcdef0", httpx.Response(200, json={"sha": "b" * 40})),
])
def test_unverified_revision_never_dispatches(requested_sha, response, monkeypatch):
    from limiter import limiter
    limiter.reset()
    monkeypatch.setenv("GITHUB_TOKEN", "fake_token")
    with (
        patch("api.routes.httpx.AsyncClient.get", new=AsyncMock(return_value=response)) as get,
        patch("api.routes.httpx.AsyncClient.post", new=AsyncMock()) as post,
    ):
        body = {"repo_url": "https://github.com/udarshcodes/portfolio"}
        if requested_sha:
            body["commit_sha"] = requested_sha
        result = client.post("/api/v1/analyze", json=body)
        assert result.status_code == 200
        task_id = result.json()["task_id"]
        get.assert_awaited_once()
        post.assert_not_called()
        job = JobManager.get_job(task_id)
        assert job["status"] == "WAITING_FOR_DISPATCH"
        assert job["worker_attempt_id"] is None
        assert job["commit_sha"] == requested_sha
        assert job["next_retry"]


def test_failed_dispatch_keeps_resolved_revision(monkeypatch):
    from limiter import limiter
    limiter.reset()
    monkeypatch.setenv("GITHUB_TOKEN", "fake_token")
    pinned_sha = "c" * 40
    with (
        patch("api.routes.httpx.AsyncClient.get", new=AsyncMock(
            return_value=httpx.Response(200, json={"sha": pinned_sha}))),
        patch("api.routes.httpx.AsyncClient.post", new=AsyncMock(
            return_value=httpx.Response(503))) as post,
    ):
        result = client.post("/api/v1/analyze", json={"repo_url": "https://github.com/udarshcodes/portfolio"})
        assert result.status_code == 200
        task_id = result.json()["task_id"]
        post.assert_awaited_once()
        assert post.call_args.kwargs["json"]["inputs"]["commit_sha"] == pinned_sha
        job = JobManager.get_job(task_id)
        assert job["status"] == "WAITING_FOR_DISPATCH"
        assert job["worker_attempt_id"] is None
        assert job["commit_sha"] == pinned_sha
