"""Shared scanner identities for investigation and verification."""
import re

_SEVERITY = {"info": 0, "low": 1, "warning": 2, "medium": 2, "error": 3, "high": 3, "critical": 4}


def _finding_identity(finding):
    """Only merge known equivalent scanner rules with matching locations.

    Do not fuzzy-match model descriptions: different vulnerabilities can share
    a source line. Preserve all contributing scanner records for review.
    """
    rule = str(finding.get("rule") or "").lower()
    tool = finding.get("tool")
    issue = str(finding.get("issue") or "")
    path = str(finding.get("file") or "").replace("\\", "/")
    line = finding.get("line")
    family = None
    if rule in {"b307", "no-eval"} or rule.endswith(("python-eval-untrusted", "javascript-eval")):
        family = "dynamic-eval"
    elif rule == "b602" or rule.endswith("python-shell-command"):
        family = "shell-execution"
    elif rule == "b105" or (tool == "secrets_scanner" and issue.startswith("Hardcoded password detected")):
        family = "hardcoded-password"
    elif tool == "redos_checker":
        family = "redos"
    if family and path and isinstance(line, int) and line > 0:
        return family, path, line

    # Circular imports from the dependency graph and Pylint use different
    # punctuation/anchor locations. Match the complete named cycle, not a file.
    if tool == "circular_dep_checker" or finding.get("package") == "Internal Architecture" or rule == "r0401":
        match = re.search(r"(?:circular (?:dependency|import) detected:\s*|cyclic import\s*\()([^)]*?(?:->|→)[^)]*)", issue, re.I)
        if match:
            cycle_text = match.group(1).split(". Circular imports", 1)[0]
            parts = [part.strip().rstrip(".").removesuffix(".py").replace("/", ".") for part in re.split(r"->|→", cycle_text)]
            if len(parts) >= 2 and all(re.fullmatch(r"[\w.]+", part) for part in parts):
                if parts[0] == parts[-1]:
                    parts.pop()
                return "circular-import", min(tuple(parts[i:] + parts[:i]) for i in range(len(parts)))
    return None


def _group_findings(findings):
    groups = {}
    duplicates = {}
    primary = {}
    for idx, finding in enumerate(findings):
        key = _finding_identity(finding)
        if key is None:
            primary[idx] = finding
            continue
        groups.setdefault(key, []).append((idx, finding))
    for entries in groups.values():
        idx, finding = max(entries, key=lambda pair: _SEVERITY.get(str(pair[1].get("severity", "")).lower(), 0))
        merged = dict(finding)
        if _finding_identity(finding)[0] in {"dynamic-eval", "shell-execution", "hardcoded-password", "redos"}:
            merged["category"] = "security"
        if len(entries) > 1:
            merged["related_findings"] = [dict(item) for other, item in entries if other != idx]
        primary[idx] = merged
        for other, item in entries:
            if other != idx:
                duplicates[other] = {"finding_index": other, "finding": item,
                                     "reason": f"Duplicate scanner evidence grouped with finding {idx}.",
                                     "duplicate_of": idx}
    return primary, duplicates
