"""Per-finding post-repair evidence; never a substitute for the security gate."""

from tools.finding_identity import _finding_identity


def _records(finding):
    return [finding, *finding.get("related_findings", [])]


def _matches(original, residual):
    left, right = _finding_identity(original), _finding_identity(residual)
    if left and right and left[0] == right[0] == "circular-import":
        return left == right
    if not original.get("file") or original["file"] != residual.get("file"):
        return False
    # Ignore old line numbers: another repair can shift or relocate the defect.
    if left and right and left[0] == right[0]:
        return True
    if left and left[0] == "shell-execution" and residual.get("tool") == "bandit" and residual.get("rule") in {"B603", "B607"}:
        return True
    if original.get("tool") != residual.get("tool"):
        return False
    # Without stable rule IDs, conservatively retain any finding from the same
    # checker in this file; messages and line numbers can change after a patch.
    return not (original.get("rule") and residual.get("rule")) or original["rule"] == residual["rule"]


def scan_cleared_issues(state, fresh_findings, coverage, clean_dependencies=()):
    """Return IDs supported by actual covered scans and successful validation."""
    latest = (state.get("validation_results") or [{}])[-1]
    if (latest.get("passed") is not True or latest.get("tests_executed") is not True
            or latest.get("suite_failed") or latest.get("build_failed")
            or latest.get("infrastructure_error") or state.get("scanners_failed")):
        return []
    applied = {(str(p.get("patch_id")), p.get("file")) for p in state.get("patches", [])
               if p.get("applied") is True and not p.get("excluded_from_validation")}
    failed = {str(i) for i in latest.get("failed_issue_ids", [])}
    failed.update(str(i) for i in state.get("unplanned_issue_ids", []))
    failed.update(str(i) for i in state.get("unresolvable_fixes", []))
    eligible = {str(p.get("issue_id")) for p in state.get("repair_plan", [])
                if p.get("status") != "rejected" and
                (p.get("risk_level") != "high-risk" or p.get("status") == "approved")}
    residuals = [record for f in fresh_findings for record in _records(f)]
    result = []
    for issue in state.get("investigated_issues", []):
        identifier = str(issue.get("id"))
        original = issue.get("original_finding") or {}
        path = original.get("file")
        if (identifier not in eligible or identifier in failed or (identifier, path) not in applied
                or issue.get("remediation_mode") == "manual_review" or original.get("remediation_mode") == "manual_review"):
            continue
        if original.get("cve") not in (None, "", "N/A"):
            # An exact updated pin must have actually received a clean OSV
            # response. No finding in an incomplete audit is not evidence.
            key = (path, original.get("ecosystem"), original.get("package"), original.get("recommended_version"))
            if key in clean_dependencies and not any(
                r.get("ecosystem") == key[1] and r.get("package") == key[2]
                and r.get("cve") not in (None, "", "N/A") for r in residuals):
                result.append(issue["id"])
            continue
        evidence = _records(original)
        if not all(r.get("file") in coverage.get(r.get("tool"), []) for r in evidence):
            continue
        if any(_matches(r, residual) for r in evidence for residual in residuals):
            continue
        result.append(issue["id"])
    return result


def deferred_cycle_issues(state, fresh_findings):
    """Record positive evidence of a deferred (not eliminated) original cycle."""
    latest = (state.get("validation_results") or [{}])[-1]
    if (latest.get("passed") is not True or latest.get("tests_executed") is not True
            or latest.get("suite_failed") or latest.get("build_failed")
            or latest.get("infrastructure_error") or state.get("scanners_failed")):
        return []
    applied = {(str(p.get("patch_id")), p.get("file")) for p in state.get("patches", [])
               if p.get("applied") is True and not p.get("excluded_from_validation")}
    eligible = {str(p.get("issue_id")) for p in state.get("repair_plan", [])
                if p.get("status") != "rejected" and
                (p.get("risk_level") != "high-risk" or p.get("status") == "approved")}
    failed = {str(i) for key in ("unplanned_issue_ids", "unresolvable_fixes") for i in state.get(key, [])}
    failed.update(str(i) for i in latest.get("failed_issue_ids", []))
    eager, deferred = set(), set()
    for finding in fresh_findings:
        for record in _records(finding):
            if record.get("tool") == "circular_dep_checker":
                eager.add(_finding_identity(record))
            elif record.get("tool") == "deferred_cycle_checker":
                message = record.get("issue", "")
                if not message.startswith("Deferred dependency cycle: "):
                    continue
                cycle = message.split(". No direct eager-import cycle", 1)[0]
                deferred.add(_finding_identity({**record, "tool": "circular_dep_checker",
                                               "issue": cycle.replace("Deferred dependency cycle:", "Circular dependency detected:", 1)}))
    result = []
    for issue in state.get("investigated_issues", []):
        original = issue.get("original_finding") or {}
        key = _finding_identity(original)
        identifier = str(issue.get("id"))
        if (key and key[0] == "circular-import" and key in deferred and key not in eager
                and identifier in eligible and identifier not in failed
                and (identifier, original.get("file")) in applied
                and issue.get("remediation_mode") != "manual_review"
                and original.get("remediation_mode") != "manual_review"):
            result.append(issue["id"])
    return result
