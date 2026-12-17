import React, { useState } from 'react';
import { Plus } from 'lucide-react';
import type { ClientWorkspace, FirmMembership, User } from '../types';

interface Props {
  user: User;
  memberships: FirmMembership[];
  activeFirm: FirmMembership | null;
  clients: ClientWorkspace[];
  activeClient: ClientWorkspace | null;
  onSelectFirm: (firmId: string) => void;
  onSelectClient: (clientId: string) => void;
  onCreateClient: (name: string, description: string) => Promise<void>;
  onOpenMetrics: () => void;
  onLogout: () => void;
}

export const Sidebar: React.FC<Props> = ({
  user,
  memberships,
  activeFirm,
  clients,
  activeClient,
  onSelectFirm,
  onSelectClient,
  onCreateClient,
  onOpenMetrics,
  onLogout,
}) => {
  const [showNew, setShowNew] = useState(false);
  const [name, setName] = useState('');
  const [desc, setDesc] = useState('');
  const [creating, setCreating] = useState(false);

  const canManage = activeFirm && (activeFirm.role === 'owner' || activeFirm.role === 'admin');

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    setCreating(true);
    try {
      await onCreateClient(name.trim(), desc.trim());
      setName('');
      setDesc('');
      setShowNew(false);
    } finally {
      setCreating(false);
    }
  };

  return (
    <aside className="sidebar">
      <div className="sidebar-head">
        <span className="wordmark">Practice Desk</span>
      </div>

      <div className="rail-block">
        <div className="rail-label">Firm</div>
        {memberships.length > 1 ? (
          <select
            className="firm-select"
            value={activeFirm?.firm_id || ''}
            onChange={(e) => onSelectFirm(e.target.value)}
          >
            {memberships.map((m) => (
              <option key={m.firm_id} value={m.firm_id}>
                {m.firm_name}
              </option>
            ))}
          </select>
        ) : (
          <>
            <div className="firm-name-static">{activeFirm?.firm_name || '—'}</div>
            <div className="firm-role-line">{activeFirm?.role || ''}</div>
          </>
        )}
      </div>

      <div style={{ padding: '12px 12px 4px' }}>
        <div className="rail-label">
          <span>Clients</span>
          {canManage && (
            <button
              type="button"
              className="btn-icon"
              style={{ width: 20, height: 20 }}
              title="New client workspace"
              onClick={() => setShowNew((v) => !v)}
            >
              <Plus size={14} />
            </button>
          )}
        </div>
      </div>

      {showNew && canManage && (
        <form onSubmit={handleCreate} style={{ padding: '0 12px 10px', display: 'grid', gap: 6 }}>
          <input
            className="input"
            placeholder="Client name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            required
            style={{ height: 30, fontSize: 12.5 }}
          />
          <input
            className="input"
            placeholder="Note (optional)"
            value={desc}
            onChange={(e) => setDesc(e.target.value)}
            style={{ height: 30, fontSize: 12 }}
          />
          <div style={{ display: 'flex', gap: 6 }}>
            <button type="submit" className="btn btn-primary btn-sm" style={{ flex: 1 }} disabled={creating}>
              {creating ? 'Adding…' : 'Add'}
            </button>
            <button type="button" className="btn btn-sm" onClick={() => setShowNew(false)}>
              Cancel
            </button>
          </div>
        </form>
      )}

      <div className="client-list">
        {clients.length === 0 ? (
          <div className="subtle" style={{ padding: '6px 8px', fontSize: 12, lineHeight: 1.45 }}>
            No assigned client workspaces.
          </div>
        ) : (
          clients.map((c) => {
            const isActive = activeClient?.id === c.id;
            return (
              <button
                key={c.id}
                type="button"
                className={`client-item ${isActive ? 'active' : ''}`}
                onClick={() => onSelectClient(c.id)}
              >
                <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{c.name}</span>
                <span className="client-count num">
                  {c.processing_count > 0 && <span className="dot warn" title="Processing" />}
                  {c.failed_count > 0 && <span className="dot err" title="Failed" />}
                  <span>{c.document_count}</span>
                </span>
              </button>
            );
          })
        )}
      </div>

      <div className="rail-foot">
        <button type="button" className="rail-link" onClick={onOpenMetrics}>
          Queue & cache status
        </button>
        <div className="rail-user">
          <div style={{ minWidth: 0 }}>
            <div style={{ fontSize: 12, fontWeight: 500, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              {user.full_name}
            </div>
            <div className="subtle" style={{ fontSize: 11, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              {user.email}
            </div>
          </div>
          <button type="button" className="btn-text" onClick={onLogout}>
            Sign out
          </button>
        </div>
      </div>
    </aside>
  );
};
