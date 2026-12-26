"""Describe residual verification results without conflating scan sites with findings."""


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
