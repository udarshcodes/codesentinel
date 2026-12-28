import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import LandingPage from '../components/landing/LandingPage';
import DiffViewer from '../components/dashboard/DiffViewer';
import FindingsPanel from '../components/dashboard/FindingsPanel';
import PipelineView from '../components/dashboard/PipelineView';
import PRSummary from '../components/dashboard/PRSummary';
import { credentialStore } from '../services/credentialStore';

vi.mock('../components/landing/Hero', () => ({ default: () => null }));

afterEach(() => { cleanup(); vi.unstubAllGlobals(); sessionStorage.clear(); });

describe('audit regressions', () => {
  it('shows a failed submission in the real landing page', () => {
    render(<LandingPage repoUrlInput="https://github.com/udarshcodes/setu"
      setRepoUrlInput={() => {}} startAnalysis={() => {}} errorMsg="Connection timed out" />);
    expect(screen.getByRole('alert').textContent).toBe('Connection timed out');
  });

  it('can receive patches after an empty first render', () => {
    const { rerender } = render(<DiffViewer state={{ patches: [] }} />);
    rerender(<DiffViewer state={{ patches: [{ file: 'app.py', applied: true }] }} />);
    expect(screen.getByText('app.py')).toBeTruthy();
  });

  it('retries with the task credential and displays hydrated confidence', async () => {
    credentialStore.setViewToken('task-a', 'token-a');
    const fetchMock = vi.fn().mockResolvedValue({ ok: true });
    vi.stubGlobal('fetch', fetchMock);
    const { rerender } = render(<PRSummary state={null} />);
    rerender(<PRSummary state={{ task_id: 'task-a', status: 'FAILED', pr_error: 'GitHub preflight failed', pr_retry_safe: true, confidence: 85, patches: [{file: 'app.py', applied: true}] }} />);
    expect(screen.getByText('85.0', { exact: false })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Retry Pull Request Creation' }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/v1/job/task-a/retry-pr', {
      method: 'POST', headers: { Authorization: 'Bearer token-a' }
    }));
  });
});

it('keeps critical findings in the high filter and requires security before marking fixes resolved', () => {
  render(<FindingsPanel state={{ status: 'COMPLETED', investigated_issues: [
    { id: 1, title: 'Critical issue', severity: 'critical', category: 'security' },
    { id: 2, title: 'High issue', severity: 'high', category: 'Security' }
  ], patches: [{ patch_id: 1, applied: true }], validation_results: [{ passed: true }], security_verified: false }} />);
  const severity = screen.getAllByRole('combobox')[0];
  fireEvent.change(severity, { target: { value: 'high' } });
  expect(screen.getByText('Critical issue')).toBeTruthy();
  expect(screen.getByText('High issue')).toBeTruthy();
  fireEvent.change(screen.getAllByRole('combobox')[2], { target: { value: 'fixed' } });
  expect(screen.queryByText('Critical issue')).toBeNull();
  expect(screen.queryByText('High issue')).toBeNull();
});

it('does not count completed mapping/planning stages as verified repairs', () => {
  render(<PipelineView state={{status: 'COMPLETED', completed_nodes: ['repo_mapper', 'dependency_analyzer', 'repair_planner']}} />);
  expect(screen.queryByText(/Verified$/)).toBeNull();
});

it('reports applied and validation evidence separately from security verification', () => {
  render(<FindingsPanel state={{status: 'COMPLETED', investigated_issues: [{id: 0, title: 'Timeout issue', severity: 'high'}],
    patches: [{patch_id: 0, applied: true}], validation_results: [{passed: true}], security_verified: false}} />);
  fireEvent.click(screen.getByRole('button', {name: /Timeout issue/}));
  expect(screen.getByText('Remediation applied:').textContent).toContain('Yes');
  expect(screen.getByText('Validation passed:').textContent).toContain('Yes');
  expect(screen.queryByText('Fixed')).toBeTruthy(); // Only the filter option, never the issue status.
});

it('does not offer a futile publication retry for invalid persisted patch history', () => {
  render(<PRSummary state={{status: 'COMPLETED', pr_error: 'Patch re-application failed on trusted workspace: search missing'}} />);
  expect(screen.queryByRole('button', {name: 'Retry Pull Request Creation'})).toBeNull();
  expect(screen.getByText(/start a new analysis/)).toBeTruthy();
});

