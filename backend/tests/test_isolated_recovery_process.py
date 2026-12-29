"""Controlled crash/restart and parallel task isolation on a disposable SQLite DB."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

from api.db import get_connection
from api.job_manager import JobManager, init_db

URL = "https://github.com/example/repo"
SHA = "a" * 40


class IsolatedRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, {"DB_PATH": str(self.root / "test.db"),
                                     "DATABASE_URL": "", "ENVIRONMENT": "development"})
        env.start()
        self.addCleanup(env.stop)
        init_db()
        self.child_env = dict(os.environ)
        from api import job_manager
        self.child_env["PYTHONPATH"] = str(Path(job_manager.__file__).resolve().parent.parent)

    def seed(self):
        task = str(uuid4())
        JobManager.create_job(task, URL, "test-view", SHA)
        attempt = JobManager.claim_waiting_job(task)
        self.assertTrue(attempt)
        JobManager.add_worker_event(task, attempt, "STARTING", "pipeline_started",
                                    {"repo_url": URL}, datetime.now(timezone.utc).isoformat())
        return task, attempt

    def test_killed_process_checkpoint_survives_and_replays(self):
        task, attempt = self.seed()
        cursor = JobManager.get_job(task)["last_sequence"]
        ready = self.root / "committed"
        script = """
import sys, time
from datetime import datetime, timezone
from pathlib import Path
from api.job_manager import JobManager
task, attempt, ready = sys.argv[1:]
state = {"last_completed_node": "repo_mapper", "knowledge_graph": {"language": "python"}}
assert JobManager.save_worker_state(task, attempt, "RUNNING", state)
JobManager.add_worker_event(task, attempt, "RUNNING", "agent_completed",
                            {"agent": "repo_mapper"}, datetime.now(timezone.utc).isoformat())
Path(ready).write_text("committed")
time.sleep(60)
"""
        proc = subprocess.Popen([sys.executable, "-c", script, task, attempt, str(ready)],
                                env=self.child_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 20
            while not ready.exists() and proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(ready.exists(), "child did not commit its checkpoint")
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)

        # Fresh process with no in-memory JobManager queues or worker state.
        reader = """
import asyncio, json, sys
from api.job_manager import JobManager
from api.sse import event_generator
async def main():
    task, cursor = sys.argv[1], int(sys.argv[2])
    snapshot = JobManager.get_job(task)
    stream = event_generator(task, cursor)
    ids = []
    try:
        while not ids or ids[-1] < snapshot["last_sequence"]:
            ids.append(int((await asyncio.wait_for(anext(stream), 3))["id"]))
    finally:
        await stream.aclose()
    print(json.dumps({"state": snapshot["pipeline_state"], "ids": ids,
                      "last": snapshot["last_sequence"]}))
asyncio.run(main())
"""
        output = subprocess.check_output([sys.executable, "-c", reader, task, str(cursor)],
                                         env=self.child_env, text=True, timeout=45)
        restored = json.loads(output.strip().splitlines()[-1])
        self.assertEqual(restored["state"]["last_completed_node"], "repo_mapper")
        self.assertEqual(restored["ids"], list(range(cursor + 1, restored["last"] + 1)))
        self.assertIsNone(JobManager.recover_stale_worker_claim(task))
        # Advance isolated lease age rather than sleep for the production threshold.
        past = (datetime.now(timezone.utc) - timedelta(minutes=6)).isoformat()
        conn = get_connection()
        try:
            conn.execute("UPDATE jobs SET worker_heartbeat_at=? WHERE task_id=?", (past, task))
            conn.commit()
        finally:
            conn.close()
        replacement = JobManager.recover_stale_worker_claim(task)
        self.assertTrue(replacement)
        self.assertNotEqual(attempt, replacement)
        with self.assertRaisesRegex(ValueError, "Stale worker attempt"):
            JobManager.save_worker_state(task, attempt, "RUNNING", {})
        self.assertEqual(JobManager.get_job(task)["pipeline_state"]["last_completed_node"], "repo_mapper")

    def test_parallel_job_state_and_events_are_isolated(self):
        jobs = [self.seed() for _ in range(3)]

        def write(item):
            task, attempt = item
            state = {"last_completed_node": "repo_mapper", "knowledge_graph": {"marker": task}}
            self.assertTrue(JobManager.save_worker_state(task, attempt, "RUNNING", state))
            JobManager.add_worker_event(task, attempt, "RUNNING", "agent_completed",
                                        {"marker": task}, datetime.now(timezone.utc).isoformat())

        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(write, jobs))
        for task, attempt in jobs:
            self.assertEqual(JobManager.get_job(task)["pipeline_state"]["knowledge_graph"]["marker"], task)
            markers = [e["data"]["marker"] for e in JobManager.get_events(task) if "marker" in e["data"]]
            self.assertEqual(markers, [task])
            other_attempt = next(a for t, a in jobs if t != task)
            with self.assertRaisesRegex(ValueError, "Stale worker attempt"):
                JobManager.save_worker_state(task, other_attempt, "RUNNING", {})


if __name__ == "__main__":
    unittest.main()
