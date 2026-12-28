import pytest
import sqlite3
import hashlib
from api.job_manager import JobManager, DB_PATH

@pytest.mark.asyncio
async def test_approval_rejection_flow(tmp_path, monkeypatch):
    task_id = "test_app_rej_123"
    token = "secret_token"
    hashed = hashlib.sha256(token.encode()).hexdigest()
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM jobs WHERE task_id = ?", (task_id,))
    cursor.execute("DELETE FROM approval_credentials WHERE task_id = ?", (task_id,))
    
    from datetime import datetime, timezone, timedelta
    now = datetime.now(timezone.utc)
    expires = (now + timedelta(days=1)).isoformat()
    import json
    import uuid
    cycle_id = str(uuid.uuid4())
    # Independent Git evidence from the actual workspace, not a state flag.
    import subprocess
    from unittest.mock import AsyncMock, Mock
    from agents import code_generator, pr_author
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "source.py").write_text("answer = 42\n")
    subprocess.run(["git", "add", "source.py"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "commit", "-qm", "baseline"], cwd=repo, check=True)
    before = subprocess.check_output(["git", "status", "--porcelain"], cwd=repo)
    before_source = (repo / "source.py").read_bytes()
    initial_state = {"awaiting_approval": True, "approval_state": "pending", "approval_decision": None, "approval_payload": {"fix_id": "fix1"}, "repair_plan": [{"fix_id": "fix1", "status": "pending"}], "approval_cycle_id": cycle_id}
    initial_state.update({"repo_local_path": str(repo), "repo_url": "https://github.com/example/repo",
                          "patches": []})
    cursor.execute("INSERT INTO jobs (task_id, status, pipeline_state) VALUES (?, ?, ?)", (task_id, "WAITING_FOR_APPROVAL", json.dumps(initial_state)))
    cursor.execute("INSERT INTO approval_credentials (credential_id, approval_cycle_id, task_id, fix_id, token_hash, status, expires_at) VALUES (?, ?, ?, ?, ?, 'active', ?)", (str(uuid.uuid4()), cycle_id, task_id, "fix1", hashed, expires))
    conn.commit()
    conn.close()

    JobManager.resolve_approval(task_id, "rejected", hashed, "fix1", cycle_id)
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT status, approval_decision, pipeline_state FROM jobs WHERE task_id = ?", (task_id,))
    row = cursor.fetchone()
    cursor.execute("SELECT status, decision, used_at FROM approval_credentials WHERE task_id = ?", (task_id,))
    credential = cursor.fetchone()
    cursor.execute("SELECT data FROM job_events WHERE task_id = ? AND event_name = 'approval_resolved'", (task_id,))
    events = cursor.fetchall()
    conn.close()
    
    assert row[0] == "NEEDS_REVIEW"
    assert row[1] == "rejected"
    assert credential[:2] == ("used", "rejected") and credential[2]
    state = json.loads(row[2])
    assert state["resolved_approvals"][-1]["decision"] == "rejected"
    assert state["resolved_approvals"][-1]["approval_cycle_id"] == cycle_id
    assert len(events) == 1
    event = json.loads(events[0][0])
    assert event["decision"] == "rejected" and event["fix_id"] == "fix1"
    assert event["approval_cycle_id"] == cycle_id

    generate = AsyncMock(side_effect=AssertionError("rejected repairs cannot invoke a model"))
    publish = Mock(side_effect=AssertionError("rejected repairs cannot create a PR"))
    monkeypatch.setattr(code_generator, "invoke_llm", generate)
    monkeypatch.setattr("tools.github_client.open_pull_request", publish)
    monkeypatch.setenv("GITHUB_TOKEN", "test-only")
    result = await code_generator.agent_code_generator(state)
    assert result["patches"] == []
    assert not (await pr_author.agent_pr_author({**state, **result}))["pr_url"]
    generate.assert_not_called()
    publish.assert_not_called()
    assert subprocess.check_output(["git", "status", "--porcelain"], cwd=repo) == before == b""
    assert (repo / "source.py").read_bytes() == before_source


@pytest.mark.asyncio
async def test_approval_approved_flow():
    task_id = "test_app_appr_123"
    token = "secret_token"
    hashed = hashlib.sha256(token.encode()).hexdigest()
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM jobs WHERE task_id = ?", (task_id,))
    cursor.execute("DELETE FROM approval_credentials WHERE task_id = ?", (task_id,))
    
    from datetime import datetime, timezone, timedelta
    now = datetime.now(timezone.utc)
    expires = (now + timedelta(days=1)).isoformat()
    
    import json
    import uuid
    cycle_id = str(uuid.uuid4())
    initial_state = {"awaiting_approval": True, "approval_state": "pending", "approval_decision": None, "approval_payload": {"fix_id": "fix1"}, "repair_plan": [{"fix_id": "fix1", "status": "pending"}], "approval_cycle_id": cycle_id}
    cursor.execute("INSERT INTO jobs (task_id, status, pipeline_state) VALUES (?, ?, ?)", (task_id, "WAITING_FOR_APPROVAL", json.dumps(initial_state)))
    cursor.execute("INSERT INTO approval_credentials (credential_id, approval_cycle_id, task_id, fix_id, token_hash, status, expires_at) VALUES (?, ?, ?, ?, ?, 'active', ?)", (str(uuid.uuid4()), cycle_id, task_id, "fix1", hashed, expires))
    conn.commit()
    conn.close()

    JobManager.resolve_approval(task_id, "approved", hashed, "fix1", cycle_id)
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT status, approval_decision, pipeline_state FROM jobs WHERE task_id = ?", (task_id,))
    row = cursor.fetchone()
    conn.close()
    
    assert row[0] == "WAITING_FOR_DISPATCH"
    assert row[1] == "approved"
    
    p_state = json.loads(row[2])
    assert p_state["awaiting_approval"] is False
    assert p_state["approval_decision"] == "approved"
