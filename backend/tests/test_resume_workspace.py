"""Real temporary Git workspaces, with only the remote transport substituted."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools.resume_workspace import restore_workspace


class ResumeWorkspaceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.workspaces = self.root / "workspaces"
        self.workspaces.mkdir()
        self.source = self.root / "source"
        self.source.mkdir()
        self.git("init", "-q", cwd=self.source)
        (self.source / "app.py").write_text("value = 1\n")
        self.git("add", "app.py", cwd=self.source)
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", "baseline", cwd=self.source)
        self.sha = self.git("rev-parse", "HEAD", cwd=self.source).strip()
        self.old = self.root / "old-worker"
        self.old.mkdir()
        (self.old / "sentinel").write_text("unchanged")
        env = patch.dict(os.environ, {"TEMP_REPO_PATH": str(self.workspaces), "GITHUB_TOKEN": "test-only"})
        env.start()
        self.addCleanup(env.stop)
        clone = patch("tools.subprocess_runner.clone_github_repo", side_effect=self.local_clone)
        self.clone = clone.start()
        self.addCleanup(clone.stop)

    @staticmethod
    def git(*args, cwd):
        return subprocess.check_output(["git", *args], cwd=cwd, text=True, stderr=subprocess.STDOUT, timeout=20)

    def local_clone(self, url, target, token):
        self.git("clone", "-q", str(self.source), target, cwd=self.root)

    def state(self, **kwargs):
        return {"repo_url": "https://github.com/example/repo", "commit_sha": self.sha,
                "repo_local_path": str(self.old), "last_completed_node": "repo_mapper",
                "patches": [], **kwargs}

    def test_before_mapping_does_not_clone_or_touch_old_path(self):
        self.assertEqual(restore_workspace(self.state(last_completed_node="")), "")
        self.clone.assert_not_called()
        self.assertEqual(list(self.workspaces.iterdir()), [])
        self.assertEqual((self.old / "sentinel").read_text(), "unchanged")

    def test_restore_pinned_revision_and_replay(self):
        patch_text = "<<<SEARCH>>>\nvalue = 1\n<<<REPLACE>>>\nvalue = 2\n<<<END>>>"
        new = Path(restore_workspace(self.state(patches=[
            {"file": "app.py", "applied": True, "patch_id": 1, "patch_text": patch_text}
        ])))
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=new).strip(), self.sha)
        self.assertEqual((new / "app.py").read_text(), "value = 2\n")
        self.assertEqual((self.old / "sentinel").read_text(), "unchanged")
        self.assertEqual((self.source / "app.py").read_text(), "value = 1\n")

    def test_clone_failure_cleans_new_path(self):
        self.clone.side_effect = RuntimeError("transport failed")
        with self.assertRaises(RuntimeError):
            restore_workspace(self.state())
        self.assertEqual(list(self.workspaces.iterdir()), [])
        self.assertTrue(self.old.is_dir())

    def test_checkout_failure_cleans_new_path(self):
        with self.assertRaises(subprocess.CalledProcessError):
            restore_workspace(self.state(commit_sha="b" * 40))
        self.assertEqual(list(self.workspaces.iterdir()), [])
        self.assertTrue(self.old.is_dir())

    def test_patch_failure_cleans_new_path(self):
        with self.assertRaisesRegex(RuntimeError, "missing secure replay"):
            restore_workspace(self.state(patches=[{"file": "app.py", "applied": True}]))
        self.assertEqual(list(self.workspaces.iterdir()), [])
        self.assertTrue(self.old.is_dir())

    def test_unknown_checkpoint_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, "Unrecognized workspace checkpoint"):
            restore_workspace(self.state(last_completed_node="unknown_agent"))
        self.clone.assert_not_called()

    def test_applied_patch_without_checkpoint_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, "without a completed checkpoint"):
            restore_workspace(self.state(last_completed_node="", patches=[{"applied": True}]))
        self.clone.assert_not_called()


if __name__ == "__main__":
    unittest.main()
