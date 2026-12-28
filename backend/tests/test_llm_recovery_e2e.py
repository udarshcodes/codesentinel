import pytest
import sqlite3
import json
from api.job_manager import JobManager, DB_PATH

@pytest.mark.asyncio
async def test_llm_recovery_flow():
    task_id = "test_llm_rec_123"
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM jobs WHERE task_id = ?", (task_id,))
    cursor.execute("INSERT INTO jobs (task_id, status, worker_attempt_id) VALUES (?, ?, ?)", (task_id, "RUNNING", "worker1"))
    conn.commit()
    conn.close()

    # Call set_worker_waiting_capacity
    JobManager.set_worker_waiting_capacity(task_id, "worker1", "2099-01-01T00:00:00Z", {"last_llm_model": "gpt", "last_llm_error": "rate limited"})
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT status, next_retry, pipeline_state FROM jobs WHERE task_id = ?", (task_id,))
    row = cursor.fetchone()
    conn.close()
    
    assert row[0] == "WAITING_FOR_LLM_CAPACITY"
    assert row[1] == "2099-01-01T00:00:00Z"
    assert "last_llm_model" in json.loads(row[2])

@pytest.mark.asyncio
async def test_scheduler_recovers_waiting_task():
    task_id = "test_scheduler_rec_123"
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM jobs WHERE task_id = ?", (task_id,))
    
    # next_retry is in the past!
    past_time = "2020-01-01T00:00:00Z"
    dummy_state = json.dumps({
        "llm_waiting_state": True,
        "next_retry": past_time,
        "last_llm_model": "gpt-4"
    })
    cursor.execute("INSERT INTO jobs (task_id, status, next_retry, pipeline_state) VALUES (?, ?, ?, ?)", 
                   (task_id, "WAITING_FOR_LLM_CAPACITY", past_time, dummy_state))
    conn.commit()
    conn.close()
    
    ready = JobManager.get_waiting_jobs_ready()
    assert any(j["task_id"] == task_id for j in ready)
    
    attempt_id = JobManager.claim_waiting_job(task_id)
    assert attempt_id is not None
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT status, pipeline_state, next_retry FROM jobs WHERE task_id = ?", (task_id,))
    row = cursor.fetchone()
    conn.close()
    
    assert row[0] == "DISPATCHING"
    assert row[2] is None  # next_retry column is scrubbed
    
    p_state = json.loads(row[1])
    assert p_state.get("llm_waiting_state") is False
    assert p_state.get("next_retry") is None


def test_first_agent_exhaustion_cooldown_and_fencing():
    from datetime import datetime, timezone, timedelta
    from uuid import uuid4

    task_id = str(uuid4())
    JobManager.create_job(task_id, "https://github.com/test/repo", commit_sha="a" * 40)
    first_attempt = JobManager.claim_waiting_job(task_id)
    assert first_attempt
    JobManager.add_worker_event(
        task_id, first_attempt, "STARTING", "pipeline_started",
        {"repo_url": "https://github.com/test/repo"}, datetime.now(timezone.utc).isoformat()
    )
    future = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    checkpoint = {"repo_url": "https://github.com/test/repo", "last_completed_node": ""}
    assert not JobManager.set_worker_waiting_capacity(task_id, "wrong-attempt", future, checkpoint)
    assert JobManager.get_job(task_id)["status"] == "STARTING"
    assert JobManager.set_worker_waiting_capacity(task_id, first_attempt, future, checkpoint)
    assert JobManager.get_job(task_id)["status"] == "WAITING_FOR_LLM_CAPACITY"
    assert JobManager.claim_waiting_job(task_id) is None

    past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("UPDATE jobs SET next_retry = ? WHERE task_id = ?", (past, task_id))
    second_attempt = JobManager.claim_waiting_job(task_id)
    assert second_attempt and second_attempt != first_attempt
    assert not JobManager.set_worker_waiting_capacity(task_id, first_attempt, future, checkpoint)
    job = JobManager.get_job(task_id)
    assert job["status"] == "DISPATCHING"
    assert job["worker_attempt_id"] == second_attempt
    assert job["pipeline_state"]["last_completed_node"] == ""
    assert not job["pipeline_state"]["llm_waiting_state"]
