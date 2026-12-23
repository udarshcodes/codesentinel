import { useCallback, useContext, useEffect, useRef } from 'react';
import { PipelineContext } from '../context/PipelineContext';
import { credentialStore } from '../services/credentialStore';

export function useApproval(taskId) {
  const { state, dispatch } = useContext(PipelineContext);
  const credentialRequestRef = useRef(null);
  const latestDecisionRequestId = useRef(null);
  const decisionAbortControllerRef = useRef(null);
  const stateRef = useRef(state);
  const cycleId = state.approval_cycle_id;
  const fixId = state.approval_payload?.fix_id;
  const awaitingApproval = state.status === 'WAITING_FOR_APPROVAL';

  useEffect(() => {
    stateRef.current = state;
  }, [state]);

  const requestCredential = useCallback(async (recover = false) => {
    if (!awaitingApproval || !taskId || !cycleId || !fixId || credentialRequestRef.current) {
      return { success: false };
    }

    const controller = new AbortController();
    credentialRequestRef.current = controller;
    const isCurrent = () => credentialRequestRef.current === controller &&
      !controller.signal.aborted &&
      stateRef.current.status === 'WAITING_FOR_APPROVAL' &&
      stateRef.current.approval_cycle_id === cycleId &&
      stateRef.current.approval_payload?.fix_id === fixId;
    const fail = (message) => dispatch({ type: 'FETCH_TOKEN_ERROR', payload: message });

    dispatch({ type: 'FETCH_TOKEN_START' });
    // A slow or lost response must never leave the modal permanently disabled.
    const timeout = setTimeout(() => {
      if (isCurrent()) fail('Approval credential request timed out. Please retry.');
      controller.abort();
      if (credentialRequestRef.current === controller) credentialRequestRef.current = null;
    }, 45000);

    try {
      const viewToken = credentialStore.getViewToken(taskId);
      if (!viewToken) {
        if (isCurrent()) fail('This tab is missing the analysis view credential. Open the original analysis tab.');
        return { success: false };
      }
      const apiUrl = import.meta.env.VITE_API_URL || '';
      const url = `${apiUrl}/api/v1/job/${encodeURIComponent(taskId)}/${recover ? 'recover-credential' : 'issue-approval-token'}`;
      const res = await fetch(url, {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${viewToken}`,
          ...(recover ? { 'Content-Type': 'application/json' } : {})
        },
        ...(recover ? { body: JSON.stringify({ approval_cycle_id: cycleId, fix_id: fixId }) } : {}),
        signal: controller.signal
      });
      if (!isCurrent()) return { success: false };
      if (!res.ok) {
        if (res.status === 409 && !recover) {
          dispatch({ type: 'REQUIRE_RECOVERY' });
        } else {
          fail(res.status === 429 ? 'Too many credential requests. Wait a minute, then retry.' :
            res.status === 401 || res.status === 403 ? 'The analysis view credential was rejected. Open the original analysis tab.' :
            `Could not obtain approval credentials (HTTP ${res.status}). Please retry.`);
        }
        return { success: false };
      }

      const data = await res.json();
      if (!isCurrent()) return { success: false };
      // Never associate a credential with a different task, fix or approval cycle.
      if (data.task_id !== taskId || data.approval_cycle_id !== cycleId || data.fix_id !== fixId) {
        fail('The pending approval changed while requesting credentials. Please retry.');
        return { success: false };
      }
      if (!recover && data.status === 'active') {
        if (!credentialStore.hasCurrentToken(taskId, cycleId)) {
          dispatch({ type: 'REQUIRE_RECOVERY' });
          return { success: false };
        }
      } else if (data.status === (recover ? 'recovered' : 'issued') && typeof data.approval_token === 'string' && data.approval_token) {
        credentialStore.setCurrentToken(taskId, cycleId, data.approval_token);
      } else {
        fail('The server returned an invalid approval credential response. Please retry.');
        return { success: false };
      }
      dispatch({ type: 'FETCH_TOKEN_SUCCESS', payload: { cycleId, fixId } });
      return { success: true };
    } catch {
      if (isCurrent()) fail('Could not connect to the approval credential service. Please retry.');
      return { success: false };
    } finally {
      clearTimeout(timeout);
      if (credentialRequestRef.current === controller) credentialRequestRef.current = null;
    }
  }, [awaitingApproval, taskId, cycleId, fixId, dispatch]);

  useEffect(() => {
    // Only a change of approval identity/lifecycle (or unmount) should cancel a request.
    // FETCH_TOKEN_START/SUCCESS/ERROR update the reducer, not this effect's dependencies.
    if (awaitingApproval && taskId && cycleId && fixId &&
        !stateRef.current.approval_token_ready && !stateRef.current.token_recovery_required) {
      void requestCredential();
    }

    return () => {
      credentialRequestRef.current?.abort();
      credentialRequestRef.current = null;
      decisionAbortControllerRef.current?.abort();
      decisionAbortControllerRef.current = null;
    };
  }, [awaitingApproval, taskId, cycleId, fixId, requestCredential]);

  const submitDecision = async (decision) => {
    if (state.approval_decision_loading || decisionAbortControllerRef.current) return { success: false, error: 'Submission in progress' };

    const requestId = crypto.randomUUID();
    latestDecisionRequestId.current = requestId;

    const requestContext = {
      taskId,
      cycleId: state.approval_cycle_id,
      fixId: state.approval_payload?.fix_id
    };

    if (stateRef.current.approval_cycle_id !== requestContext.cycleId || 
        stateRef.current.approval_payload?.fix_id !== requestContext.fixId) {
      return { success: false, error: 'Stale approval context' };
    }

    const controller = new AbortController();
    decisionAbortControllerRef.current = controller;
    const signal = controller.signal;
    dispatch({ type: 'APPROVAL_DECISION_START' });

    try {
      const apiUrl = import.meta.env.VITE_API_URL || '';
      const cycleId = requestContext.cycleId;
      const token = credentialStore.getCurrentToken(taskId, cycleId) || '';
      const fix_id = requestContext.fixId;
      const response = await fetch(`${apiUrl}/api/v1/approve/${encodeURIComponent(taskId)}`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json'
        },
        body: JSON.stringify({ decision, approval_token: token, fix_id, approval_cycle_id: cycleId }),
        signal
      });

      const data = await response.json();

      if (latestDecisionRequestId.current !== requestId) {
        return { success: false, error: 'Stale request' };
      }

      if (stateRef.current.approval_cycle_id !== requestContext.cycleId || 
          stateRef.current.approval_payload?.fix_id !== requestContext.fixId ||
          stateRef.current.status !== 'WAITING_FOR_APPROVAL') {
        return { success: false, error: 'Stale approval context after response' };
      }

      if (response.ok) {
        credentialStore.clearCurrentToken(taskId, cycleId);
        dispatch({ type: 'APPROVAL_RESOLVED', payload: data });
        return { success: true };
      }
      
      dispatch({ type: 'APPROVAL_DECISION_END' });
      if (response.status === 401 || ['expired_approval', 'authentication'].includes(data.detail?.error) ||
          data.detail?.message?.startsWith('Active approval credential not found')) {
        credentialStore.clearCurrentToken(taskId, cycleId);
        dispatch({ type: 'REQUIRE_RECOVERY' });
      }
      return { success: false, error: typeof data.detail === 'string' ? data.detail : data.detail?.message || 'Approval could not be submitted. Please try again.' };
    } catch (err) {
      if (latestDecisionRequestId.current === requestId &&
          stateRef.current.approval_cycle_id === requestContext.cycleId &&
          stateRef.current.approval_payload?.fix_id === requestContext.fixId) {
        dispatch({ type: 'APPROVAL_DECISION_END' });
      }
      if (err.name === 'AbortError') return { success: false, error: 'Aborted' };
      
      console.error('Error submitting approval decision', err);
      return { success: false, error: err.message };
    } finally {
      if (decisionAbortControllerRef.current === controller) decisionAbortControllerRef.current = null;
    }
  };

  const approve = () => submitDecision('approved');
  const reject = () => submitDecision('rejected');

  const recoverToken = () => requestCredential(true);
  const retryToken = () => requestCredential(false);

  return {
    approve,
    reject,
    recoverToken,
    retryToken,
    tokenError: state.approval_token_error,
    decisionLoading: state.approval_decision_loading,
    awaitingApproval: state.status === 'WAITING_FOR_APPROVAL',
    currentFix: state.approval_payload,
    tokenLoading: state.approval_token_loading,
    tokenReady: state.approval_token_ready === true && state.token_ready_cycle_id === state.approval_cycle_id && state.token_ready_fix_id === state.approval_payload?.fix_id,
    tokenRecoveryRequired: state.token_recovery_required
  };
}
