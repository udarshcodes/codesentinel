"""Rebuild worker-owned workspaces without trusting paths saved by another attempt."""
import os
import shutil
import subprocess
import tempfile


def restore_workspace(state):
    """Return a fresh workspace for a checkpoint, or no path before mapping.

    A failed clone, checkout or replay never transfers ownership to the worker.
    A persisted path is not used even for cleanup.
    """
    checkpoint = state.get("last_completed_node")
    if not checkpoint:
        if any(isinstance(p, dict) and p.get("applied") for p in state.get("patches", [])):
            raise RuntimeError("Applied patches without a completed checkpoint cannot be restored safely.")
        return ""
    if checkpoint not in {
        "repo_mapper", "dependency_analyzer", "static_analysis", "bug_investigator",
        "repair_planner", "code_generator", "validator", "security_verifier", "pr_author",
    }:
        raise RuntimeError("Unrecognized workspace checkpoint.")

    from tools.subprocess_runner import clone_github_repo, get_safe_env
    from tools.patch_applier import apply_patch
    from tools.repair_scope import apply_scoped_patch

    repo_url = state.get("repo_url")
    if not repo_url:
        raise RuntimeError("Cannot reconstruct workspace: missing repository URL.")
    temp_base = os.getenv("TEMP_REPO_PATH", "/tmp/repos")
    os.makedirs(temp_base, exist_ok=True)
    new_path = tempfile.mkdtemp(prefix="codesentinel_", dir=temp_base)
    restored = False
    try:
        clone_github_repo(repo_url, new_path, os.environ.get("GITHUB_TOKEN", ""))
        env = get_safe_env(keep_github_token=False)
        subprocess.run(["git", "config", "core.hooksPath", "/dev/null"], cwd=new_path,
                       check=True, env=env, timeout=30, capture_output=True)
        sha = state.get("commit_sha")
        command = ["git", "-c", "core.hooksPath=/dev/null", "checkout"]
        if sha:
            command.append(sha)
        subprocess.run(command, cwd=new_path, check=True, env=env, timeout=30,
                       capture_output=True)
        if sha:
            head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=new_path,
                                  check=True, env=env, capture_output=True, text=True, timeout=30)
            if head.stdout.strip() != sha:
                raise RuntimeError("Base commit mismatch during workspace reconstruction.")

        for patch in state.get("patches", []):
            if isinstance(patch, dict) and patch.get("applied"):
                content = patch.get("patch") or patch.get("patch_text")
                if not content or not patch.get("file"):
                    raise RuntimeError("Persisted applied patch is missing secure replay content or file.")
                result = apply_scoped_patch(apply_patch, state, content, new_path,
                                            patch["file"], patch.get("patch_id"))
                if not result.get("success"):
                    raise RuntimeError("Failed to reapply persisted patch during reconstruction.")
        restored = True
        return new_path
    finally:
        if not restored:
            shutil.rmtree(new_path, ignore_errors=True)