it('renders finite patch group counts and application rate', () => {
  render(<DiffViewer state={{patches: [{file:'app.py',applied:true},{file:'app.py',applied:false}]}} />);
  expect(screen.getByRole('button', {name: /app.py 2 attempts 1 applied 1 rejected/})).toBeTruthy();
  expect(screen.queryByText('NaN')).toBeNull();
  expect(screen.getByText('50.0%')).toBeTruthy();
});


it('shows advisory-only completion without a futile PR retry', () => {
  render(<PRSummary state={{status: 'COMPLETED', pr_error: 'No automatic repairs selected; advisory findings require manual review.', patches: []}} />);
  expect(screen.getAllByText('Analysis complete — no automatic changes').length).toBeGreaterThan(0);
  expect(screen.queryByRole('button', {name: 'Retry Pull Request Creation'})).toBeNull();
});


it('does not show a final PR failure during a repair retry', () => {
  const {container} = render(<PRSummary state={{status:'RUNNING',pr_error:'Temporary repair failure',patches:[]}} />);
  expect(container.textContent).toBe('');
});

it('keeps update advisories filterable without calling them unresolved repairs', () => {
  render(<FindingsPanel state={{status:'COMPLETED', investigated_issues:[{id:0,description:'Outdated dependency: example',severity:'low',affected_files:['package.json'],remediation_mode:'manual_review'}],patches:[]}} />);
  fireEvent.change(screen.getByRole('combobox',{name:'Filter status'}),{target:{value:'advisory'}});
  expect(screen.getByRole('button',{name:/Outdated dependency: example.*Advisory/})).toBeTruthy();
  expect(screen.queryByRole('button',{name:/Outdated dependency: example.*Unresolved/})).toBeNull();
});

it('labels a review-required PR as draft even when retained source fixes pass checks', () => {
  render(<PRSummary state={{status:'NEEDS_REVIEW',pr_url:'https://github.com/example/project/pull/1',
    validation_results:[{passed:true,tests_executed:true}],security_verified:true}} />);
  expect(screen.getByText('Draft Pull Request Created')).toBeTruthy();
  expect(screen.queryByText('Pull Request Ready')).toBeNull();
});

it('keeps unpatched critical dependencies in the review filter and shows the actual reason', () => {
  render(<FindingsPanel state={{status:'NEEDS_REVIEW',investigated_issues:[{
    id:0,description:'Vulnerable package',severity:'critical',category:'quality',affected_files:['pyproject.toml'],
    original_finding:{package:'example'},remediation_mode:'manual_review',remediation_reason:'No compatible clean release exists.'
  }],patches:[]}} />);
  fireEvent.change(screen.getByRole('combobox',{name:'Filter status'}),{target:{value:'needs review'}});
  fireEvent.click(screen.getByRole('button',{name:/Vulnerable package.*Needs Review/}));
  expect(screen.getByText('No compatible clean release exists.')).toBeTruthy();
  expect(screen.queryByText(/A newer version alone/)).toBeNull();
});

it('accounts for dismissed and uninvestigated findings and shows no fix confidence when no patches exist', () => {
  render(<PRSummary state={{status:'NEEDS_REVIEW', patches:[], repair_plan:[], confidence_score:0,
    pr_error:'No automatic repairs selected; some findings could not be investigated and require manual review.',
    static_findings:[{issue:'Placeholder'}, {issue:'Unresolved scan'}],
    dismissed_findings:[{finding:{issue:'Placeholder'}, reason:'Public information'}],
    uninvestigated_findings:[{finding:{issue:'Unresolved scan'}, reason:'Invalid response'}]}} />);
  expect(screen.getByText('N/A')).toBeTruthy();
  expect(screen.queryByText('0.0')).toBeNull();
  expect(screen.getAllByText('Not Run')).toHaveLength(2);
  expect(screen.getByText('Dismissed findings (1)')).toBeTruthy();
  expect(screen.getByText('Uninvestigated findings — manual review required (1)')).toBeTruthy();
  expect(screen.getByText('Invalid response')).toBeTruthy();
  expect(screen.queryByText('Unaccounted Detections:')).toBeNull();
});

