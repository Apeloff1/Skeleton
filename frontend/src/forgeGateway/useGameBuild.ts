/**
 * Start a gateway build and follow it to completion. Polling stops on unmount,
 * on a terminal status, or when the caller resets; a retried start reuses the
 * same idempotency key so it can never create a duplicate build.
 */
import React from 'react';
import { getAuthEpoch } from '../auth/gameforgeAuth';
import { gatewayHistory } from './history';
import { getGameBuild, startGameBuild } from './client';
import {
  type BuildSummary, type BuildView, type Playtest,
  gatewayErrorMessage, isTerminal, newIdempotencyKey, nextPollDelay, summarise,
} from './model';

export type GameBuildState =
  | { kind: 'idle' }
  | { kind: 'starting' }
  | { kind: 'tracking'; executionId: string; summary: BuildSummary; transientError: string | null }
  | { kind: 'done'; executionId: string; summary: BuildSummary; view: BuildView }
  | { kind: 'error'; executionId?: string; message: string; status: number; retryable: boolean };

const sleep = (ms: number, signal: AbortSignal) => new Promise<void>((resolve) => {
  const end = () => { clearTimeout(timer); signal.removeEventListener('abort', end); resolve(); };
  const timer = setTimeout(end, ms);
  signal.addEventListener('abort', end, { once: true });
});

export function useGameBuild(initialExecutionId?: string | null) {
  const [state, setState] = React.useState<GameBuildState>({ kind: 'idle' });
  const controller = React.useRef<AbortController | null>(null);
  const pendingKey = React.useRef<string | null>(null);
  const watching = React.useRef<string | null>(null);
  const [historyError, setHistoryError] = React.useState(false);
  const remember = React.useCallback((id: string, epoch: number) => {
    void gatewayHistory(epoch, id).catch(() => {
      if (epoch === getAuthEpoch() && watching.current === id) setHistoryError(true);
    });
  }, []);

  const stop = React.useCallback(() => { controller.current?.abort(); controller.current = null; watching.current = null; }, []);
  React.useEffect(() => stop, [stop]);

  const follow = React.useCallback(async (executionId: string, admitted = false) => {
    stop();
    watching.current = executionId;
    const epoch = getAuthEpoch();
    setHistoryError(false);
    let retained = admitted;
    if (admitted) remember(executionId, epoch);
    const ctl = new AbortController();
    controller.current = ctl;
    let attempt = 0;
    let failures = 0;
    setState({ kind: 'tracking', executionId, summary: summarise(null), transientError: null });
    while (!ctl.signal.aborted) {
      const res = await getGameBuild(executionId, ctl.signal);
      if (ctl.signal.aborted || epoch !== getAuthEpoch()) return;
      if (res.ok && (res.status !== 200 || !res.data || res.data.gateway?.schema !== 'skeleton.forge_gateway.v1'
          || res.data.execution_id !== executionId || typeof res.data.status !== 'string'
          || (res.data.status === 'succeeded' && res.data.result?.execution_id !== executionId))) {
        setState({ kind: 'error', executionId, status: 502, retryable: true,
          message: 'This build receipt could not be matched to your request. Check the original receipt again.' });
        return;
      }
      if (res.ok && res.data) {
        if (!retained) { remember(executionId, epoch); retained = true; }
        failures = 0;
        const summary = summarise(res.data);
        if (isTerminal(res.data.status)) {
          setState({ kind: 'done', executionId, summary, view: res.data });
          return;
        }
        setState({ kind: 'tracking', executionId, summary, transientError: null });
      } else if (res.status === 404 || res.status === 401 || res.status === 403) {
        setState({ kind: 'error', executionId, status: res.status, retryable: false, message: gatewayErrorMessage(res.status, res.error) });
        return;
      } else {
        failures += 1;
        const message = gatewayErrorMessage(res.status, res.error);
        if (failures >= 8) { setState({ kind: 'error', executionId, status: res.status, retryable: true, message }); return; }
        setState((prev) => prev.kind === 'tracking' ? { ...prev, transientError: `${message} Still checking…` } : prev);
      }
      await sleep(nextPollDelay(attempt++), ctl.signal);
    }
  }, [stop, remember]);

  const start = React.useCallback(async (brief: string, playtest: Playtest) => {
    if (controller.current) return null;
    const epoch = getAuthEpoch();
    const ctl = new AbortController();
    controller.current = ctl;
    pendingKey.current = pendingKey.current ?? newIdempotencyKey();
    setState({ kind: 'starting' });
    const res = await startGameBuild({ brief, playtest, includeFiles: true, idempotencyKey: pendingKey.current, signal: ctl.signal });
    if (ctl.signal.aborted || epoch !== getAuthEpoch()) return null;
    if (!res.ok || res.status !== 202 || res.data?.gateway?.schema !== 'skeleton.forge_gateway.v1'
        || typeof res.data.execution_id !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(res.data.execution_id)) {
      controller.current = null;
      const retryable = res.ok || res.status === 0 || res.status >= 500 || res.status === 429;
      if (!retryable) pendingKey.current = null;
      setState({ kind: 'error', status: res.status, retryable, message: gatewayErrorMessage(res.status, res.error) });
      return null;
    }
    pendingKey.current = null;
    void follow(res.data.execution_id, true);
    return res.data.execution_id;
  }, [follow]);

  const reset = React.useCallback(() => { stop(); setHistoryError(false); pendingKey.current = null; setState({ kind: 'idle' }); }, [stop]);

  React.useEffect(() => {
    if (initialExecutionId && watching.current !== initialExecutionId) void follow(initialExecutionId);
  }, [initialExecutionId, follow]);

  return { state, start, follow, reset, historyError };
}
