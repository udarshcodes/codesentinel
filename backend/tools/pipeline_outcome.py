"""Distinguish finishing execution from delivering a verified repair."""


def requires_manual_review(issue):
    severity = str(issue.get("severity") or (issue.get("original_finding") or {}).get("severity") or "").strip().lower()
    return issue.get("remediation_mode") == "manual_review" and (
        bool(issue.get("review_required")) or severity not in {"low", "info", "informational", "medium", "warning"}
    )


def has_unresolved_advisories(state):
    # Uninvestigated detections are unresolved, even if all attempted repairs passed.
    planned = {str(f['issue_id']) for f in state.get('repair_plan', []) if 'issue_id' in f}
    applied = {str(p.get('patch_id')) for p in state.get('patches', []) if isinstance(p, dict) and p.get('applied')}
    return bool(state.get('deferred_cycle_issue_ids') or state.get('uninvestigated_findings') or state.get('unplanned_issue_ids') or (planned - applied)) or any(requires_manual_review(issue) for issue in state.get('investigated_issues', []))


def pipeline_outcome(state):
    if state.get('scanners_failed') or state.get('pipeline_error') or has_unresolved_advisories(state):
        return 'NEEDS_REVIEW'
    patches = state.get('patches') or []
    if not patches:
        return 'NEEDS_REVIEW' if state.get('repair_plan') or state.get('baseline_test_status') in {'FAILED', 'UNAVAILABLE', 'SKIPPED'} else 'COMPLETED'
    latest = (state.get('validation_results') or [{}])[-1]
    if (latest.get('passed') is not True or latest.get('tests_executed') is not True
            or latest.get('infrastructure_error') or latest.get('suite_failed') or latest.get('build_failed')
            or state.get('security_verified') is not True or not state.get('pr_url') or state.get('pr_error')):
        return 'NEEDS_REVIEW'
    return 'COMPLETED'


def invalidated_security_evidence():
    """Security evidence belongs to the workspace revision that was scanned."""
    return {"security_verified": False, "security_retry_context": [],
            "security_retry_issue_ids": [], "scan_cleared_issue_ids": [], "deferred_cycle_issue_ids": [], "security_retryable": False,
            "security_infrastructure_error": False,
            "security_verification_pending": True}