it('does not show dismissed raw findings as active findings', () => {
  const {container} = render(<FindingsPanel state={{status:'COMPLETED',
    static_findings:[{issue:'Dismissed placeholder'}], investigated_issues:[],
    dismissed_findings:[{finding:{issue:'Dismissed placeholder'},reason:'Public information'}]}} />);
  expect(container.textContent).toBe('');
});

it('distinguishes rejected patch attempts from a GitHub publication failure', () => {
  render(<PRSummary state={{status:'NEEDS_REVIEW', patches:[{file:'app.py', applied:false}],
    confidence_score:0, pr_error:'No valid code changes were generated: all patch attempts were rejected.'}} />);
  expect(screen.getAllByText('No publishable changes').length).toBeGreaterThan(0);
  expect(screen.queryByText('Pull Request Generation Failed')).toBeNull();
});

it('counts duplicate scanner evidence separately and does not claim security verification ran after a planning failure', () => {
  render(<PRSummary state={{status:'FAILED', patches:[], repair_plan:[],
    static_findings:[{issue:'Primary'}, {issue:'Duplicate'}],
    investigated_issues:[{id:0}], unplanned_issue_ids:[0],
    dismissed_findings:[{finding:{issue:'Duplicate'}, duplicate_of:0, reason:'Grouped evidence'}]}} />);
  expect(screen.getByText('Grouped Duplicate Detections:')).toBeTruthy();
  expect(screen.getByText('Grouped duplicate scanner evidence (1)')).toBeTruthy();
  expect(screen.getByText('Findings Without Repair Plan:')).toBeTruthy();
  expect(screen.getAllByText('Not Run')).toHaveLength(2);
  expect(screen.queryByText('Unaccounted Detections:')).toBeNull();
});

it('shows separate test suite outcomes even when another suite failed', () => {
  render(<PRSummary state={{status: 'NEEDS_REVIEW', patches: [{file:'app.py', applied:true}], pr_url:'https://github.com/example/repo/pull/1', validation_results: [{
    passed: false, tests_executed: false, test_suites: [
      {name: 'Python', status: 'FAILED', logs: '1 failed'},
      {name: 'Node.js (package.json)', status: 'SUCCESS', logs: '4 passed'},
      {name: 'Go', status: 'NO_TESTS', logs: 'no test files'}
    ]
  }]}} />);
  expect(screen.getByText('Test suite results')).toBeTruthy();
  expect(screen.getByText('Python')).toBeTruthy();
  expect(screen.getByText('Node.js (package.json)')).toBeTruthy();
  expect(screen.getByText('No tests found')).toBeTruthy();
  expect(screen.getByText('Completed with Review Required')).toBeTruthy();
});

it('accounts for scanner severity aliases and keeps unknown severity filterable', () => {
  render(<FindingsPanel state={{status:'NEEDS_REVIEW', investigated_issues:[
    {id:1,title:'Scanner error',severity:'ERROR'},
    {id:2,title:'Scanner warning',severity:'warning'},
    {id:3,title:'Scanner info',severity:'INFO'},
    {id:4,title:'Unclassified severity',severity:'unexpected'}
  ]}} />);
  const severity = screen.getByRole('combobox', {name:'Filter severity'});
  for (const [value, title] of [['high','Scanner error'],['medium','Scanner warning'],['low','Scanner info'],['unrated','Unclassified severity']]) {
    fireEvent.change(severity, {target:{value}});
    expect(screen.getByText(title)).toBeTruthy();
    expect(screen.queryAllByRole('button').filter(button => /Scanner error|Scanner warning|Scanner info|Unclassified severity/.test(button.textContent))).toHaveLength(1);
  }
});

