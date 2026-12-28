"""Protect blocking manual-review and unapproved repair scopes during patching.

A plan authorizes a fix, not arbitrary edits to other findings in the file.
Use stable Python function identities rather than stale baseline line numbers.
When no unambiguous scope can be identified, fail closed for that file.
"""
import ast

from tools.pipeline_outcome import requires_manual_review


def _path(value):
    return str(value or "").replace("\\", "/")


def _protected_scopes(state, path):
    denied = {str(plan.get("issue_id")) for plan in state.get("repair_plan", [])
              if plan.get("status") == "rejected" or
              (plan.get("risk_level") == "high-risk" and plan.get("status") != "approved")}
    for issue in state.get("investigated_issues", []):
        if not (requires_manual_review(issue) or str(issue.get("id")) in denied):
            continue
        finding = issue.get("original_finding") or {}
        # A dependency finding is scoped to its package, not the entire manifest.
        # Verified manifest/lockfile transactions have their own guards.
        if finding.get("package") and finding.get("ecosystem"):
            continue
        affected = {_path(p) for p in issue.get("affected_files", [])}
        if finding.get("file") or issue.get("file"):
            affected.add(_path(finding.get("file") or issue.get("file")))
        if _path(path) not in affected:
            continue
        yield finding.get("symbol") or (finding.get("test_evidence") or {}).get("symbol")


def _function_source(source, symbol):
    """Exact function text, including decorators and trailing inline comments."""
    tree = ast.parse(source)
    # Reject ambiguous names (including shadowing nested definitions).
    matches = [node for node in ast.walk(tree)
               if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
               and node.name == symbol]
    if len(matches) != 1 or matches[0] not in tree.body or isinstance(matches[0], ast.ClassDef):
        return None
    node = matches[0]
    start = min([node.lineno] + [d.lineno for d in node.decorator_list])
    return "\n".join(source.splitlines()[start - 1:node.end_lineno])


def repair_scope_guard(state, path):
    """Return a pre-write guard, or None when no blocking source scope exists."""
    scopes = set(_protected_scopes(state, path))
    if not scopes:
        return None

    def check(before, after):
        if before == after:
            return None
        if not path.endswith(".py") or None in scopes:
            return "Repair requires manual review: a protected finding in this file has no unambiguous editable scope."
        try:
            for symbol in sorted(scopes):
                original = _function_source(before, symbol)
                updated = _function_source(after, symbol)
                if original is None or original != updated:
                    return f"Repair requires manual review: attempted change to protected symbol {symbol}."
        except (SyntaxError, ValueError, TypeError):
            return "Repair requires manual review: protected source scope could not be verified."
        return None

    return check


def _manifest_contract_changed(path, before, after):
    """Dependency updates must not change executable or test configuration."""
    import json
    import tomllib
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    try:
        if name == "package.json":
            def config(text):
                data = json.loads(text)
                return {k: v for k, v in data.items() if k not in
                        {"dependencies", "devDependencies", "peerDependencies", "optionalDependencies"}}
        elif name == "pyproject.toml":
            def config(text):
                data = tomllib.loads(text)
                project = data.get("project", {})
                for key in ("dependencies", "optional-dependencies"):
                    project.pop(key, None)
                data.pop("dependency-groups", None)
                return data
        else:
            return False
        return config(before) != config(after)
    except (ValueError, TypeError, AttributeError):
        return True


def apply_scoped_patch(apply_patch, state, patch_text, repo, path, issue_id=None):
    """Enforce the same boundary during generation and trusted replay."""
    if issue_id is not None:
        if any(str(issue.get("id")) == str(issue_id) and issue.get("remediation_mode") == "manual_review"
               for issue in state.get("investigated_issues", [])):
            return {"success": False, "stderr": "Repair requires manual review: this finding is not authorized for automatic edits."}
        if any(str(plan.get("issue_id")) == str(issue_id) and
               (plan.get("status") == "rejected" or
                (plan.get("risk_level") == "high-risk" and plan.get("status") != "approved"))
               for plan in state.get("repair_plan", [])):
            return {"success": False, "stderr": "Repair requires approval: this patch is not authorized."}
    from tools.test_evidence import is_test_file, protected_inline_tests_changed
    if is_test_file(path):
        return {"success": False, "stderr": "Test files are immutable repair contracts."}
    guard = repair_scope_guard(state, path)
    if path.endswith(".rs"):
        protected_source = guard

        def protect_inline(before, after):
            if protected_inline_tests_changed(path, before, after):
                return "Inline Rust tests are immutable repair contracts."
            return protected_source(before, after) if protected_source else None

        guard = protect_inline
    if path.replace("\\", "/").rsplit("/", 1)[-1] in {"package.json", "pyproject.toml"}:
        previous_manifest_guard = guard

        def protect_manifest(before, after):
            if _manifest_contract_changed(path, before, after):
                return "Manifest repair cannot change executable or test configuration."
            return previous_manifest_guard(before, after) if previous_manifest_guard else None

        guard = protect_manifest
    from tools.role_policy import role_policy_guard
    role_guard = role_policy_guard(state, path, issue_id, repo)
    if role_guard is not None:
        protected = guard
        def combined(before, after):
            return (protected(before, after) if protected else None) or role_guard(before, after)
        guard = combined
    from tools.batch_compatibility import batch_compatibility_guard
    batch_guard = batch_compatibility_guard(state, path, issue_id)
    if batch_guard is not None:
        previous_guard = guard
        def combined_batch(before, after):
            return (previous_guard(before, after) if previous_guard else None) or batch_guard(before, after)
        guard = combined_batch
    if guard is None:
        return apply_patch(patch_text, repo, path)
    return apply_patch(patch_text, repo, path, change_guard=guard)
