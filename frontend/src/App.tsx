import { useCallback, useEffect, useState } from 'react';
import { api, ApiError, getToken, setToken } from './api';
import { AdminPanel } from './components/AdminPanel';
import { AuthView } from './components/AuthView';
import { ChatPanel } from './components/ChatPanel';
import { DocumentsPanel } from './components/DocumentsPanel';
import { EvidenceDrawer } from './components/EvidenceDrawer';
import { MetricsModal } from './components/MetricsModal';
import { Sidebar } from './components/Sidebar';
import type { AuthResponse, ClientWorkspace, DocumentItem, FirmMembership, User } from './types';

type ViewTab = 'documents' | 'chat' | 'admin';

function parseHashRoute(): { clientId: string | null; docId: string | null; page: number } {
  const hash = window.location.hash || '';
  const m = hash.match(/^#\/clients\/([^/?]+)(?:\/documents\/([^/?]+))?(?:\?page=(\d+))?/);
  if (!m) return { clientId: null, docId: null, page: 1 };
  return {
    clientId: m[1] || null,
    docId: m[2] || null,
    page: m[3] ? parseInt(m[3], 10) : 1,
  };
}

export default function App() {
  const [booting, setBooting] = useState(true);
  const [user, setUser] = useState<User | null>(null);
  const [memberships, setMemberships] = useState<FirmMembership[]>([]);
  const [activeFirmId, setActiveFirmId] = useState<string | null>(null);
  const [clients, setClients] = useState<ClientWorkspace[]>([]);
  const [activeClientId, setActiveClientId] = useState<string | null>(null);
  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [activeTab, setActiveTab] = useState<ViewTab>('documents');
  const [showMetrics, setShowMetrics] = useState(false);
  const [deniedMessage, setDeniedMessage] = useState<string | null>(null);
  const [drawer, setDrawer] = useState<{ docId: string; page: number; bbox: number[] | null } | null>(null);

  const activeFirm = memberships.find((m) => m.firm_id === activeFirmId) || null;
  const activeClient = clients.find((c) => c.id === activeClientId) || null;
  const canManage = Boolean(activeFirm && (activeFirm.role === 'owner' || activeFirm.role === 'admin'));

  const hydrateSession = useCallback(async (u: User, mems: FirmMembership[]) => {
    setUser(u);
    setMemberships(mems);
    if (mems.length > 0) setActiveFirmId(mems[0].firm_id);

    const route = parseHashRoute();
    if (route.clientId) {
      try {
        const ws = await api.getClient(route.clientId);
        setDeniedMessage(null);
        setActiveFirmId(ws.firm_id);
        setActiveClientId(ws.id);
        if (route.docId) setDrawer({ docId: route.docId, page: route.page || 1, bbox: null });
      } catch (err) {
        if (err instanceof ApiError && (err.status === 403 || err.status === 404)) {
          setDeniedMessage(err.message);
        }
      }
    }
  }, []);

  useEffect(() => {
    if (!getToken()) {
      setBooting(false);
      return;
    }
    api
      .me()
      .then((res) => hydrateSession(res.user, res.memberships))
      .catch(() => setToken(null))
      .finally(() => setBooting(false));
  }, [hydrateSession]);

  useEffect(() => {
    const onHash = () => {
      if (!user) return;
      const route = parseHashRoute();
      if (!route.clientId) {
        setDeniedMessage(null);
        return;
      }
      api
        .getClient(route.clientId)
        .then((ws) => {
          setDeniedMessage(null);
          setActiveFirmId(ws.firm_id);
          setActiveClientId(ws.id);
          if (route.docId) setDrawer({ docId: route.docId, page: route.page || 1, bbox: null });
        })
        .catch((err) => {
          if (err instanceof ApiError && (err.status === 403 || err.status === 404)) {
            setDeniedMessage(err.message);
          }
        });
    };
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, [user]);

  const refreshClients = useCallback(async (firmId: string) => {
    try {
      const list = await api.listClients(firmId);
      setClients(list);
      setActiveClientId((prev) => {
        if (prev && list.some((c) => c.id === prev)) return prev;
        return list.length > 0 ? list[0].id : null;
      });
    } catch {
      setClients([]);
    }
  }, []);

  useEffect(() => {
    if (activeFirmId) refreshClients(activeFirmId);
  }, [activeFirmId, refreshClients]);

  const refreshDocuments = useCallback(async () => {
    if (!activeClientId || !activeFirmId) return;
    try {
      const [docs, wsList] = await Promise.all([
        api.listDocuments(activeClientId),
        api.listClients(activeFirmId),
      ]);
      setDocuments(docs);
      setClients(wsList);
    } catch (err) {
      if (err instanceof ApiError && err.status === 403) setDeniedMessage(err.message);
    }
  }, [activeClientId, activeFirmId]);

  useEffect(() => {
    if (!activeClientId) {
      setDocuments([]);
      return;
    }
    setDrawer(null);
    refreshDocuments();
  }, [activeClientId, refreshDocuments]);

  useEffect(() => {
    const hasActiveJobs = documents.some((d) => d.status === 'queued' || d.status === 'processing');
    if (!hasActiveJobs || !activeClientId) return;
    const timer = setInterval(refreshDocuments, 2000);
    return () => clearInterval(timer);
  }, [documents, activeClientId, refreshDocuments]);

  const handleAuth = async (res: AuthResponse) => {
    setDeniedMessage(null);
    await hydrateSession(res.user, res.memberships);
  };

  const handleLogout = () => {
    setToken(null);
    setUser(null);
    setMemberships([]);
    setActiveFirmId(null);
    setClients([]);
    setActiveClientId(null);
    setDocuments([]);
    setDeniedMessage(null);
    setDrawer(null);
    window.location.hash = '';
  };

  const handleCreateClient = async (name: string, description: string) => {
    if (!activeFirmId) return;
    const created = await api.createClient(activeFirmId, { name, description: description || undefined });
    await refreshClients(activeFirmId);
    setActiveClientId(created.id);
    setActiveTab('documents');
    setDeniedMessage(null);
  };

  if (booting) {
    return <div style={{ padding: 40, color: 'var(--ink-subtle)' }}>Loading…</div>;
  }

  if (!user) {
    return <AuthView onAuthenticated={handleAuth} />;
  }

  const canDelete = activeFirm ? activeFirm.role !== 'client' : false;

  return (
    <div className="app-shell">
      <Sidebar
        user={user}
        memberships={memberships}
        activeFirm={activeFirm}
        clients={clients}
        activeClient={activeClient}
        onSelectFirm={(fid) => {
          setActiveFirmId(fid);
          setActiveClientId(null);
          setDeniedMessage(null);
          setActiveTab('documents');
        }}
        onSelectClient={(cid) => {
          setActiveClientId(cid);
          setDeniedMessage(null);
          window.location.hash = `/clients/${cid}`;
        }}
        onCreateClient={handleCreateClient}
        onOpenMetrics={() => setShowMetrics(true)}
        onLogout={handleLogout}
      />

      <main className="main-area">
        <header className="topbar">
          <div className="topbar-left">
            <span className="crumb-firm">{activeFirm?.firm_name || '—'}</span>
            {activeClient && !deniedMessage && (
              <>
                <span className="crumb-sep">/</span>
                <span className="crumb-client">{activeClient.name}</span>
              </>
            )}
          </div>

          <nav className="topbar-tabs" aria-label="Workspace navigation">
            <button
              type="button"
              className={`tab-link ${activeTab === 'documents' ? 'active' : ''}`}
              onClick={() => {
                setDeniedMessage(null);
                setActiveTab('documents');
              }}
            >
              Documents
            </button>
            <button
              type="button"
              className={`tab-link ${activeTab === 'chat' ? 'active' : ''}`}
              onClick={() => {
                setDeniedMessage(null);
                setActiveTab('chat');
              }}
            >
              Chat
            </button>
            {canManage && (
              <button
                type="button"
                className={`tab-link ${activeTab === 'admin' ? 'active' : ''}`}
                onClick={() => {
                  setDeniedMessage(null);
                  setActiveTab('admin');
                }}
              >
                Team
              </button>
            )}
          </nav>
        </header>

        {deniedMessage ? (
          <div className="content-scroll">
            <div style={{ maxWidth: 460, paddingTop: 40 }}>
              <div style={{ fontSize: 15, fontWeight: 600, marginBottom: 6 }}>403 — Access denied</div>
              <p className="muted" style={{ margin: '0 0 16px' }}>{deniedMessage}</p>
              <button
                type="button"
                className="btn"
                onClick={() => {
                  setDeniedMessage(null);
                  window.location.hash = activeClient ? `/clients/${activeClient.id}` : '';
                }}
              >
                Back to workspace
              </button>
            </div>
          </div>
        ) : activeTab === 'admin' && activeFirm ? (
          <div className="content-scroll">
            <AdminPanel firm={activeFirm} clients={clients} />
          </div>
        ) : !activeClient ? (
          <div className="content-scroll">
            <div className="muted" style={{ paddingTop: 28, maxWidth: 440 }}>
              {canManage
                ? 'No client workspaces yet. Use the + button next to Clients in the left sidebar to create one.'
                : 'No client workspaces are assigned to your account. Ask your firm administrator for access.'}
            </div>
          </div>
        ) : activeTab === 'chat' ? (
          <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
            <ChatPanel
              client={activeClient}
              documents={documents}
              onOpenEvidence={(docId, page, bbox) => setDrawer({ docId, page, bbox })}
            />
          </div>
        ) : (
          <div className="content-scroll">
            <DocumentsPanel
              client={activeClient}
              documents={documents}
              canDelete={canDelete}
              onRefresh={refreshDocuments}
              onInspect={(docId, page = 1, bbox = null) => setDrawer({ docId, page, bbox })}
            />
          </div>
        )}
      </main>

      {drawer && activeClient && (
        <EvidenceDrawer
          clientId={activeClient.id}
          documentId={drawer.docId}
          initialPage={drawer.page}
          initialBbox={drawer.bbox}
          onClose={() => setDrawer(null)}
        />
      )}

      {showMetrics && <MetricsModal onClose={() => setShowMetrics(false)} />}
    </div>
  );
}