it('distinguishes missing scanner coverage from residual vulnerabilities after passing tests', () => {
  render(<PRSummary state={{status:'NEEDS_REVIEW', pr_url:'https://github.com/example/repo/pull/1',
    validation_results:[{passed:true,tests_executed:true,test_suites:[{name:'Node.js (package.json)',status:'SUCCESS'}]}],
    security_infrastructure_error:true, security_verified:false, security_retry_count:1,
    security_retry_context:[
      {kind:'scanner_failure',tool:'Cargo clippy',issue:'Clippy is missing'},
      {tool:'bandit',file:'app.py',line:3,issue:'Unsafe execution'},
      {kind:'compatibility_fallback',tool:'js_perf_checker',file:'web.js',line:8,issue:'Legacy lookup fallback'}
    ]}} />);
  expect(screen.getByText('Coverage Incomplete', {exact:true})).toBeTruthy();
  expect(screen.getByText('Clippy is missing')).toBeTruthy();
  expect(screen.getByText('Unsafe execution')).toBeTruthy();
  expect(screen.getByText('Compatibility fallback — review required')).toBeTruthy();
  expect(screen.getByText('Legacy lookup fallback')).toBeTruthy();
  expect(screen.getByText('Residual finding')).toBeTruthy();
  expect(screen.getByText('Draft Pull Request Created')).toBeTruthy();
});

it('shows matching functional test evidence independently of residual security findings', () => {
  const state = {
    status: 'NEEDS_REVIEW', security_verified: false, material_files: ['app.py', 'web.js'],
    investigated_issues: [
      {id: 1, description: 'Mapped Python failure', severity: 'high', original_finding: {file: 'app.py', category: 'functional', test_evidence: {suite: 'Python', tests: [{node: 'test_app.py::test_behavior'}]}}},
      {id: 2, description: 'Unexecuted Node suite', severity: 'high', original_finding: {file: 'web.js', category: 'functional', test_evidence: {suite: 'Node.js (package.json)', tests: [{node: 'test.js'}]}}},
      {id: 3, description: 'Security finding', severity: 'high', original_finding: {file: 'app.py', category: 'security', test_evidence: {suite: 'Python', tests: [{node: 'test_app.py::test_behavior'}]}}}
    ],
    patches: [1, 2, 3].map(patch_id => ({patch_id, applied: true})),
    validation_results: [{passed: true, tests_executed: true, test_suites: [{name: 'Python', status: 'SUCCESS'}, {name: 'Node.js (package.json)', status: 'NO_TESTS'}]}]
  };
  render(<FindingsPanel state={state} />);
  fireEvent.change(screen.getByRole('combobox', {name: 'Filter status'}), {target: {value: 'tests passed'}});
  expect(screen.getByText('Mapped Python failure')).toBeTruthy();
  expect(screen.queryByText('Unexecuted Node suite')).toBeNull();
  expect(screen.queryByText('Security finding')).toBeNull();
});

it('separates blocking manual findings from advisories even when an old scan says verified', () => {
  render(<PRSummary state={{status:'NEEDS_REVIEW', pr_url:'https://github.com/example/project/pull/1',
    investigated_issues:[
      {id:1, severity:'high', category:'security', remediation_mode:'manual_review'},
      {id:2, severity:'low', remediation_mode:'manual_review'}
    ], validation_results:[{passed:true,tests_executed:true}], security_verified:true}} />);
  expect(screen.getByText('Advisory Findings:').nextElementSibling.textContent).toBe('1');
  expect(screen.getByText('Blocking Manual Reviews (Plan):').nextElementSibling.textContent).toBe('1');
  expect(screen.getByText('Scan passed; manual review required')).toBeTruthy();
  expect(screen.getByText('Draft Pull Request Created')).toBeTruthy();
});

it('keeps successful mapped suites visible when another language fails', () => {
  render(<FindingsPanel state={{
    status: 'NEEDS_REVIEW', security_verified: false, material_files: ['app.py', 'web.js'],
    investigated_issues: [
      {id: 1, description: 'Python collection failure', severity: 'high', original_finding: {file: 'app.py', category: 'functional', test_evidence: {suite: 'Python', tests: [{node: 'test_app.py::test_behavior'}]}}},
      {id: 2, description: 'Node behavior repaired', severity: 'high', original_finding: {file: 'web.js', category: 'functional', test_evidence: {suite: 'Node.js (package.json)', tests: [{node: 'test.js'}]}}}
    ],
    patches: [1, 2].map(patch_id => ({patch_id, applied: true})),
    validation_results: [{passed: false, tests_executed: false, suite_failed: true, failed_issue_ids: [1],
      test_suites: [{name: 'Python', status: 'FAILED'}, {name: 'Node.js (package.json)', status: 'SUCCESS'}]}]
  }} />);
  fireEvent.change(screen.getByRole('combobox', {name: 'Filter status'}), {target: {value: 'tests passed'}});
  expect(screen.getByText('Node behavior repaired')).toBeTruthy();
  expect(screen.queryByText('Python collection failure')).toBeNull();
});

