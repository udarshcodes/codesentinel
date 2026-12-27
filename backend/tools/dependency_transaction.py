"""Restore unresolved dependency transactions without discarding independent repairs."""
from pathlib import PurePosixPath

from tools.safe_path import open_safe
from tools.safe_repo import safe_path_exists, safe_read_text

LOCKFILES = {
    "pyproject.toml": ("uv.lock", "poetry.lock"),
    "package.json": ("package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml"),
    "requirements.txt": (),
    "Cargo.toml": ("Cargo.lock",),
}


def capture_manifest(repo, path, originals):
    """Capture once, before any proposed mutation; never infer originals from patches."""
    manifest = PurePosixPath(path)
    if manifest.name not in LOCKFILES or path in originals:
        return
    paths = [path] + [str(manifest.parent / name) for name in LOCKFILES[manifest.name]]
    snapshot = {}
    for name in paths:
        if safe_path_exists(repo, name):
            content = safe_read_text(repo, name, max_bytes=2_000_001)
            if len(content) > 2_000_000:
                raise ValueError("Dependency baseline exceeds safe size limit")
            snapshot[name] = content
    originals[path] = snapshot


def rollback_dependencies(state, manifests, reason):
    originals = state.get("manifest_originals", {})
    restored = set()
    for manifest in sorted(set(manifests)):
        snapshot = originals.get(manifest)
        if not snapshot or manifest not in snapshot:
            raise ValueError("Cannot safely restore dependency manifest without an original baseline")
        for path, content in snapshot.items():
            with open_safe(state["repo_local_path"], path, "w", encoding="utf-8", newline="") as stream:
                stream.write(content)
            restored.add(path)
    blocked_ids = set()
    issues = []
    for issue in state.get("investigated_issues", []):
        issue = dict(issue)
        if set(issue.get("affected_files", [])) & set(manifests):
            if issue.get("remediation_mode") != "manual_review":
                issue.update(remediation_mode="manual_review", remediation_reason=reason)
            blocked_ids.add(issue.get("id"))
        issues.append(issue)
    patches = []
    for patch in state.get("patches", []):
        patch = dict(patch)
        if patch.get("file") in restored:
            patch.update(applied=False, excluded_from_validation=True, error=reason)
            blocked_ids.add(patch.get("patch_id"))
        patches.append(patch)
    return {
        "patches": patches,
        "investigated_issues": issues,
        "repair_plan": [plan for plan in state.get("repair_plan", []) if plan.get("issue_id") not in blocked_ids],
        "dependency_blocked_files": sorted(set(state.get("dependency_blocked_files", [])) | set(manifests)),
        "pr_error": "",
    }


def recover_uv_subset(state, manifest, proposals, resolve):
    """Retry a fresh batch of 2–4 authorized pins after explicit resolver conflict.

    Keep a single original-to-final lock journal; abort on infrastructure errors.
    """
    from tools.patch_applier import apply_patch
    from tools.repair_scope import apply_scoped_patch
    from tools.uv_lock_repair import LockResolutionConflict, lock_journal, validate_lock

    repo = state["repo_local_path"]
    lock = str(PurePosixPath(manifest).parent / "uv.lock")
    baseline = state.get("manifest_originals", {}).get(manifest, {})
    if not (2 <= len(proposals) <= 4 and manifest in baseline and lock in baseline):
        return None
    if any(p.get("file") != manifest or not p.get("applied") or not p.get("patch_text") for p in proposals):
        return None
    ids = {str(p.get("patch_id")) for p in proposals}
    if len(ids) != len(proposals):
        return None
    findings = {str(i.get("id")): i.get("original_finding", {}) for i in state.get("investigated_issues", [])}
    if any(findings.get(i, {}).get("ecosystem") != "PyPI" or not findings[i].get("recommended_version") for i in ids):
        return None

    def restore(snapshot):
        for path in (manifest, lock):
            with open_safe(repo, path, "w", encoding="utf-8", newline="") as stream:
                stream.write(snapshot[path])

    restore(baseline)
    kept = []
    current = dict(baseline)
    try:
        for proposal in proposals:
            patch = dict(proposal)
            result = apply_scoped_patch(apply_patch, state, patch["patch_text"], repo, manifest, patch["patch_id"])
            if not result["success"]:
                raise RuntimeError("Previously authorized pin could not be replayed.")
            try:
                resolve(repo, manifest)
            except LockResolutionConflict:
                restore(current)
                patch.update(applied=False, excluded_from_validation=True,
                             error="The proposed dependency versions could not produce a compatible lockfile for this pin; prior compatible pins retained.")
            else:
                current = {path: safe_read_text(repo, path) for path in (manifest, lock)}
            kept.append(patch)
        if not any(p["applied"] for p in kept) or validate_lock(current[lock]) == validate_lock(baseline[lock]):
            restore(baseline)
            return None
        kept.append(lock_journal(lock, baseline[lock], current[lock]))
        return kept
    except Exception:
        restore(baseline)
        return None
