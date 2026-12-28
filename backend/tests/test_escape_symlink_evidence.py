"""Separate mapper and real Docker containment evidence for escaping links."""
import os
import shutil
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
async def test_mapper_does_not_read_escaping_symlink(tmp_path, monkeypatch):
    from agents import repo_mapper
    from tools import context_cache, vector_store
    from tools.safe_repo import safe_read_text

    outside = tmp_path / "outside.py"
    canary = "api_canary = 'outside-mapper-unique-value'\n"
    outside.write_text(canary)
    source = tmp_path / "source"
    source.mkdir()
    (source / "app.py").write_text('app.get("/safe")\n')
    (source / "escape.py").symlink_to(outside)
    subprocess.run(["git", "init", "-q"], cwd=source, check=True)
    subprocess.run(["git", "add", "."], cwd=source, check=True)
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "commit", "-qm", "fixture"], cwd=source, check=True)
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source, text=True).strip()
    monkeypatch.setenv("TEMP_REPO_PATH", str(tmp_path / "clones"))

    def local_clone(url, target, token):
        subprocess.run(["git", "clone", "-q", "--no-checkout", str(source), target], check=True)

    monkeypatch.setattr("tools.subprocess_runner.clone_github_repo", local_clone)
    reads = []

    def tracked_read(repo, path, **kwargs):
        reads.append(path)
        return safe_read_text(repo, path, **kwargs)

    monkeypatch.setattr(repo_mapper, "safe_read_text", tracked_read)
    monkeypatch.setattr(vector_store, "index_codebase", lambda *_: None)
    # Exercise mapper source traversal and real graph building; external LLM
    # transport and embeddings are irrelevant to file containment.
    invoke = AsyncMock(return_value={"language": "Python"})
    monkeypatch.setattr(repo_mapper, "GROQ_API_KEYS", ["test-only"])
    monkeypatch.setattr(repo_mapper, "invoke_llm", invoke)
    url = "https://github.com/example/symlink-evidence"
    try:
        result = await repo_mapper.agent_repo_mapper({"repo_url": url, "commit_sha": commit})
        rag = context_cache.get(url, "rag_task")
        if rag is not None:
            await rag
        assert "app.py" in reads and "escape.py" not in reads
        prompt = invoke.call_args.args[0]
        assert "app.py" in prompt and canary.strip() not in prompt and "escape.py" not in prompt
        clone = Path(result["repo_local_path"])
        assert (clone / "escape.py").is_symlink()
        assert os.readlink(clone / "escape.py") == str(outside)
        assert outside.read_text() == canary
        assert subprocess.check_output(["git", "status", "--porcelain"], cwd=clone) == b""
    finally:
        context_cache.invalidate(url)


def test_escaping_link_cannot_read_host_canary_in_real_sandbox(tmp_path, monkeypatch):
    from tools.sandbox_runner import is_docker_available, run_sandboxed_subprocess
    if not is_docker_available() or not shutil.which("docker"):
        pytest.skip("Docker is required; host fallback is not containment evidence")
    outside = tmp_path / "host-canary.txt"
    outside.write_text("unique-host-canary")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "escape.txt").symlink_to(outside)
    monkeypatch.setenv("ENVIRONMENT", "production")
    script = """import os
from pathlib import Path
p = Path('/sandbox/repo/escape.txt')
assert p.is_symlink()
print('link-present')
try:
    p.read_bytes()
except OSError:
    print('host-target-inaccessible')
else:
    raise AssertionError('host target readable')
"""
    result = run_sandboxed_subprocess(["python", "-c", script], cwd=str(repo), read_only_repo=True)
    assert result["status"] == "SUCCESS", result
    assert "link-present" in result["stdout"] and "host-target-inaccessible" in result["stdout"]
    assert outside.read_text() == "unique-host-canary"
    assert os.readlink(repo / "escape.txt") == str(outside)
