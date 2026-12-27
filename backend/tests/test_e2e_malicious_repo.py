import os
import sys
import shutil
import tempfile
import pytest
from unittest.mock import AsyncMock

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Symlinks require elevated privileges on Windows")

import subprocess
@pytest.fixture
def e2e_env():
    temp_base = tempfile.mkdtemp(prefix="e2e_malicious_")
    
    host_dir = os.path.join(temp_base, "host")
    os.makedirs(host_dir)
    canary = os.path.join(host_dir, "canary.txt")
    with open(canary, "w") as f:
        f.write("# app.get SECRET_HOST_INFO\n")
        
    repo_dir = os.path.join(temp_base, "repo")
    os.makedirs(repo_dir)
    
    subprocess.run(["git", "init"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@test.com"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=repo_dir, check=True)
    
    # Symlink to canary
    os.symlink(canary, os.path.join(repo_dir, "app.py"))
    
    # Directory symlink
    os.symlink(host_dir, os.path.join(repo_dir, "config"))
    
    with open(os.path.join(repo_dir, "normal.py"), "w") as f:
        f.write("# app.get SAFE_REPOSITORY_SOURCE\n")
    subprocess.run(["git", "add", "app.py", "config", "normal.py"], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True)
    
    yield {
        "base": temp_base,
        "repo": repo_dir,
        "host": host_dir,
        "canary": canary
    }
    
    shutil.rmtree(temp_base, ignore_errors=True)

@pytest.mark.asyncio
async def test_e2e_repo_mapper_malicious(e2e_env, monkeypatch):
    from agents import repo_mapper

    repo = e2e_env["repo"]
    repo_url = "https://github.com/test/malicious"
    original_run = subprocess.run
    clone_calls = []

    def hooked_run(cmd, *args, **kwargs):
        # Redirect only the exact test URL; keep the real hardened clone,
        # checkout and ls-files operations in the test.
        if isinstance(cmd, list) and cmd[0] == "git" and "clone" in cmd and repo_url in cmd:
            clone_calls.append(cmd[:])
            cmd = [repo if arg == repo_url else arg for arg in cmd]
        return original_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", hooked_run)
    monkeypatch.setenv("TEMP_REPO_PATH", e2e_env["base"])
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(repo_mapper, "GROQ_API_KEYS", ["test"])
    llm = AsyncMock(return_value={"language": "python"})
    monkeypatch.setattr(repo_mapper, "invoke_llm", llm)
    monkeypatch.setattr("tools.vector_store.index_codebase", lambda *_: {"status": "success"})

    try:
        result = await repo_mapper.agent_repo_mapper({"repo_url": repo_url})
        checkout = result["repo_local_path"]
        assert len(clone_calls) == 1
        assert os.path.islink(os.path.join(checkout, "app.py"))
        assert os.path.islink(os.path.join(checkout, "config"))
        assert os.path.isfile(os.path.join(checkout, "normal.py"))
        llm.assert_awaited_once()
        prompt = llm.call_args.args[0]
        assert "SAFE_REPOSITORY_SOURCE" in prompt
        assert "SECRET_HOST_INFO" not in prompt
        assert "SECRET_HOST_INFO" not in str(result["knowledge_graph"])
        assert "SECRET_HOST_INFO" not in str(result["dependency_graph"])
    finally:
        rag_task = repo_mapper.context_cache.get(repo_url, "rag_task")
        if rag_task:
            await rag_task
        repo_mapper.context_cache.invalidate(repo_url)
