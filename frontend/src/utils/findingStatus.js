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
