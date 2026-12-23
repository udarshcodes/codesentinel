/* global global */
import { useContext } from 'react';
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { PipelineContext, PipelineProvider } from '../../context/PipelineContext';
import { credentialStore } from '../../services/credentialStore';
import { useApproval } from '../useApproval';
import ApprovalModal from '../../components/dashboard/ApprovalModal';

const taskId = 'benchmark-task';
const pending = (cycleId, fixId) => ({
  type: 'HYDRATE_STATE',
  payload: {
    status: 'WAITING_FOR_APPROVAL',
    task_id: taskId,
    approval_cycle_id: cycleId,
    approval_payload: { fix_id: fixId }
  }
});

function renderApproval() {
  return renderHook(() => {
    const { dispatch } = useContext(PipelineContext);
    return { dispatch, ...useApproval(taskId) };
  }, { wrapper: PipelineProvider });
}

function response(cycleId, fixId, token = 'raw-token') {
  return {
    ok: true,
    json: async () => ({
      status: 'issued', task_id: taskId,
      approval_cycle_id: cycleId, fix_id: fixId, approval_token: token
    })
  };
}

describe('approval credentials with the real reducer', () => {
  beforeEach(() => {
    sessionStorage.clear();
    credentialStore.setViewToken(taskId, 'view-token');
    global.fetch = vi.fn();
  });

  afterEach(() => {
    vi.useRealTimers();
    sessionStorage.clear();
  });

  it('keeps the request alive when FETCH_TOKEN_START re-renders the provider', async () => {
    let resolve;
    let signal;
    global.fetch.mockImplementationOnce((_url, options) => {
      signal = options.signal;
      return new Promise((ok, reject) => {
        resolve = ok;
        signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
      });
    });

    const { result } = renderApproval();
    act(() => result.current.dispatch(pending('cycle-A', 'fix-A')));
    expect(result.current.tokenLoading).toBe(true);
    expect(signal.aborted).toBe(false);

    await act(async () => resolve(response('cycle-A', 'fix-A')));
    await waitFor(() => expect(result.current.tokenReady).toBe(true));
    expect(result.current.tokenLoading).toBe(false);
    expect(credentialStore.getCurrentToken(taskId, 'cycle-A')).toBe('raw-token');
    expect(global.fetch).toHaveBeenCalledTimes(1);
  });
  it('enables both actual modal buttons only after credentials arrive, then submits the chosen fix', async () => {
    let resolve;
    global.fetch.mockReturnValueOnce(new Promise(ok => { resolve = ok; }))
      .mockResolvedValueOnce({ ok: true, json: async () => ({
        status: 'WAITING_FOR_DISPATCH', approval_cycle_id: 'cycle-A', fix_id: 'fix-A'
      }) });
    function ApprovalHarness() {
      const { dispatch } = useContext(PipelineContext);
      const approval = useApproval(taskId);
      return <>
        <button onClick={() => dispatch(pending('cycle-A', 'fix-A'))}>Start</button>
        <ApprovalModal isOpen={approval.awaitingApproval} agentData={approval.currentFix}
          tokenLoading={approval.tokenLoading} tokenReady={approval.tokenReady}
          tokenRecoveryRequired={approval.tokenRecoveryRequired} decisionLoading={approval.decisionLoading}
          onApprove={approval.approve} onReject={approval.reject} />
      </>;
    }
    render(<PipelineProvider><ApprovalHarness /></PipelineProvider>);
    fireEvent.click(screen.getByText('Start'));
    const approve = screen.getByRole('button', { name: 'Approve & Continue' });
    const reject = screen.getByRole('button', { name: 'Reject & Stop' });
    expect(approve.disabled).toBe(true);
    expect(reject.disabled).toBe(true);
    await act(async () => resolve(response('cycle-A', 'fix-A')));
    expect(approve.disabled).toBe(false);
    expect(reject.disabled).toBe(false);
    await act(async () => fireEvent.click(approve));
    expect(JSON.parse(global.fetch.mock.calls[1][1].body)).toEqual({
      decision: 'approved', approval_token: 'raw-token', fix_id: 'fix-A', approval_cycle_id: 'cycle-A'
    });
    expect(screen.queryByText('Human Approval Required')).toBeNull();
  });

  it('keeps the existing request on same-cycle hydration and gets a new token on the next cycle', async () => {
    let resolve;
    global.fetch.mockReturnValueOnce(new Promise(ok => { resolve = ok; }))
      .mockResolvedValueOnce(response('cycle-B', 'fix-B', 'token-B'));
    const { result } = renderApproval();
    act(() => result.current.dispatch(pending('cycle-A', 'fix-A')));
    act(() => result.current.dispatch(pending('cycle-A', 'fix-A')));
    expect(global.fetch).toHaveBeenCalledTimes(1);
    expect(global.fetch.mock.calls[0][1].signal.aborted).toBe(false);
    await act(async () => resolve(response('cycle-A', 'fix-A')));
    expect(result.current.tokenReady).toBe(true);
    await act(async () => result.current.dispatch(pending('cycle-B', 'fix-B')));
    expect(global.fetch).toHaveBeenCalledTimes(2);
    expect(result.current.tokenReady).toBe(true);
    expect(credentialStore.getCurrentToken(taskId, 'cycle-B')).toBe('token-B');
  });

  it('recovers a credential issued before the tab received it', async () => {
    global.fetch.mockResolvedValueOnce({
      ok: true, json: async () => ({
        status: 'active', task_id: taskId, approval_cycle_id: 'cycle-A', fix_id: 'fix-A'
      })
    }).mockResolvedValueOnce({
      ok: true, json: async () => ({
        status: 'recovered', task_id: taskId, approval_cycle_id: 'cycle-A', fix_id: 'fix-A',
        approval_token: 'replacement'
      })
    });
    const { result } = renderApproval();
    await act(async () => result.current.dispatch(pending('cycle-A', 'fix-A')));
    expect(result.current.tokenRecoveryRequired).toBe(true);
    expect(result.current.tokenReady).toBe(false);
    await act(async () => result.current.recoverToken());
    expect(result.current.tokenReady).toBe(true);
    expect(credentialStore.getCurrentToken(taskId, 'cycle-A')).toBe('replacement');
    expect(JSON.parse(global.fetch.mock.calls[1][1].body)).toEqual({ approval_cycle_id: 'cycle-A', fix_id: 'fix-A' });
  });

  it('stops loading after a timeout and allows a manual retry without flooding the API', async () => {
    vi.useFakeTimers();
    global.fetch.mockReturnValueOnce(new Promise(() => {}))
      .mockResolvedValueOnce(response('cycle-A', 'fix-A'));
    const { result } = renderApproval();
    act(() => result.current.dispatch(pending('cycle-A', 'fix-A')));
    act(() => vi.advanceTimersByTime(45000));
    expect(result.current.tokenLoading).toBe(false);
    expect(result.current.tokenError).toMatch(/timed out/);
    expect(result.current.tokenReady).toBe(false);
    expect(global.fetch.mock.calls[0][1].signal.aborted).toBe(true);
    expect(global.fetch).toHaveBeenCalledTimes(1);
    await act(async () => result.current.retryToken());
    expect(result.current.tokenReady).toBe(true);
    expect(result.current.tokenError).toBeNull();
  });

  it('rejects a mismatched response without enabling the approval buttons', async () => {
    global.fetch.mockResolvedValueOnce(response('cycle-B', 'fix-B'));
    const { result } = renderApproval();
    await act(async () => result.current.dispatch(pending('cycle-A', 'fix-A')));
    expect(result.current.tokenLoading).toBe(false);
    expect(result.current.tokenReady).toBe(false);
    expect(result.current.tokenError).toMatch(/changed/);
    expect(credentialStore.getCurrentToken(taskId, 'cycle-B')).toBeNull();
  });

  it('offers recovery if a credential expires before a decision', async () => {
    global.fetch.mockResolvedValueOnce(response('cycle-A', 'fix-A'))
      .mockResolvedValueOnce({
        ok: false, status: 400, json: async () => ({
          detail: { error: 'invalid_approval', message: 'Active approval credential not found or belongs to a different task' }
        })
      });
    const { result } = renderApproval();
    await act(async () => result.current.dispatch(pending('cycle-A', 'fix-A')));
    await act(async () => {
      const decision = await result.current.approve();
      expect(decision.success).toBe(false);
      expect(typeof decision.error).toBe('string');
    });
    expect(result.current.tokenReady).toBe(false);
    expect(result.current.tokenRecoveryRequired).toBe(true);
    expect(credentialStore.getCurrentToken(taskId, 'cycle-A')).toBeNull();
  });

});
