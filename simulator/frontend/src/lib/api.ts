import type {
  AdminDataset,
  AdminDatasetImport,
  AuthConfig,
  CandleResponse,
  Instrument,
  SessionState,
  SessionSummary,
  User,
} from '../types';

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  if (options.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json');
  if ((options.method ?? 'GET').toUpperCase() !== 'GET') headers.set('X-Sim-Request', '1');
  const response = await fetch(path, { credentials: 'include', ...options, headers });
  let payload: unknown = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }
  if (!response.ok) {
    const detail = (payload as { detail?: unknown } | null)?.detail;
    const message = typeof detail === 'string' ? detail : `Request failed with status ${response.status}`;
    throw new ApiError(response.status, message);
  }
  return payload as T;
}

export const api = {
  authConfig: () => request<AuthConfig>('/api/auth/config'),
  me: () => request<User>('/api/me'),
  devLogin: (displayName?: string) =>
    request<{ ok: boolean; user: { id: string; display_name: string } }>('/api/auth/dev-login', {
      method: 'POST',
      body: JSON.stringify({ display_name: displayName ?? null }),
    }),
  logout: () => request<{ ok: boolean }>('/api/auth/logout', { method: 'POST' }),
  instruments: () => request<Instrument[]>('/api/instruments'),
  createSession: (instrumentKey: string, startingBalance = 10000) =>
    request<SessionState>('/api/sessions', {
      method: 'POST',
      body: JSON.stringify({ instrument_key: instrumentKey, starting_balance: startingBalance }),
    }),
  listSessions: () => request<SessionSummary[]>('/api/sessions'),
  session: (sessionId: string) => request<SessionState>(`/api/sessions/${sessionId}`),
  candles: (sessionId: string, timeframe = 'M1') =>
    request<CandleResponse>(`/api/sessions/${sessionId}/candles?limit=1500&timeframe=${encodeURIComponent(timeframe)}`),
  clock: (sessionId: string, action: string, rate?: number) =>
    request<{ state: SessionState }>(`/api/sessions/${sessionId}/clock`, {
      method: 'POST',
      body: JSON.stringify({
        action,
        rate: rate ?? null,
        request_id: crypto.randomUUID(),
      }),
    }),
  placeOrder: (sessionId: string, payload: Record<string, unknown>) =>
    request<{ order: unknown; created: boolean }>(`/api/sessions/${sessionId}/orders`, {
      method: 'POST',
      body: JSON.stringify({ ...payload, idempotency_key: crypto.randomUUID() }),
    }),
  cancelOrder: (sessionId: string, orderId: string) =>
    request<{ order: unknown }>(`/api/sessions/${sessionId}/orders/${orderId}/cancel`, { method: 'POST' }),
  closePosition: (sessionId: string, positionId: string) =>
    request<{ state: SessionState }>(`/api/sessions/${sessionId}/positions/${positionId}/close`, {
      method: 'POST',
      body: JSON.stringify({}),
    }),
  modifyPosition: (
    sessionId: string,
    positionId: string,
    payload: { stop_loss: number | null; take_profit: number | null; trailing_stop: number | null },
  ) =>
    request<{ position: unknown }>(`/api/sessions/${sessionId}/positions/${positionId}/modify`, {
      method: 'POST',
      body: JSON.stringify({ ...payload, stop_loss_provided: true }),
    }),
  adminDatasets: () => request<AdminDataset[]>('/api/admin/datasets'),
  importDataset: (payload: AdminDatasetImport) =>
    request<{ dataset: AdminDataset }>('/api/admin/datasets/import', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
};
