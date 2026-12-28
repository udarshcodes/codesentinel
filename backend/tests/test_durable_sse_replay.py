"""Replay regressions using the actual database and async stream generator."""
import asyncio
import json
import unittest
import uuid
from datetime import datetime, timezone
from unittest.mock import patch

from api.db import get_connection
from api.job_manager import JobManager
from api.sse import event_generator


class DurableReplayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.task = str(uuid.uuid4())
        JobManager.create_job(self.task, "https://github.com/example/repo", "test-only")
        self.now = datetime.now(timezone.utc).isoformat()

    def persist(self, seq, status, name="status_update"):
        # Simulate another API process committing without notifying this process.
        conn = get_connection()
        try:
            conn.execute("UPDATE jobs SET status = ? WHERE task_id = ?", (status, self.task))
            conn.execute(
                "INSERT INTO job_events (task_id, sequence, status, event_name, data, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
                (self.task, seq, status, name, json.dumps({"marker": seq}), self.now))
            conn.commit()
        finally:
            conn.close()

    async def test_cross_process_replay_and_duplicate_wakeups(self):
        self.persist(1, "RUNNING")
        gen = event_generator(self.task)
        self.addAsyncCleanup(gen.aclose)
        self.assertEqual((await anext(gen))["id"], "1")
        # A queue notice can arrive out of order, but must not be authoritative.
        self.persist(2, "RUNNING")
        self.persist(3, "RUNNING")
        JobManager._broadcast_event(self.task, "status_update", {}, "RUNNING", 3, self.now)
        JobManager._broadcast_event(self.task, "status_update", {}, "RUNNING", 2, self.now)
        self.assertEqual((await anext(gen))["id"], "2")
        self.assertEqual((await anext(gen))["id"], "3")
        with patch("api.sse._REPLAY_POLL_SECONDS", 0.02):
            pending = asyncio.create_task(anext(gen))
            await asyncio.sleep(0.05)
            self.persist(4, "COMPLETED", "pipeline_complete")
            self.assertEqual((await asyncio.wait_for(pending, 2))["id"], "4")
        with self.assertRaises(StopAsyncIteration):
            await anext(gen)
        self.assertNotIn(self.task, JobManager._live_queues)

    async def test_reopened_job_does_not_replay_old_terminal_status(self):
        self.persist(1, "NEEDS_REVIEW", "pipeline_review_required")
        self.persist(2, "WAITING_FOR_DISPATCH")
        self.persist(3, "DISPATCHING", "dispatch")
        gen = event_generator(self.task, 0)
        self.addAsyncCleanup(gen.aclose)
        self.assertEqual((await anext(gen))["id"], "2")
        self.assertEqual((await anext(gen))["id"], "3")
        self.persist(4, "COMPLETED", "pipeline_complete")
        self.assertEqual((await anext(gen))["id"], "4")
        with self.assertRaises(StopAsyncIteration):
            await anext(gen)

    async def test_disconnect_during_historical_replay_unsubscribes(self):
        self.persist(1, "RUNNING")
        self.persist(2, "RUNNING")
        gen = event_generator(self.task)
        await anext(gen)
        self.assertIn(self.task, JobManager._live_queues)
        await gen.aclose()
        self.assertNotIn(self.task, JobManager._live_queues)

    async def test_terminal_cursor_exits_and_snapshot_cursor_is_consistent(self):
        self.persist(1, "COMPLETED", "pipeline_complete")
        snapshot = JobManager.get_job(self.task)
        self.assertEqual(snapshot["status"], "COMPLETED")
        self.assertEqual(snapshot["last_sequence"], 1)
        gen = event_generator(self.task, 1)
        with self.assertRaises(StopAsyncIteration):
            await anext(gen)
        self.assertNotIn(self.task, JobManager._live_queues)


if __name__ == "__main__":
    unittest.main()
