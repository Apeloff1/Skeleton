import { getAuthEpoch, getAuthToken, initializeStoredToken } from '../auth/gameforgeAuth';
import api from '../utils/apiClient';

const paths = {
  all: '/api/v1/core/deliveries?limit=8',
  retry: '/api/v1/core/deliveries?limit=8&status=failed',
  dead: '/api/v1/core/dlq?limit=8',
} as const;
export type DeliveryFilter = keyof typeof paths;
const states = ['pending', 'in_flight', 'succeeded', 'failed', 'dead'] as const;
type DeliveryState = typeof states[number];
type Delivery = {
  id: string;
  status: DeliveryState;
  attempts: number;
  updated: number;
  due: number | null;
  reason: string | null;
};
export type HistoryResult =
  | { kind: 'page'; rows: Delivery[]; next: string | null }
  | { kind: 'login' | 'forbidden' | 'setup' | 'unavailable' | 'invalid' | 'cancelled' };

function validCursor(value: unknown): value is string {
  return typeof value === 'string' && value.length <= 512 && /^[A-Za-z0-9_-]+\.[0-9a-f]{16}$/.test(value);
}

function instant(value: unknown): number {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$/.test(value)) return NaN;
  return Date.parse(value.slice(0, 23) + 'Z');
}

// Only expose known categories. Server messages may contain private network details.
function reason(error: unknown, code: unknown): string | null {
  if (error === 'secret_unavailable') return 'Signing key unavailable';
  if (typeof error === 'string') {
    if (error.endsWith('policy:max_age')) return 'Retry window expired';
    if (error.startsWith('policy:')) return 'Blocked by policy';
    if (error.startsWith('network:')) return 'Connection failed';
  }
  if (typeof code === 'number' && Number.isInteger(code) && code >= 100 && code <= 599) return 'HTTP ' + code;
  return error ? 'Delivery error' : null;
}

function parsePage(raw: unknown, filter: DeliveryFilter, cursor: string | null): HistoryResult {
  const invalid = { kind: 'invalid' } as const;
  if (!raw || typeof raw !== 'object') return invalid;
  const { items, has_more: more, next_cursor: next } = raw as Record<string, unknown>;
  if (!Array.isArray(items) || items.length > 8 || more !== (next !== null)
    || (next !== null && (!validCursor(next) || next === cursor || !items.length))) return invalid;
  const rows: Delivery[] = [];
  for (const item of items) {
    if (!item || item.object !== 'delivery' || !states.includes(item.status)
      || typeof item.id !== 'string' || !/^dlv_[0-9a-f]{24}$/.test(item.id)
      || rows.some(row => row.id === item.id)
      || !Number.isSafeInteger(item.attempts) || item.attempts < 0
      || (filter === 'retry' && item.status !== 'failed')
      || (filter === 'dead' && item.status !== 'dead')) return invalid;
    const updated = instant(item.updated_at);
    const due = item.next_attempt_at === null ? null : instant(item.next_attempt_at);
    if (!Number.isFinite(updated) || (due !== null && !Number.isFinite(due))
      || (due !== null) !== ['pending', 'failed'].includes(item.status)) return invalid;
    rows.push({ id: item.id, status: item.status, attempts: item.attempts, updated, due,
      reason: reason(item.last_error, item.last_status_code) });
  }
  return { kind: 'page', rows, next };
}

export async function loadDeliveryHistory(
  filter: DeliveryFilter, cursor: string | null, epoch: number, signal: AbortSignal,
): Promise<HistoryResult> {
  const current = () => !signal.aborted && epoch === getAuthEpoch();
  if (!current()) return { kind: 'cancelled' };
  if (!Object.prototype.hasOwnProperty.call(paths, filter)
    || (cursor !== null && !validCursor(cursor))) return { kind: 'invalid' };
  try {
    await initializeStoredToken();
    if (!current()) return { kind: 'cancelled' };
    if (!getAuthToken()) return { kind: 'login' };
    const suffix = cursor ? '&cursor=' + encodeURIComponent(cursor) : '';
    const response = await api.get<unknown>(paths[filter] + suffix, {
      signal, timeoutMs: 8000, retries: 0, maxResponseChars: 65536, rejectRedirects: true,
    });
    if (!current()) return { kind: 'cancelled' };
    if (response.status === 401) return { kind: 'login' };
    if (response.status === 403) return { kind: 'forbidden' };
    if (response.status === 503) return { kind: 'setup' };
    if (!response.ok || response.status !== 200) return { kind: 'unavailable' };
    return parsePage(response.data, filter, cursor);
  } catch {
    return { kind: current() ? 'unavailable' : 'cancelled' };
  }
}
