// Historical evidence: benchmark PR #25 and the corresponding run report.
// No credentials, API response IDs, or live approval data are included.
export const sampleRun = {
  repo: 'https://github.com/udarshcodes/codesentinel-benchmark',
  pullRequest: 'https://github.com/udarshcodes/codesentinel-benchmark/pull/25',
  findings: 59,
  investigated: 51,
  attempts: 28,
  applied: 28,
  scanCleared: 14,
  testsPassed: 10,
  review: 5,
  advisory: 22,
  suites: ['Python', 'Node.js', 'Go', 'Rust', 'Java'],
  excerpt: [
    ['labcore/expressions.py', 'Dynamic eval execution', 'Scan cleared'],
    ['labcore/orders.py', 'can_edit_report authorization behavior', 'Tests passed'],
    ['labcore/expressions.py', 'Weak MD5 password digest', 'Needs review'],
    ['labcore/records.py', 'Potential N+1 query', 'Batch fallback'],
    ['labcore/cycle_a.py', 'Circular import dependency', 'Deferred cycle'],
  ],
  patch: [
    ' def can_edit_report(role):',
    '-    return role != "viewer"',
    "+    return type(role) is str and role in ('admin', 'editor')",
  ],
}
