"""Bounded, read-only mapping from pytest failures to local implementation symbols.

Test output is untrusted diagnostic evidence, not a command, a file-write
instruction, or proof of root cause. Only direct, unambiguous local imports
are mapped; unresolved/ambiguous test failures remain validation diagnostics.
"""
import ast
import os
import re

from tools.safe_repo import safe_read_text, safe_walk

_MAX_FAILURES = 50
_IGNORED = {"node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", "vendor", "dist", "build", "target"}


def is_test_file(path):
    parts = path.replace("\\", "/").split("/")
    name = parts[-1]
    return any(part in {"test", "tests", "__tests__"} for part in parts[:-1]) or (
        name.startswith("test_") or name.endswith(("_test.py", ".test.js", ".spec.js", ".test.ts", ".spec.ts", "_test.go"))
    )


def has_python_tests(repo):
    if not repo or not os.path.isdir(repo):
        return False
    for count, (root, dirs, files, _) in enumerate(safe_walk(repo)):
        if count >= 5000:
            return False
        dirs[:] = [d for d in dirs if d not in _IGNORED and not d.startswith(".")]
        if any(f.endswith(".py") and (f.startswith("test_") or f.endswith("_test.py")) for f in files):
            return True
    return False


def _parse(repo, path):
    try:
        text = safe_read_text(repo, path, max_bytes=256_000)
        return text, ast.parse(text)
    except (OSError, ValueError, SyntaxError):
        return "", None


def pytest_failure_targets(repo, logs):
    """Return conservative evidence for direct imported function calls in failed tests."""
    targets = {}
    lines = [line for line in logs.splitlines() if line.startswith("FAILED ")][:_MAX_FAILURES]
    for line in lines:
        match = re.match(r"FAILED ([\w./-]+\.py)::([\w:]+)(?:\[[^\]]*\])?(?:\s|$)", line)
        if not match:
            continue
        test_file, node = match.groups()
        if any(part in {"", ".", ".."} for part in test_file.split("/")) or not is_test_file(test_file):
            continue
        test_text, test_tree = _parse(repo, test_file)
        if test_tree is None:
            continue
        # Match the complete class/function node path, avoiding duplicate test names.
        body = test_tree.body
        test = None
        for part in node.split("::"):
            matches = [item for item in body if isinstance(item, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == part]
            if len(matches) != 1:
                test = None
                break
            test = matches[0]
            body = test.body
        if not isinstance(test, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        imported = {}
        for item in test_tree.body:
            if not isinstance(item, ast.ImportFrom) or item.level or not item.module:
                continue
            for alias in item.names:
                if alias.name != "*":
                    imported[alias.asname or alias.name] = (item.module, alias.name)
        calls = {n.func.id for n in ast.walk(test) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        candidates = []
        for name in sorted(calls & imported.keys()):
            module, symbol = imported[name]
            for prefix in ("", "src/"):
                path = prefix + module.replace(".", "/") + ".py"
                if is_test_file(path):
                    continue
                _, tree = _parse(repo, path)
                if tree is None:
                    continue
                for item in tree.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == symbol:
                        candidates.append((path, symbol, item.lineno, item.end_lineno))
        if len(candidates) != 1:
            continue
        path, symbol, start, end = candidates[0]
        key = (path, symbol)
        target = targets.setdefault(key, {"file": path, "symbol": symbol, "line": start, "end_line": end, "tests": []})
        # Preserve actual assertions and test fixture contracts for code generation,
        # but limit context and never select a test as the repair destination.
        snippet = ast.get_source_segment(test_text, test) or ""
        if len(target["tests"]) < 3:
            target["tests"].append({"node": f"{test_file}::{node}", "diagnostic": line[:500], "source": snippet[:2600]})
    return list(targets.values())


def enrich_findings(repo, findings, logs):
    """Attach test evidence to scanner findings, or add a new functional finding."""
    updated = [dict(finding) for finding in findings]
    for target in pytest_failure_targets(repo, logs):
        existing = [finding for finding in updated if finding.get("file") == target["file"] and
                    isinstance(finding.get("line"), int) and target["line"] <= finding["line"] <= target["end_line"] and
                    finding.get("remediation_mode") != "manual_review" and finding.get("tool") not in
                    {"dead_code_detector", "dead_file_checker", "long_method_detector", "css_quality_checker"}]
        if existing:
            for finding in existing:
                finding["test_evidence"] = target
            continue
        updated.append({"file": target["file"], "line": target["line"], "symbol": target["symbol"],
                        "tool": "pytest_baseline", "category": "functional", "severity": "HIGH",
                        "issue": f"Existing test failure involving {target['symbol']}; inspect the test contract and implementation.",
                        "test_evidence": target})
    return updated


def failed_patch_ids(repo, logs, patches, issues):
    """Associate failures with actual planned implementation symbols/files, not the last patch."""
    targets = pytest_failure_targets(repo, logs)
    by_id = {str(issue.get("id")): issue for issue in issues}
    matched = []
    for patch in patches:
        issue_id = patch.get("patch_id")
        if issue_id is None:
            continue
        finding = by_id.get(str(issue_id), {}).get("original_finding", {})
        evidence = finding.get("test_evidence") or {}
        file = patch.get("file")
        for target in targets:
            if file != target["file"]:
                continue
            if evidence.get("symbol") and evidence["symbol"] != target["symbol"]:
                continue
            # Without a pre-patch symbol identity, the file is the conservative
            # attribution boundary (line numbers may have shifted after editing).
            matched.append(issue_id)
            break
    return matched
