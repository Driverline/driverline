import type {
  AdminDataset,
  AdminDatasetImport,
  AssignmentDetail,
  AssignmentReport,
  AssignmentSummary,
  AuthConfig,
  CandleResponse,
  ClassDetail,
  ClassSummary,
  InstructorDashboard,
  Instrument,
  JournalEntry,
  SessionState,
  SessionSummary,
  StudentDashboard,
  SubmissionSummary,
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
  classes: () => request<ClassSummary[]>('/api/classes'),
  createClass: (payload: { name: string; description?: string | null }) =>
    request<{ class: { id: string; name: string; description?: string | null } }>('/api/classes', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  classDetail: (classId: string) => request<ClassDetail>(`/api/classes/${classId}`),
  addClassMember: (classId: string, payload: { user_id?: string | null; email?: string | null; role?: string }) =>
    request<{ ok: boolean; user_id: string; status: string }>(`/api/classes/${classId}/members`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  removeClassMember: (classId: string, userId: string) =>
    request<{ ok: boolean }>(`/api/classes/${classId}/members/${userId}`, { method: 'DELETE' }),
  classAssignments: (classId: string) => request<AssignmentSummary[]>(`/api/classes/${classId}/assignments`),
  createAssignment: (
    classId: string,
    payload: {
      title: string;
      description?: string | null;
      instrument_key?: string;
      version?: string | null;
      rules?: Record<string, unknown>;
      constraints?: Record<string, unknown>;
      simulation_settings?: Record<string, unknown>;
      grading_policy?: Record<string, unknown>;
      due_at?: string | null;
      is_template?: boolean;
    },
  ) =>
    request<{ assignment: { id: string; title: string; status: string } }>(`/api/classes/${classId}/assignments`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  assignment: (assignmentId: string) => request<AssignmentDetail>(`/api/assignments/${assignmentId}`),
  updateAssignment: (
    assignmentId: string,
    payload: {
      title?: string | null;
      description?: string | null;
      rules?: Record<string, unknown> | null;
      constraints?: Record<string, unknown> | null;
      simulation_settings?: Record<string, unknown> | null;
      grading_policy?: Record<string, unknown> | null;
      due_at?: string | null;
    },
  ) =>
    request<{ ok: boolean; assignment_id: string }>(`/api/assignments/${assignmentId}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  publishAssignment: (assignmentId: string) =>
    request<{ ok: boolean; status: string }>(`/api/assignments/${assignmentId}/publish`, { method: 'POST' }),
  closeAssignment: (assignmentId: string) =>
    request<{ ok: boolean; status: string }>(`/api/assignments/${assignmentId}/close`, { method: 'POST' }),
  participateAssignment: (assignmentId: string) =>
    request<{ attempt_id: string; session: SessionState }>(`/api/assignments/${assignmentId}/participate`, {
      method: 'POST',
    }),
  submitAssignment: (assignmentId: string) =>
    request<{ ok: boolean; attempt_id: string; automated_score?: number | null; final_score?: number | null }>(
      `/api/assignments/${assignmentId}/submit`,
      { method: 'POST' },
    ),
  assignmentSubmissions: (assignmentId: string) =>
    request<SubmissionSummary[]>(`/api/assignments/${assignmentId}/submissions`),
  gradeAssignment: (assignmentId: string, attemptId: string, payload: { manual_score: number; feedback?: string | null }) =>
    request<{ ok: boolean; final_score?: number | null }>(`/api/assignments/${assignmentId}/attempts/${attemptId}/grade`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  assignmentReport: (assignmentId: string) => request<AssignmentReport>(`/api/assignments/${assignmentId}/report`),
  createJournalEntry: (sessionId: string, payload: { entry_type?: string; content: string }) =>
    request<{ entry_id: string; created_at: string }>(`/api/sessions/${sessionId}/journal`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  journalEntries: (sessionId: string) => request<JournalEntry[]>(`/api/sessions/${sessionId}/journal`),
  instructorDashboard: () => request<InstructorDashboard>('/api/instructor/dashboard'),
  studentDashboard: () => request<StudentDashboard>('/api/student/dashboard'),
  traderDashboard: () => request<SessionSummary[]>('/api/trader/dashboard'),
};
