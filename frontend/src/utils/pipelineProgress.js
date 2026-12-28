import { hasManualSecurityReview } from './findingStatus'
export const AGENT_ORDER = [
  'repo_mapper',
  'dependency_analyzer',
  'static_analysis',
  'bug_investigator',
  'repair_planner',
  'code_generator',
  'validator',
  'security_verifier',
  'pr_author'
];

export function reconstructProgress(state) {
  let completedAgents = new Set(state.completed_nodes || []);
  let currentAgent = null;
  const isError = state.status === 'FAILED';
  const isPaused = state.status === 'WAITING_FOR_APPROVAL';
  const isWaitingLLM = state.status === 'WAITING_FOR_LLM_CAPACITY';

  const lastCompleted = state.last_completed_node;
  let lastCompletedIdx = -1;

  if (lastCompleted) {
    lastCompletedIdx = AGENT_ORDER.indexOf(lastCompleted);
  }

  // A last-node cursor proves that node completed, not that every predecessor ran.
  // Validation infrastructure failures can legitimately bypass security verification.
  if (lastCompletedIdx >= 0) completedAgents.add(lastCompleted);

  // 2. Determine currentAgent
  if (state.status !== 'COMPLETED' && state.status !== 'NEEDS_REVIEW') {
    if (lastCompletedIdx >= 0 && lastCompletedIdx < AGENT_ORDER.length - 1) {
      currentAgent = AGENT_ORDER[lastCompletedIdx + 1];
    } else if (!lastCompleted && (state.status === 'RUNNING' || state.status === 'DISPATCHING' || isError || isWaitingLLM)) {
      currentAgent = AGENT_ORDER[0];
    }
  }

  const latestValidation = state.validation_results?.at(-1);
  if (currentAgent && lastCompleted === 'validator' && latestValidation?.infrastructure_error) {
    currentAgent = 'pr_author';
  } else if (currentAgent && lastCompleted === 'validator' && latestValidation?.passed === false && !latestValidation.unresolvable && (state.retry_count || 0) < 3 && state.patches?.some(p => p.applied)) {
    currentAgent = 'code_generator';
  } else if (currentAgent && lastCompleted === 'security_verifier' && state.security_verified !== true && (state.security_retry_count || 0) < 3) {
    currentAgent = 'code_generator';
  }

  // Overrides for specific paused states
  if (isPaused) {
    currentAgent = 'repair_planner';
  }

  // 3. Compute furthestIndex and skipped agents
  const skippedAgents = new Set();
  let furthestIndex = -1;
  if (currentAgent) {
    furthestIndex = AGENT_ORDER.indexOf(currentAgent);
  }
  
  completedAgents.forEach(agent => {
    const idx = AGENT_ORDER.indexOf(agent);
    if (idx > furthestIndex) {
      furthestIndex = idx;
    }
  });

  AGENT_ORDER.forEach((agent, index) => {
    if (index < furthestIndex && !completedAgents.has(agent)) {
      skippedAgents.add(agent);
    }
  });

  return {
    completedAgents,
    currentAgent,
    skippedAgents,
    isError,
    isPaused,
    isWaitingLLM
  };
}

// A denied approval terminates dispatch. Preserve earlier evidence, if any.
export function isApprovalDeniedOutcome(state) {
  return state.status === 'NEEDS_REVIEW' && !state.awaiting_approval &&
    (state.approval_decision === 'rejected' || state.approval_state === 'rejected');
}

// A terminal run with no selected repairs never attempted GitHub publication.
export function isNoRepairOutcome(state) {
  return ['COMPLETED', 'NEEDS_REVIEW'].includes(state.status) &&
    !state.pr_url && !(state.patches || []).length && !(state.repair_plan || []).length &&
    /^No (automatic repairs|bugs were found|valid code changes)/i.test(state.pr_error || '');
}

