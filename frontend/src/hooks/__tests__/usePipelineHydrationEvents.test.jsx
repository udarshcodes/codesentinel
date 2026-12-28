/* global global */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { usePipeline } from '../usePipeline';
import { PipelineContext } from '../../context/PipelineContext';

vi.mock('../../services/credentialStore', () => ({
  credentialStore: {
    getViewToken: vi.fn(),
    hasCurrentToken: vi.fn(),
    setCurrentToken: vi.fn(),
    getCurrentToken: vi.fn(),
    clearCurrentToken: vi.fn(),
    clearStaleTokens: vi.fn()
  }
}));

describe('usePipeline Historical Agent Hydration', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('hydrates COMPLETED task with historical agents and derives completed_nodes properly', async () => {
    const dispatch = vi.fn();
    const state = { status: 'QUEUED' };

    global.fetch = vi.fn().mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => ({
        task_id: 'task123',
        status: 'COMPLETED',
        repo_url: 'https://github.com/udarshcodes/portfolio',
        pipeline_state: {
          status: 'COMPLETED',
          last_completed_node: 'pr_author',
          pr_url: '...'
        },
        agents: [
          { agent: 'repo_mapper' },
          { agent: 'dependency_analyzer' },
          { agent: 'repo_mapper' }, // test duplicates
          { agent: 'static_analysis' },
          { agent: 'bug_investigator' },
          { agent: 'repair_planner' },
          { agent: 'code_generator' },
          { agent: 'validator' },
          { agent: 'security_verifier' },
          { agent: 'pr_author' }
        ]
      })
    });

    const mockEventSource = vi.fn().mockImplementation(function() {
      return {
        addEventListener: vi.fn(),
        close: vi.fn()
      };
    });
    global.EventSource = mockEventSource;

    const wrapper = ({ children }) => (
      <PipelineContext.Provider value={{ state, dispatch }}>
        {children}
      </PipelineContext.Provider>
    );

    renderHook(() => usePipeline('task123'), { wrapper });

    await act(async () => {
      await new Promise(r => setTimeout(r, 20));
    });

    const hydrateCalls = dispatch.mock.calls.filter(c => c[0].type === 'HYDRATE_STATE');
    expect(hydrateCalls.length).toBe(1);
    
    const payload = hydrateCalls[0][0].payload;
    expect(payload.status).toBe('COMPLETED');
    expect(payload.last_completed_node).toBe('pr_author');
    
    // Check that completed_nodes was properly derived
    expect(payload.completed_nodes).toBeDefined();
    expect(payload.completed_nodes).toEqual([
      'repo_mapper',
      'dependency_analyzer',
      'repo_mapper',
      'static_analysis',
      'bug_investigator',
      'repair_planner',
      'code_generator',
      'validator',
      'security_verifier',
      'pr_author'
    ]);
    
    // SSE is not required for a terminal task
    expect(mockEventSource).not.toHaveBeenCalled();
  });

  it('hydrates RUNNING task with missing pipeline_state safely', async () => {
    const dispatch = vi.fn();
    const state = { status: 'QUEUED' };

    global.fetch = vi.fn().mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => ({
        task_id: 'task-456',
        status: 'RUNNING',
        agents: [
          { agent: 'repo_mapper' }
        ]
        // pipeline_state is missing
      })
    });

    // Mock stream capability request for a RUNNING task
    global.fetch.mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({ capability: 'mock-cap' })
    });

    const wrapper = ({ children }) => (
      <PipelineContext.Provider value={{ state, dispatch }}>
        {children}
      </PipelineContext.Provider>
    );

    renderHook(() => usePipeline('task-456'), { wrapper });

    await act(async () => {
      await new Promise(r => setTimeout(r, 20));
    });

    const hydrateCalls = dispatch.mock.calls.filter(c => c[0].type === 'HYDRATE_STATE');
    expect(hydrateCalls.length).toBe(1);
    
    const payload = hydrateCalls[0][0].payload;
    expect(payload.status).toBe('RUNNING');
    expect(payload.agents).toEqual([{ agent: 'repo_mapper' }]);
    expect(payload.completed_nodes).toEqual(['repo_mapper']);
  });
});

it('rehydrates and reconnects a terminal task only for its own publication retry', async () => {
  const dispatch = vi.fn();
  const state = { status: 'NEEDS_REVIEW' };
  global.fetch = vi.fn()
    .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({
      task_id: 'retry-task', status: 'NEEDS_REVIEW', pipeline_state: { pr_retry_safe: true }
    }) })
    .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({
      task_id: 'retry-task', status: 'DISPATCHING', pipeline_state: { pr_retry_safe: false }
    }) })
    .mockResolvedValueOnce({ ok: true, status: 200, json: async () => ({ capability: 'mock-cap' }) });
  global.EventSource = vi.fn().mockImplementation(function() {
    return { addEventListener: vi.fn(), close: vi.fn() };
  });
  const wrapper = ({ children }) => (
    <PipelineContext.Provider value={{ state, dispatch }}>{children}</PipelineContext.Provider>
  );
  const { unmount } = renderHook(() => usePipeline('retry-task'), { wrapper });
  await act(async () => { await new Promise(r => setTimeout(r, 20)); });
  expect(global.EventSource).not.toHaveBeenCalled();
  await act(async () => {
    window.dispatchEvent(new CustomEvent('codesentinel:publication-retry', { detail: { taskId: 'other' } }));
  });
  expect(global.fetch).toHaveBeenCalledTimes(1);
  await act(async () => {
    window.dispatchEvent(new CustomEvent('codesentinel:publication-retry', { detail: { taskId: 'retry-task' } }));
    await new Promise(r => setTimeout(r, 20));
  });
  expect(global.fetch).toHaveBeenCalledTimes(3);
  expect(global.EventSource).toHaveBeenCalledTimes(1);
  expect(dispatch.mock.calls.some(([action]) => action.type === 'HYDRATE_STATE' &&
    action.payload.status === 'DISPATCHING' && action.payload.pr_retry_safe === false)).toBe(true);
  unmount();
});

