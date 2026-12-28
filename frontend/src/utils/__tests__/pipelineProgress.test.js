import { describe, it, expect } from 'vitest';
import { reconstructProgress, AGENT_ORDER, getAgentStatus } from '../pipelineProgress';

describe('reconstructProgress', () => {
  it('1. last_completed_node = repo_mapper (RUNNING)', () => {
    const state = {
      status: 'RUNNING',
      last_completed_node: 'repo_mapper',
      completed_nodes: [] // missing event history
    };
    const result = reconstructProgress(state);
    expect(result.completedAgents.has('repo_mapper')).toBe(true);
    expect(result.currentAgent).toBe('dependency_analyzer');
    expect(result.skippedAgents.size).toBe(0);
  });

  it('2. last_completed_node = dependency_analyzer (FAILED)', () => {
    const state = {
      status: 'FAILED',
      last_completed_node: 'dependency_analyzer',
      completed_nodes: []
    };
    const result = reconstructProgress(state);
    expect(result.completedAgents.has('repo_mapper')).toBe(false);
    expect(result.completedAgents.has('dependency_analyzer')).toBe(true);
    expect(result.currentAgent).toBe('static_analysis');
    expect(result.isError).toBe(true);
  });

  it('3. last_completed_node = static_analysis (RUNNING)', () => {
    const state = {
      status: 'RUNNING',
      last_completed_node: 'static_analysis',
      completed_nodes: []
    };
    const result = reconstructProgress(state);
    expect(result.completedAgents.has('repo_mapper')).toBe(false);
    expect(result.completedAgents.has('dependency_analyzer')).toBe(false);
    expect(result.completedAgents.has('static_analysis')).toBe(true);
    expect(result.currentAgent).toBe('bug_investigator');
  });

  it('4. last_completed_node = pr_author (COMPLETED)', () => {
    const state = {
      status: 'COMPLETED',
      last_completed_node: 'pr_author',
      completed_nodes: []
    };
    const result = reconstructProgress(state);
    AGENT_ORDER.forEach(agent => {
      expect(result.completedAgents.has(agent)).toBe(agent === 'pr_author');
    });
    expect(result.currentAgent).toBeNull();
  });

  it('5. completed_nodes present, last_completed_node missing (COMPLETED)', () => {
    const state = {
      status: 'COMPLETED',
      completed_nodes: ['repo_mapper', 'dependency_analyzer']
    };
    const result = reconstructProgress(state);
    expect(result.completedAgents.has('repo_mapper')).toBe(true);
    expect(result.completedAgents.has('dependency_analyzer')).toBe(true);
    expect(result.completedAgents.has('static_analysis')).toBe(false);
    expect(result.currentAgent).toBeNull();
  });

  it('6. completed_nodes missing completely, status RUNNING', () => {
    const state = {
      status: 'RUNNING'
    };
    const result = reconstructProgress(state);
    expect(result.completedAgents.size).toBe(0);
    expect(result.currentAgent).toBe('repo_mapper');
  });

  it('7. status RUNNING + some nodes completed', () => {
    const state = {
      status: 'RUNNING',
      completed_nodes: ['repo_mapper', 'dependency_analyzer'],
      last_completed_node: 'dependency_analyzer'
    };
    const result = reconstructProgress(state);
    expect(result.completedAgents.size).toBe(2);
    expect(result.currentAgent).toBe('static_analysis');
  });

  it('8. status COMPLETED without last_completed_node uses completed_nodes', () => {
    const state = {
      status: 'COMPLETED',
      completed_nodes: ['repo_mapper', 'pr_author']
    };
    const result = reconstructProgress(state);
    expect(result.completedAgents.has('repo_mapper')).toBe(true);
    expect(result.completedAgents.has('pr_author')).toBe(true);
    expect(result.currentAgent).toBeNull();
  });

  it('9. status FAILED with no progress information', () => {
    const state = {
      status: 'FAILED',
      completed_nodes: []
    };
    const result = reconstructProgress(state);
    expect(result.completedAgents.size).toBe(0);
    expect(result.currentAgent).toBe('repo_mapper'); // The first one failed
    expect(result.isError).toBe(true);
  });

  it('10. status WAITING_FOR_APPROVAL', () => {
    const state = {
      status: 'WAITING_FOR_APPROVAL',
      last_completed_node: 'bug_investigator'
    };
    const result = reconstructProgress(state);
    expect(result.completedAgents.has('bug_investigator')).toBe(true);
    expect(result.completedAgents.has('static_analysis')).toBe(false);
    expect(result.currentAgent).toBe('repair_planner'); // Overridden correctly
    expect(result.isPaused).toBe(true);
  });

  it('11. no progress information at all', () => {
    const state = {
      status: 'QUEUED'
    };
    const result = reconstructProgress(state);
    expect(result.completedAgents.size).toBe(0);
    expect(result.currentAgent).toBeNull();
  });

  it('12. incomplete event history but last_completed_node exists', () => {
    const state = {
      status: 'RUNNING',
      completed_nodes: ['dependency_analyzer'], // missing repo_mapper
      last_completed_node: 'dependency_analyzer'
    };
    const result = reconstructProgress(state);
    // An incomplete history must not invent completed/verified stages.
    expect(result.completedAgents.has('repo_mapper')).toBe(false);
    expect(result.completedAgents.has('dependency_analyzer')).toBe(true);
    expect(result.currentAgent).toBe('static_analysis');
  });
});