it('does not display residual evidence from a previous security scan when validation blocks the current scan', () => {
  render(<PRSummary state={{
    status: 'NEEDS_REVIEW', security_verification_pending: true, security_verified: false,
    completed_nodes: ['validator', 'security_verifier', 'pr_author'], security_retry_count: 2,
    security_retry_context: [{issue: 'Stale finding from previous patch'}],
    validation_results: [{passed: false, suite_failed: true, tests_executed: false}],
    pr_url: 'https://github.com/example/repo/pull/1'
  }} />);
  expect(screen.getByText('Not Run')).toBeTruthy();
  expect(screen.queryByText('Stale finding from previous patch')).toBeNull();
  expect(screen.getByText('Completed with Review Required')).toBeTruthy();
});

it('shows scan-cleared findings independently of unresolved security and refuses stale or non-material evidence', () => {
  const state = {
    status: 'NEEDS_REVIEW', security_verified: false, material_files: ['a.py'],
    scan_cleared_issue_ids: [1, 3],
    investigated_issues: [
      {id: 1, description: 'Cleared scanner finding', severity: 'high', original_finding: {file: 'a.py', category: 'security'}},
      {id: 2, description: 'Residual scanner finding', severity: 'high', original_finding: {file: 'a.py', category: 'security'}},
      {id: 3, description: 'Non-material patch', severity: 'high', original_finding: {file: 'b.py', category: 'security'}}
    ],
    patches: [1, 2, 3].map(patch_id => ({patch_id, applied: true})),
    validation_results: [{passed: true, tests_executed: true}]
  };
  const {rerender} = render(<FindingsPanel state={state} />);
  fireEvent.change(screen.getByRole('combobox', {name: 'Filter status'}), {target: {value: 'scan cleared'}});
  expect(screen.getByText('Cleared scanner finding')).toBeTruthy();
  expect(screen.queryByText('Residual scanner finding')).toBeNull();
  expect(screen.queryByText('Non-material patch')).toBeNull();
  rerender(<FindingsPanel state={{...state, security_verification_pending: true}} />);
  expect(screen.queryByText('Cleared scanner finding')).toBeNull();
});

it('reports a deferred cycle as review-required, never scan-cleared, and invalidates stale evidence', () => {
  const state = {
    status: 'NEEDS_REVIEW', security_verified: true, material_files: ['a.py'],
    scan_cleared_issue_ids: [], deferred_cycle_issue_ids: [1],
    investigated_issues: [{id: 1, description: 'Circular dependency', severity: 'high',
      original_finding: {file: 'a.py', category: 'dependency'}}],
    patches: [{patch_id: 1, applied: true}],
    validation_results: [{passed: true, tests_executed: true}]
  };
  const {rerender} = render(<FindingsPanel state={state} />);
  fireEvent.change(screen.getByRole('combobox', {name: 'Filter status'}), {target: {value: 'needs review'}});
  expect(screen.getByText('Circular dependency')).toBeTruthy();
  expect(screen.getByTitle(/structural dependency cycle remains/)).toBeTruthy();
  fireEvent.change(screen.getByRole('combobox', {name: 'Filter status'}), {target: {value: 'scan cleared'}});
  expect(screen.queryByText('Circular dependency')).toBeNull();
  fireEvent.change(screen.getByRole('combobox', {name: 'Filter status'}), {target: {value: 'deferred cycle'}});
  expect(screen.getByText('Circular dependency')).toBeTruthy();
  rerender(<FindingsPanel state={{...state, security_verification_pending: true}} />);
  expect(screen.queryByText('Circular dependency')).toBeNull();
});

