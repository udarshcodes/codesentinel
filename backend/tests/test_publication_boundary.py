"""Publication must never trust incomplete diff evidence or mutate test contracts."""
from unittest.mock import Mock

import pytest

from agents import pr_author


@pytest.mark.asyncio
async def test_persisted_test_patch_blocked_before_publication(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "test-only")
    network = Mock(side_effect=AssertionError("test patch reached publication"))
    monkeypatch.setattr("tools.github_client.check_token_permissions", network)
    state = {"repo_url": "https://github.com/example/repo", "repo_local_path": str(tmp_path),
             "patches": [{"file": "nested/labels.test.js", "applied": True, "patch_text": "test patch"}]}
    result = await pr_author.agent_pr_author(state)
    assert not result["pr_url"] and "test files" in result["pr_error"]
    network.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [{"status": "FAILED", "stdout": ""},
                                {"status": "SUCCESS", "stdout": "app.py", "stdout_truncated": True}])
@pytest.mark.parametrize("stage", ["staged", "unstaged"])
async def test_incomplete_diff_evidence_blocks_push(tmp_path, monkeypatch, bad, stage):
    analyzed = tmp_path / "analyzed"
    analyzed.mkdir()
    workspace = tmp_path / "trusted"
    workspace.mkdir()
    (workspace / "app.py").write_text("value = 1\n")
    monkeypatch.setenv("GITHUB_TOKEN", "test-only")
    monkeypatch.setattr("tools.github_client.check_token_permissions", Mock())
    monkeypatch.setattr("tools.github_client.create_trusted_pr_workspace", Mock(return_value=str(workspace)))
    monkeypatch.setattr("tools.github_client.prepare_repo_for_push", Mock(return_value={
        "base_branch": "benchmark-360", "base_sha": "a" * 40}))
    push = Mock(side_effect=AssertionError("incomplete diff reached push"))
    monkeypatch.setattr("tools.github_client.commit_and_push", push)
    monkeypatch.setattr("tools.auth.is_lease_lost", lambda: False)

    def git_result(cmd, **kwargs):
        return bad if ("--staged" in cmd) == (stage == "staged") else {"status": "SUCCESS", "stdout": "app.py\n"}

    monkeypatch.setattr(pr_author, "run_isolated_subprocess", git_result)
    result = await pr_author.agent_pr_author({
        "repo_url": "https://github.com/example/repo", "repo_local_path": str(analyzed),
        "patches": [{"file": "app.py", "applied": True,
                     "patch_text": "<<<SEARCH>>>\nvalue = 1\n<<<REPLACE>>>\nvalue = 2\n<<<END>>>"}]})
    assert not result["pr_url"] and "complete staged and unstaged" in result["pr_error"]
    push.assert_not_called()
    assert not workspace.exists()


def test_trusted_replay_preserves_inline_rust_tests(tmp_path):
    from tools.patch_applier import apply_patch
    from tools.repair_scope import apply_scoped_patch

    path = tmp_path / "lib.rs"
    original = "pub fn value() -> u32 { 1 }\n#[cfg(test)]\nmod tests { #[test] fn checks() { assert_eq!(super::value(), 2); } }\n"
    path.write_text(original)
    tampering = ("<<<SEARCH>>>\n" + original.rstrip() + "\n<<<REPLACE>>>\n"
                 + original.replace("super::value(), 2", "super::value(), 1").rstrip() + "\n<<<END>>>")
    result = apply_scoped_patch(apply_patch, {}, tampering, str(tmp_path), "lib.rs")
    assert not result["success"]
    assert path.read_text() == original
    repair = ("<<<SEARCH>>>\npub fn value() -> u32 { 1 }\n<<<REPLACE>>>\n"
              "pub fn value() -> u32 { 2 }\n<<<END>>>")
    assert apply_scoped_patch(apply_patch, {}, repair, str(tmp_path), "lib.rs")["success"]
    assert path.read_text() == original.replace("-> u32 { 1 }", "-> u32 { 2 }")