describe('verification evidence', () => {
  const done = { isCompleted: true };
  it('does not verify an incomplete static scan', () => {
    expect(getAgentStatus('static_analysis', { scanners_failed: true }, done).statusType).toBe('warning');
  });
  it('uses the final validation rather than rejected historical attempts', () => {
    expect(getAgentStatus('validator', { validation_results: [{ passed: false }, { passed: true }] }, done).displayStatus).toBe('Verified');
  });
  it('shows passed applied changes without certifying incomplete repairs', () => {
    const status = getAgentStatus('validator', { validation_results: [{ passed: false, workspace_validated: true, tests_executed: true }] }, done);
    expect(status.statusType).toBe('warning');
    expect(status.displayStatus).toContain('Applied Changes Passed');
  });
  it('requires security evidence and reports an unverified PR as draft', () => {
    expect(getAgentStatus('security_verifier', { security_verified: false }, done).displayStatus).toBe('Review Required');
    expect(getAgentStatus('pr_author', { pr_url: 'https://github.com/a/b/pull/1', status: 'COMPLETED' }, done).displayStatus).toBe('Draft Created');
  });
});

describe('no automatic repairs selected', () => {
  const done = { isCompleted: true };
  const state = {status: 'COMPLETED', patches: [], repair_plan: [],
    pr_error: 'No automatic repairs selected; advisory findings require manual review.'};
  it('reports skipped repair, validation and publication rather than errors', () => {
    expect(getAgentStatus('code_generator', state, done).displayStatus).toBe('No Repairs Selected');
    expect(getAgentStatus('validator', state, done).displayStatus).toBe('Not Run');
    expect(getAgentStatus('security_verifier', state, { isSkipped: true }).displayStatus).toBe('Not Run');
    expect(getAgentStatus('pr_author', state, done).displayStatus).toBe('Not Required');
  });
  it('preserves genuine publication failures', () => {
    expect(getAgentStatus('pr_author', {...state, pr_error: 'GitHub push failed', patches: [{applied: true}]}, done).displayStatus).toBe('Creation Failed');
  });
  it('does not mark investigations with unresolved detections completed successfully', () => {
    expect(getAgentStatus('bug_investigator', {...state, uninvestigated_findings: [{}]}, done).statusType).toBe('warning');
  });
});

describe('terminal approval rejection', () => {
  const denied = { status: 'NEEDS_REVIEW', approval_decision: 'rejected',
    awaiting_approval: false, completed_nodes: ['repair_planner'], patches: [] };
  it('shows the decision and marks unexecuted downstream stages Not Run', () => {
    expect(getAgentStatus('repair_planner', denied, { isCompleted: true }).displayStatus).toBe('Approval Denied');
    for (const agent of ['code_generator', 'validator', 'security_verifier', 'pr_author']) {
      expect(getAgentStatus(agent, denied, {}).displayStatus).toBe('Not Run');
    }
  });
  it('does not erase earlier completed validation evidence', () => {
    expect(getAgentStatus('validator', { ...denied, validation_results: [{ passed: true, tests_executed: true }] },
      { isCompleted: true }).displayStatus).toBe('Verified');
  });
  it('does not label a non-terminal or unrelated review as denied', () => {
    expect(getAgentStatus('code_generator', { ...denied, status: 'RUNNING' }, {}).displayStatus).toBe('Waiting');
    expect(getAgentStatus('code_generator', { status: 'NEEDS_REVIEW', approval_decision: 'approved' }, {}).displayStatus).toBe('Waiting');
  });
});