it('ignores stale hydration and resets replay cursor when switching tasks', async () => {
  const dispatch = vi.fn();
  const state = { status: 'RUNNING' };
  let resolveOld;
  const oldResponse = new Promise(resolve => { resolveOld = resolve; });
  const response = data => ({ ok: true, status: 200, json: async () => data });
  const listeners = [];
  global.EventSource = vi.fn().mockImplementation(function() {
    const callbacks = {};
    listeners.push(callbacks);
    return { addEventListener: (name, cb) => { callbacks[name] = cb; }, close: vi.fn() };
  });
  global.fetch = vi.fn()
    .mockResolvedValueOnce(response({ task_id: 'first', status: 'RUNNING', last_sequence: 10 }))
    .mockResolvedValueOnce(response({ capability: 'first-cap' }))
    .mockReturnValueOnce(oldResponse)
    .mockResolvedValueOnce(response({ task_id: 'second', status: 'RUNNING', last_sequence: 1 }))
    .mockResolvedValueOnce(response({ capability: 'second-cap' }));
  const wrapper = ({ children }) => (
    <PipelineContext.Provider value={{ state, dispatch }}>{children}</PipelineContext.Provider>
  );
  const { rerender, unmount } = renderHook(({ task }) => usePipeline(task), {
    wrapper, initialProps: { task: 'first' }
  });
  await act(async () => { await new Promise(r => setTimeout(r, 20)); });
  await act(async () => {
    listeners[0].agent_complete({ data: JSON.stringify({ sequence: 11, status: 'RUNNING', agent: 'repo_mapper' }) });
  });
  rerender({ task: 'second' });
  await act(async () => { await new Promise(r => setTimeout(r, 20)); });
  await act(async () => {
    resolveOld(response({ task_id: 'first', status: 'FAILED', last_sequence: 11 }));
    listeners[0].status_update({ data: JSON.stringify({ sequence: 12, status: 'FAILED' }) });
    listeners[1].status_update({ data: JSON.stringify({ sequence: 2, status: 'RUNNING' }) });
  });
  expect(global.EventSource.mock.calls[1][0]).toContain('last_event_id=1');
  expect(dispatch.mock.calls.filter(([a]) => a.type === 'HYDRATE_STATE').map(([a]) => a.payload.task_id))
    .toEqual(['first', 'second']);
  expect(dispatch.mock.calls.some(([a]) => a.type === 'SET_STATUS' && a.payload.status === 'FAILED')).toBe(false);
  expect(dispatch.mock.calls.some(([a]) => a.type === 'SET_STATUS' && a.payload.status === 'RUNNING')).toBe(true);
  unmount();
});

it('does not regress the replay cursor or state when an older snapshot arrives', async () => {
  const dispatch = vi.fn();
  const state = { status: 'RUNNING' };
  const response = data => ({ ok: true, status: 200, json: async () => data });
  let resolveSnapshot;
  const listeners = {};
  global.EventSource = vi.fn().mockImplementation(function() {
    return { addEventListener: (name, cb) => { listeners[name] = cb; }, close: vi.fn() };
  });
  global.fetch = vi.fn()
    .mockResolvedValueOnce(response({ task_id: 'task', status: 'RUNNING', last_sequence: 1 }))
    .mockResolvedValueOnce(response({ capability: 'cap' }))
    .mockReturnValueOnce(new Promise(resolve => { resolveSnapshot = resolve; }));
  const wrapper = ({ children }) => (
    <PipelineContext.Provider value={{ state, dispatch }}>{children}</PipelineContext.Provider>
  );
  const { unmount } = renderHook(() => usePipeline('task'), { wrapper });
  await act(async () => { await new Promise(r => setTimeout(r, 20)); });
  await act(async () => {
    listeners.agent_complete({ data: JSON.stringify({ sequence: 2, status: 'RUNNING', agent: 'repo_mapper' }) });
    listeners.status_update({ data: JSON.stringify({ sequence: 3, status: 'RUNNING' }) });
    resolveSnapshot(response({ task_id: 'task', status: 'STARTING', last_sequence: 2 }));
  });
  await act(async () => {
    listeners.status_update({ data: JSON.stringify({ sequence: 3, status: 'FAILED' }) });
  });
  expect(dispatch.mock.calls.filter(([a]) => a.type === 'HYDRATE_STATE')).toHaveLength(1);
  expect(dispatch.mock.calls.some(([a]) => a.type === 'SET_STATUS' && a.payload.status === 'FAILED')).toBe(false);
  unmount();
});