@pytest.mark.parametrize("filename,source,repair,tampered", [
    ("package.json", '{"scripts":{"test":"node --test"},"dependencies":{"lib":"1.0"}}',
     '{"scripts":{"test":"node --test"},"dependencies":{"lib":"2.0"}}',
     '{"scripts":{"test":"true"},"dependencies":{"lib":"2.0"}}'),
    ("pyproject.toml", '[project]\ndependencies=["lib==1.0"]\n[tool.pytest.ini_options]\naddopts="-q"',
     '[project]\ndependencies=["lib==2.0"]\n[tool.pytest.ini_options]\naddopts="-q"',
     '[project]\ndependencies=["lib==2.0"]\n[tool.pytest.ini_options]\naddopts="--ignore=tests"'),
])
def test_dependency_repair_cannot_suppress_tests(tmp_path, filename, source, repair, tampered):
    from tools.patch_applier import apply_patch
    from tools.repair_scope import apply_scoped_patch
    target = tmp_path / filename
    target.write_text(source + "\n")
    def proposal(after):
        return f"<<<SEARCH>>>\n{source}\n<<<REPLACE>>>\n{after}\n<<<END>>>"
    rejected = apply_scoped_patch(apply_patch, {}, proposal(tampered), str(tmp_path), filename)
    assert not rejected["success"]
    assert target.read_text() == source + "\n"
    assert apply_scoped_patch(apply_patch, {}, proposal(repair), str(tmp_path), filename)["success"]
    assert target.read_text() == repair + "\n"


@pytest.mark.asyncio
async def test_net_zero_replay_never_pushes_or_opens_pr(tmp_path, monkeypatch):
    import subprocess
    analyzed = tmp_path / "analyzed"
    analyzed.mkdir()
    workspace = tmp_path / "trusted"
    workspace.mkdir()

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=workspace, text=True, timeout=20)
    git("init", "-q")
    (workspace / "app.py").write_text("value = 1\n")
    git("add", "app.py")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "baseline")
    sha = git("rev-parse", "HEAD").strip()
    monkeypatch.setenv("GITHUB_TOKEN", "test-only")
    monkeypatch.setattr("tools.github_client.check_token_permissions", Mock())
    monkeypatch.setattr("tools.github_client.create_trusted_pr_workspace", Mock(return_value=str(workspace)))
    monkeypatch.setattr("tools.github_client.prepare_repo_for_push", Mock(return_value={
        "base_branch": "main", "base_sha": sha}))
    monkeypatch.setattr("tools.auth.is_lease_lost", lambda: False)
    push = Mock(side_effect=AssertionError("net-zero replay reached push"))
    publish = Mock(side_effect=AssertionError("net-zero replay reached publication"))
    monkeypatch.setattr("tools.github_client.commit_and_push", push)
    monkeypatch.setattr("tools.github_client.open_pull_request", publish)
    def real_git(cmd, **kwargs):
        assert kwargs["cwd"] == str(workspace)
        return {"status": "SUCCESS", "stdout": git(*cmd[1:])}
    monkeypatch.setattr(pr_author, "run_isolated_subprocess", real_git)
    patches = [
        {"file": "app.py", "applied": True, "patch_text":
         f"<<<SEARCH>>>\nvalue = {before}\n<<<REPLACE>>>\nvalue = {after}\n<<<END>>>"}
        for before, after in [(1, 2), (2, 1)]
    ]
    result = await pr_author.agent_pr_author({"repo_url": "https://github.com/example/repo",
        "commit_sha": sha, "repo_local_path": str(analyzed), "patches": patches})
    assert not result["pr_url"] and result["pr_error"] == "No valid code changes were generated."
    push.assert_not_called()
    publish.assert_not_called()
    assert not workspace.exists()
