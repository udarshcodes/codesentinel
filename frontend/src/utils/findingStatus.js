export function normalizeSeverity(severity) {
  const value = String(severity ?? '').trim().toLowerCase()
  const aliases = {critical: 'critical', high: 'high', error: 'high', medium: 'medium', warning: 'medium',
    low: 'low', info: 'low', informational: 'low'}
  return Object.hasOwn(aliases, value) ? aliases[value] : 'unrated'
}


export function requiresManualReview(issue) {
  return issue.remediation_mode === 'manual_review' &&
    (Boolean(issue.review_required) || ['high', 'critical', 'unrated'].includes(normalizeSeverity(issue.severity || issue.original_finding?.severity)))
}

export function hasManualSecurityReview(state) {
  return (state.investigated_issues || []).some(issue => requiresManualReview(issue) &&
    String(issue.category || issue.original_finding?.category || '').toLowerCase() === 'security')
}

// Review classifications belong to the validated, material workspace revision.
// A fallback may produce multiple diagnostic records for one original finding.
export function postRepairReviewIds(state) {
  const latest = state.validation_results?.at(-1)
  const empty = {deferred: new Set(), fallback: new Set()}
  if (state.security_verification_pending || state.scanners_failed || state.security_infrastructure_error ||
      latest?.passed !== true || latest?.tests_executed !== true || latest.build_failed ||
      latest.suite_failed || latest.infrastructure_error) return empty
  const failed = new Set([...(latest.failed_issue_ids || []), ...(state.unplanned_issue_ids || [])].map(String))
  const ids = new Set((state.investigated_issues || []).filter(issue => {
    const id = String(issue.id)
    const path = issue.original_finding?.file || issue.file || issue.affected_files?.[0]
    return issue.id != null && !failed.has(id) &&
      (!Array.isArray(state.material_files) || state.material_files.includes(path)) &&
      (state.patches || []).some(p => String(p.patch_id ?? p.issue_id ?? p.issue) === id &&
        p.applied && !p.excluded_from_validation && (!p.file || p.file === path))
  }).map(issue => String(issue.id)))
  const fallback = new Set((state.security_retry_context || [])
    .filter(item => item.kind === 'compatibility_fallback' && item.issue_id != null && ids.has(String(item.issue_id)))
    .map(item => String(item.issue_id)))
  const deferred = new Set((state.deferred_cycle_issue_ids || []).map(String).filter(id => ids.has(id)))
  return {deferred, fallback}
}

export const reviewStatuses = ['Needs Review', 'Deferred Cycle', 'Batch Fallback', 'Rejected', 'Unresolved']
