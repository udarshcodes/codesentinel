"""Regression coverage for worker lease recovery and publication fencing."""
import asyncio
import json
import os
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from api.db import get_connection
from api.job_manager import JobManager, init_db
from api.worker_auth import verify_worker_signature, validate_worker_attempt
from fastapi import HTTPException
from starlette.requests import Request

URL = "https://github.com/example/repo"
SHA = "a" * 40


class OperationalHardening(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {"DB_PATH": self.tmp.name + "/test.db",
                                     "DATABASE_URL": "", "ENVIRONMENT": "development",
                                     "WORKER_WEBHOOK_SECRET": "test-key"})
        env.start()
        self.addCleanup(env.stop)
        init_db()

    def seed(self, status="RUNNING", count=1, state=None):
        task = str(uuid.uuid4())
        JobManager.create_job(task, URL, "view-token", SHA)
        stale = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
        conn = get_connection()
        try:
            conn.execute("UPDATE jobs SET status=?, worker_attempt_id=?, dispatch_count=?, "
                         "worker_heartbeat_at=?, pipeline_state=? WHERE task_id=?",
                         (status, "original", count, stale, json.dumps(state or {}), task))
            conn.commit()
        finally:
            conn.close()
        return task

    def test_starting_recovery_revokes_old_attempt(self):
        task = self.seed("STARTING")
        self.assertIn(task, [row["task_id"] for row in JobManager.get_waiting_jobs_ready()])
        attempt = JobManager.recover_stale_worker_claim(task)
        self.assertTrue(attempt)
        self.assertNotEqual(attempt, "original")
        JobManager.record_dispatch_failure(task, "late failure", "original")
        self.assertEqual(JobManager.get_job(task)["worker_attempt_id"], attempt)
        self.assertEqual(JobManager.get_job(task)["status"], "DISPATCHING")
        with self.assertRaises(ValueError):
            JobManager.save_worker_state(task, "original", "RUNNING", {})

    def test_exhausted_startup_is_terminal(self):
        task = self.seed("STARTING", count=3)
        self.assertIsNone(JobManager.recover_stale_worker_claim(task))
        job = JobManager.get_job(task)
        self.assertEqual(job["status"], "FAILED")
        self.assertIsNone(job["worker_attempt_id"])

    def test_publication_reservation_is_exclusive_and_fenced(self):
        task = self.seed(state={"last_completed_node": "security_verifier"})

        def reserve():
            try:
                return JobManager.begin_publication(task, "original")
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: reserve(), range(2)))
        self.assertEqual(sum(bool(x) for x in results), 1)
        publication_id = next(x for x in results if x)
        result = {"last_completed_node": "pr_author", "pr_publication_started": False}
        with self.assertRaises(ValueError):
            JobManager.save_worker_state(task, "original", "RUNNING", result)
        self.assertTrue(JobManager.save_worker_state(task, "original", "RUNNING",
                        {**result, "pr_publication_id": publication_id}))
        with self.assertRaises(ValueError):
            JobManager.begin_publication(task, "original")

    def test_interrupted_publication_never_replays(self):
        task = self.seed(state={"pr_publication_started": True, "pr_publication_id": "reserved"})
        self.assertIsNone(JobManager.recover_stale_worker_claim(task))
        job = JobManager.get_job(task)
        self.assertEqual(job["status"], "NEEDS_REVIEW")
        self.assertIsNone(job["worker_attempt_id"])
        self.assertFalse(job["pipeline_state"]["pr_retry_safe"])

    def test_nonfinite_hmac_timestamp_rejected(self):
        for timestamp in ("nan", "inf", "-inf"):
            request = Request({"type": "http", "method": "POST", "path": "/state",
                               "headers": [(b"x-worker-signature", b"sha256=invalid"),
                                           (b"x-timestamp", timestamp.encode())]})
            with self.assertRaises(HTTPException) as exc:
                asyncio.run(verify_worker_signature(request, "task"))
            self.assertEqual(exc.exception.status_code, 403)
            self.assertIn("Malformed timestamp", exc.exception.detail)

    def test_pinned_revision_requires_worker_commit_header(self):
        task = self.seed()
        request = Request({"type": "http", "method": "POST", "path": "/state",
                           "headers": [(b"x-worker-attempt-id", b"original"),
                                       (b"x-repo-url", URL.encode())]})
        with patch("api.worker_auth.verify_worker_signature", return_value=b""):
            with self.assertRaises(HTTPException) as exc:
                asyncio.run(validate_worker_attempt(request, task))
        self.assertEqual(exc.exception.status_code, 409)


if __name__ == "__main__":
    unittest.main()
