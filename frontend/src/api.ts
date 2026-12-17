import type {
  AuditEntry,
  AuthResponse,
  ChatMessage,
  ChatSession,
  ClientWorkspace,
  DocumentExtraction,
  DocumentItem,
  FirmMembership,
  Member,
  MetricsData,
  UploadResultItem,
  User,
} from './types';

const TOKEN_KEY = 'practice_desk_jwt';

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY);
}

export function setToken(token: string | null): void {
  if (token) {
    localStorage.setItem(TOKEN_KEY, token);
  } else {
    localStorage.removeItem(TOKEN_KEY);
  }
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = getToken();
  const headers = new Headers(init.headers || {});
  if (token) {
    headers.set('Authorization', `Bearer ${token}`);
  }
  if (!(init.body instanceof FormData) && !headers.has('Content-Type') && init.body) {
    headers.set('Content-Type', 'application/json');
  }

  const res = await fetch(path, { ...init, headers });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const data = await res.json();
      detail = data.detail || JSON.stringify(data);
    } catch {
      detail = await res.text().catch(() => detail);
    }
    throw new ApiError(res.status, detail);
  }
  return res.json() as Promise<T>;
}

export const api = {
  signup(body: { full_name: string; email: string; password: string; firm_name: string; is_solo: boolean }) {
    return request<AuthResponse>('/api/auth/signup', { method: 'POST', body: JSON.stringify(body) });
  },
  login(body: { email: string; password: string }) {
    return request<AuthResponse>('/api/auth/login', { method: 'POST', body: JSON.stringify(body) });
  },
  me() {
    return request<{ user: User; memberships: FirmMembership[] }>('/api/auth/me');
  },
  listClients(firmId: string) {
    return request<ClientWorkspace[]>(`/api/firms/${firmId}/clients`);
  },
  createClient(firmId: string, body: { name: string; description?: string }) {
    return request<ClientWorkspace>(`/api/firms/${firmId}/clients`, { method: 'POST', body: JSON.stringify(body) });
  },
  getClient(clientId: string) {
    return request<ClientWorkspace>(`/api/clients/${clientId}`);
  },
  listMembers(firmId: string) {
    return request<Member[]>(`/api/firms/${firmId}/members`);
  },
  inviteMember(firmId: string, body: { email: string; full_name: string; role: string; password?: string }) {
    return request<Member>(`/api/firms/${firmId}/members`, { method: 'POST', body: JSON.stringify(body) });
  },
  grantAccess(clientId: string, userId: string, accessLevel = 'collaborate') {
    return request<{ ok: boolean }>(`/api/clients/${clientId}/access`, {
      method: 'POST',
      body: JSON.stringify({ user_id: userId, access_level: accessLevel }),
    });
  },
  revokeAccess(clientId: string, userId: string) {
    return request<{ ok: boolean }>(`/api/clients/${clientId}/access/${userId}`, { method: 'DELETE' });
  },
  listAudit(firmId: string) {
    return request<AuditEntry[]>(`/api/firms/${firmId}/audit`);
  },
  listDocuments(clientId: string) {
    return request<DocumentItem[]>(`/api/clients/${clientId}/documents`);
  },
  uploadDocuments(clientId: string, files: File[], simulateTransientFailures = 0) {
    const fd = new FormData();
    files.forEach((f) => fd.append('files', f));
    fd.append('simulate_transient_failures', String(simulateTransientFailures));
    return request<{ firm_id: string; client_id: string; results: UploadResultItem[] }>(
      `/api/clients/${clientId}/documents`,
      { method: 'POST', body: fd },
    );
  },
  getExtraction(clientId: string, docId: string) {
    return request<DocumentExtraction>(`/api/clients/${clientId}/documents/${docId}/extraction`);
  },
  retryDocument(clientId: string, docId: string, simulateTransientFailures = 0) {
    return request<DocumentItem>(
      `/api/clients/${clientId}/documents/${docId}/retry?simulate_transient_failures=${simulateTransientFailures}`,
      { method: 'POST' },
    );
  },
  deleteDocument(clientId: string, docId: string) {
    return request<{ ok: boolean }>(`/api/clients/${clientId}/documents/${docId}`, { method: 'DELETE' });
  },
  pageImageUrl(clientId: string, docId: string, pageNumber: number) {
    const tok = encodeURIComponent(getToken() || '');
    return `/api/clients/${clientId}/documents/${docId}/pages/${pageNumber}/image?token=${tok}`;
  },
  cropImageUrl(clientId: string, docId: string, pageNumber: number, bbox: number[]) {
    const tok = encodeURIComponent(getToken() || '');
    const b = bbox.join(',');
    return `/api/clients/${clientId}/documents/${docId}/pages/${pageNumber}/crop?bbox=${encodeURIComponent(b)}&token=${tok}`;
  },
  exportJsonUrl(clientId: string, docId: string) {
    const tok = encodeURIComponent(getToken() || '');
    return `/api/clients/${clientId}/documents/${docId}/export?token=${tok}`;
  },
  listChatSessions(clientId: string) {
    return request<ChatSession[]>(`/api/clients/${clientId}/chat/sessions`);
  },
  createChatSession(clientId: string, title = 'New conversation', docScopeId: string | null = null) {
    return request<ChatSession>(`/api/clients/${clientId}/chat/sessions`, {
      method: 'POST',
      body: JSON.stringify({ title, doc_scope_id: docScopeId }),
    });
  },
  listMessages(clientId: string, sessionId: string) {
    return request<ChatMessage[]>(`/api/clients/${clientId}/chat/sessions/${sessionId}/messages`);
  },
  askChat(clientId: string, sessionId: string, question: string, documentId: string | null, bypassCache = false) {
    return request<ChatMessage>(`/api/clients/${clientId}/chat/sessions/${sessionId}/messages`, {
      method: 'POST',
      body: JSON.stringify({ question, document_id: documentId, bypass_cache: bypassCache }),
    });
  },
  metrics() {
    return request<MetricsData>('/api/metrics');
  },
};