export function getAgentStatus(agentKey, state, flags) {
  const { isCompleted, isActive, isSkipped, isAgentPaused, isAgentError } = flags;

  if (isAgentError) return { displayStatus: 'Failed', statusType: 'error' };
  if (isAgentPaused) return { displayStatus: 'Approval required', statusType: 'warning' };
  if (isApprovalDeniedOutcome(state)) {
    if (agentKey === 'repair_planner') return { displayStatus: 'Approval Denied', statusType: 'warning' };
    if (!isCompleted && ['code_generator', 'validator', 'security_verifier', 'pr_author'].includes(agentKey)) {
      return { displayStatus: 'Not Run', statusType: 'skipped' };
    }
  }
  if (isNoRepairOutcome(state)) {
    if (agentKey === 'code_generator') return { displayStatus: 'No Repairs Selected', statusType: 'skipped' };
    if (agentKey === 'validator' && !state.validation_results?.length) return { displayStatus: 'Not Run', statusType: 'skipped' };
    if (agentKey === 'security_verifier' && state.security_verified !== true) return { displayStatus: 'Not Run', statusType: 'skipped' };
    if (agentKey === 'pr_author') return { displayStatus: 'Not Required', statusType: 'skipped' };
  }
  if (agentKey === 'security_verifier' && state.security_verification_pending && !isActive) return { displayStatus: 'Not Run', statusType: 'skipped' };
  if (isSkipped) return { displayStatus: 'Skipped', statusType: 'skipped' };
  
  if (isActive) {
    if (state.current_stage) {
      if (state.current_stage === 'AI_ANALYSIS') return { displayStatus: 'Analyzing findings...', statusType: 'active' };
      if (state.current_stage === 'GENERATING_PATCH') return { displayStatus: 'Generating remediation patches...', statusType: 'active' };
      if (state.current_stage === 'VALIDATING_PATCH') return { displayStatus: 'Validating patch...', statusType: 'active' };
      if (state.current_stage === 'CREATING_PULL_REQUEST') return { displayStatus: 'Creating pull request...', statusType: 'active' };
    }
    return { displayStatus: 'Processing...', statusType: 'active' };
  }

  if (isCompleted) {
    if (agentKey === 'repair_planner' && state.unplanned_issue_ids?.length) return { displayStatus: 'Review Required', statusType: 'warning' };
    if (agentKey === 'bug_investigator' && state.uninvestigated_findings?.length) return { displayStatus: 'Review Required', statusType: 'warning' };
    if (agentKey === 'static_analysis' && state.scanners_failed) return { displayStatus: 'Review Required', statusType: 'warning' };
    if (agentKey === 'code_generator' && !(state.patches || []).some(p => p.applied)) return { displayStatus: 'No Changes Applied', statusType: 'warning' };
    if (agentKey === 'validator') {
      if (state.validation_results?.at(-1)?.infrastructure_error) return { displayStatus: 'Environment Unavailable', statusType: 'warning' };
      if (state.validation_results?.at(-1)?.passed === true && state.validation_results.at(-1).tests_executed === false) return { displayStatus: 'Syntax Only', statusType: 'warning' };
      if (state.validation_results?.at(-1)?.workspace_validated === true && state.validation_results.at(-1).passed !== true && state.validation_results.at(-1).tests_executed === true) return { displayStatus: 'Applied Changes Passed; Review Required', statusType: 'warning' };
      const allPassed = state.validation_results?.length > 0 && state.validation_results.at(-1).passed === true;
      if (state.validation_results?.length > 0 && !allPassed) {
        return { displayStatus: 'Review Required', statusType: 'warning' };
      }
      if (state.validation_results?.length === 0) {
        return { displayStatus: 'Not Run', statusType: 'skipped' };
      }
    }
    if (agentKey === 'security_verifier') {
      if (state.security_verified === true && hasManualSecurityReview(state)) {
        return { displayStatus: 'Scan passed; manual review required', statusType: 'warning' };
      }
      return state.security_verified === true
        ? { displayStatus: 'Verified', statusType: 'success' }
        : { displayStatus: 'Review Required', statusType: 'warning' };
    }
    if (agentKey === 'pr_author') {
      if (state.pr_url) {
        if ((state.status === 'NEEDS_REVIEW' || state.security_verified !== true || state.validation_results?.at(-1)?.passed !== true)) {
          return { displayStatus: 'Draft Created', statusType: 'warning' };
        }
        return { displayStatus: 'Created', statusType: 'success' };
      } else if (state.pr_error) {
        const errLower = state.pr_error.toLowerCase();
        if (errLower.includes('no bugs') || errLower.includes('not required') || errLower.includes('no patches') || errLower.includes('repair plan was rejected') || errLower.includes('no valid code changes')) {
          return { displayStatus: 'Not Required', statusType: 'skipped' };
        }
        return { displayStatus: 'Creation Failed', statusType: 'error' };
      }
    }
    return { displayStatus: agentKey === 'validator' ? 'Verified' : 'Completed', statusType: 'success' };
  }

  return { displayStatus: 'Waiting', statusType: 'pending' };
}
