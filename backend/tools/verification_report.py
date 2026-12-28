"""Describe verification and repair attempts without leaking patch source."""

import re


def describe_rejected_attempts(patches):
    """Report the rejected proposals, including those recovered on retry.

    Never copy raw stderr or generated source: failed search anchors can
    contain credentials or arbitrary repository text.
    """
    reasons = (
        ("The proposed dependency versions could not produce a compatible lockfile for this pin", "Dependency constraint conflict; compatible pins retained"),
        ("The proposed dependency versions could not produce", "Dependency lock regeneration failed; original dependencies restored"),
        ("Search block not found", "Search anchor not found in current source"),
        ("Ambiguous", "Search anchor is ambiguous"),
        ("Malformed SEARCH/REPLACE", "Malformed search/replace proposal"),
        ("Malformed patch delimiter", "Malformed patch delimiter"),
        ("Unexpected text outside SEARCH/REPLACE", "Unexpected text outside patch blocks"),
        ("Unclosed patch wrapper", "Unclosed patch wrapper"),
        ("No <<<SEARCH>>>", "Missing search/replace proposal"),
        ("Empty SEARCH", "Empty search anchor"),
        ("No replacements", "No material replacement"),
        ("SyntaxError after patch", "Python syntax check failed"),
        ("Structured file syntax error", "Structured file syntax check failed"),
        ("Repair requires manual review", "Protected repair scope"),
        ("Repair requires approval", "Approval required"),
        ("Batch repair must", "Batch compatibility contract"),
        ("Batch compatibility fallback must", "Previously verified batch fallback"),
        ("Rejected", "Repair safety or behavior guard"),
        ("Role policy", "Role policy requires review"),
        ("Path traversal", "Unsafe target path"),
        ("File not found", "Target file unavailable"),
    )
    latest_applied = {}
    rejected = []
    for index, patch in enumerate(patches, 1):
        key = (str(patch.get("patch_id")), str(patch.get("file") or ""))
        if patch.get("applied") is True and not patch.get("excluded_from_validation"):
            latest_applied[key] = index
        elif patch.get("applied") is False:
            rejected.append((index, key, patch))
    if not rejected:
        return ""
    lines = [f"\n\n### Rejected patch attempts ({len(rejected)})",
             "Historical proposal rejections are not necessarily final finding failures. "
             "A later applied proposal still requires validation."]
    for index, (identifier, path), patch in rejected[:30]:
        safe_path = path if re.fullmatch(r"[a-zA-Z0-9_./-]{1,240}", path) else "target file"
        safe_id = identifier if re.fullmatch(r"[0-9]{1,12}", identifier) else "unknown"
        error = str(patch.get("error") or "")
        reason = next((label for prefix, label in reasons if error.startswith(prefix)),
                      "Other rejection (see CodeSentinel report)")
        recovered = safe_id != "unknown" and latest_applied.get((identifier, path), 0) > index
        status = "later proposal applied" if recovered else "no later applied proposal"
        lines.append(f"- Attempt {index}, finding {safe_id}, `{safe_path}`: {reason}; {status}.")
    if len(rejected) > 30:
        lines.append(f"- {len(rejected) - 30} additional rejected attempts; see CodeSentinel report.")
    return "\n".join(lines)



def describe_post_repair_reviews(state):
    if state.get("security_verification_pending"):
        return ""
    sections = []
    if not state.get("security_infrastructure_error") and not state.get("scanners_failed"):
        deferred = {str(i) for i in state.get("deferred_cycle_issue_ids", [])}
        if deferred:
            lines = [f"\n\n### Deferred dependency cycles ({len(deferred)})",
                     "Eager import cycle mitigated; structural dependency remains and requires review."]
            for issue in state.get("investigated_issues", []):
                if str(issue.get("id")) not in deferred:
                    continue
                finding = issue.get("original_finding") or {}
                location = f" ({finding.get('file', '?')}:{finding.get('line', '?')})"
                lines.append(f"- {finding.get('issue') or issue.get('description') or 'Deferred dependency cycle'}{location}")
            sections.append("\n".join(lines))
    residuals = state.get("security_retry_context") or []
    if residuals:
        fallback_ids = {str(item["issue_id"]) for item in residuals
                        if item.get("kind") == "compatibility_fallback" and item.get("issue_id") is not None}
        lines = ["\n\n### Post-repair verification diagnostics",
                 "Residual findings or coverage gaps require review; diagnostics are scan sites, not unique findings."]
        if fallback_ids:
            sites = sum(item.get("kind") == "compatibility_fallback" and item.get("issue_id") is not None
                        for item in residuals)
            lines.append(f"Compatibility fallbacks: {len(fallback_ids)} finding(s), {sites} diagnostic site(s).")
        labels = {"scanner_failure": "Coverage incomplete", "manual_review": "Manual review required",
                  "compatibility_fallback": "Compatibility fallback — review required"}
        for item in residuals:
            label = labels.get(item.get("kind"), item.get("severity", "Risk"))
            location = f" ({item['file']}:{item.get('line', '?')})" if item.get("file") else ""
            lines.append(f"- **{label}**{location}: {item.get('issue', str(item))}")
        sections.append("\n".join(lines))
    return "".join(sections)