it('links fallback diagnostics to unique original findings and keeps deferred cycles visible in the summary', () => {
  const state = {
    status: 'NEEDS_REVIEW', security_verified: false,
    pr_url: 'https://github.com/example/repo/pull/1', material_files: ['a.py', 'b.js', 'c.py'],
    scan_cleared_issue_ids: [0], deferred_cycle_issue_ids: [2],
    investigated_issues: [
      {id: 0, description: 'Python batch candidate', severity: 'high', original_finding: {file: 'a.py', category: 'performance'}},
      {id: 1, description: 'JavaScript batch candidate', severity: 'high', original_finding: {file: 'b.js', category: 'performance'}},
      {id: 2, description: 'Deferred import', severity: 'high', original_finding: {file: 'c.py', category: 'dependency'}},
      {id: 3, description: 'Credential review', severity: 'high', remediation_mode: 'manual_review', original_finding: {file: 'c.py', category: 'security'}}
    ],
    patches: [0, 1, 2].map(patch_id => ({patch_id, applied: true})),
    validation_results: [{passed: true, tests_executed: true}],
    security_retry_context: [
      {kind: 'compatibility_fallback', issue_id: 0, file: 'a.py', line: 8, issue: 'Legacy Python lookup'},
      {kind: 'compatibility_fallback', issue_id: 1, file: 'b.js', line: 12, issue: 'Legacy JS lookup'},
      {kind: 'compatibility_fallback', issue_id: 1, file: 'b.js', line: 18, issue: 'Missing JS row lookup'}
    ]
  };
  const {rerender} = render(<><FindingsPanel state={state}/><PRSummary state={state}/></>);
  expect(screen.getAllByTitle(/original lookup fallback remains/)).toHaveLength(2);
  expect(screen.getByText('Batch Fallback Findings:').nextElementSibling.textContent).toBe('2');
  expect(screen.getByText('Deferred Cycle Findings:').nextElementSibling.textContent).toBe('1');
  expect(screen.getByText('Blocking Manual Reviews (Plan):').nextElementSibling.textContent).toBe('1');
  fireEvent.change(screen.getByRole('combobox', {name: 'Filter status'}), {target: {value: 'batch fallback'}});
  expect(screen.getByText('Python batch candidate')).toBeTruthy();
  expect(screen.queryByText('Deferred import')).toBeNull();
  rerender(<><FindingsPanel state={{...state, security_verification_pending: true}}/><PRSummary state={{...state, security_verification_pending: true}}/></>);
  expect(screen.queryByText('Python batch candidate')).toBeNull();
  expect(screen.queryByText('Batch Fallback Findings:')).toBeNull();
  expect(screen.queryByText('Deferred Cycle Findings:')).toBeNull();
});

it('shows explicit approval denial and no pending downstream stages or retry action', () => {
  const state = { status: 'NEEDS_REVIEW', approval_decision: 'rejected', awaiting_approval: false,
    completed_nodes: ['repo_mapper', 'dependency_analyzer', 'static_analysis', 'bug_investigator', 'repair_planner'],
    patches: [], repair_plan: [{ fix_id: 'fix-a', status: 'rejected' }] };
  render(<><PipelineView state={state} /><PRSummary state={state} /></>);
  expect(screen.getByRole('heading', { name: 'Approval Denied' })).toBeTruthy();
  expect(screen.getAllByText('Approval Denied — Remediation Stopped').length).toBe(2);
  expect(screen.getAllByText('Not Run').length).toBe(6);
  expect(screen.queryByText('Waiting')).toBeNull();
  expect(screen.queryByRole('button', { name: 'Retry Pull Request Creation' })).toBeNull();
});


it('does not offer automatic publication retry after an ambiguous push failure', () => {
  render(<PRSummary state={{status:'NEEDS_REVIEW', pr_error:'GitHub connection lost after push', pr_retry_safe:false, patches:[{file:'app.py', applied:true}]}} />);
  expect(screen.queryByRole('button', {name:'Retry Pull Request Creation'})).toBeNull();
  expect(screen.getByText(/publication safety could not be established/)).toBeTruthy();
});
