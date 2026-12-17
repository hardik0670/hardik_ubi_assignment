import React, { useEffect, useState } from 'react';
import { api } from '../api';
import type { AuditEntry, ClientWorkspace, FirmMembership, Member } from '../types';

interface Props {
  firm: FirmMembership;
  clients: ClientWorkspace[];
}

export const AdminPanel: React.FC<Props> = ({ firm, clients }) => {
  const [members, setMembers] = useState<Member[]>([]);
  const [audit, setAudit] = useState<AuditEntry[]>([]);
  const [email, setEmail] = useState('');
  const [fullName, setFullName] = useState('');
  const [role, setRole] = useState<'accountant' | 'admin' | 'client'>('accountant');
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);

  const load = async () => {
    try {
      const [m, a] = await Promise.all([api.listMembers(firm.firm_id), api.listAudit(firm.firm_id)]);
      setMembers(m);
      setAudit(a);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load team');
    }
  };

  useEffect(() => {
    load();
  }, [firm.firm_id]);

  const invite = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setInfo(null);
    try {
      await api.inviteMember(firm.firm_id, { email, full_name: fullName, role });
      setEmail('');
      setFullName('');
      setInfo('Member saved.');
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Invite failed');
    }
  };

  const toggleAccess = async (member: Member, clientId: string) => {
    const has = member.assigned_client_ids.includes(clientId);
    try {
      if (has) {
        await api.revokeAccess(clientId, member.user_id);
      } else {
        await api.grantAccess(clientId, member.user_id, member.role === 'client' ? 'client_upload_chat' : 'collaborate');
      }
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Update failed');
    }
  };

  return (
    <div className="page-container">
      {error && <div className="notice err" style={{ marginBottom: 14 }}>{error}</div>}
      {info && <div className="notice ok" style={{ marginBottom: 14 }}>{info}</div>}

      <div className="section-block">
        <h3 className="section-heading">Add member</h3>
        <form onSubmit={invite} style={{ display: 'grid', gridTemplateColumns: '1fr 1.2fr 140px auto', gap: 8, maxWidth: 760 }}>
          <input className="input" placeholder="Full name" required value={fullName} onChange={(e) => setFullName(e.target.value)} />
          <input className="input" type="email" placeholder="name@firm.com" required value={email} onChange={(e) => setEmail(e.target.value)} />
          <select className="select" value={role} onChange={(e) => setRole(e.target.value as 'accountant' | 'admin' | 'client')}>
            <option value="accountant">Accountant</option>
            <option value="admin">Admin</option>
            <option value="client">Client user</option>
          </select>
          <button type="submit" className="btn btn-primary">Add</button>
        </form>
      </div>

      <div className="section-block">
        <h3 className="section-heading">Workspace access</h3>
        <div className="table-wrap">
          <table className="ledger">
            <thead>
              <tr>
                <th>Member</th>
                <th>Role</th>
                {clients.map((c) => (
                  <th key={c.id} style={{ textAlign: 'center' }}>{c.name}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {members.map((m) => {
                const isAdmin = m.role === 'owner' || m.role === 'admin';
                return (
                  <tr key={m.user_id}>
                    <td>
                      <div style={{ fontWeight: 500 }}>{m.full_name}</div>
                      <div className="subtle" style={{ fontSize: 11.5 }}>{m.email}</div>
                    </td>
                    <td style={{ textTransform: 'capitalize' }} className="muted">{m.role}</td>
                    {clients.map((c) => (
                      <td key={c.id} style={{ textAlign: 'center' }}>
                        <input
                          type="checkbox"
                          checked={isAdmin || m.assigned_client_ids.includes(c.id)}
                          disabled={isAdmin}
                          onChange={() => toggleAccess(m, c.id)}
                        />
                      </td>
                    ))}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      <div className="section-block">
        <h3 className="section-heading">Access log</h3>
        <div className="table-wrap">
          <table className="ledger">
            <thead>
              <tr>
                <th>Timestamp</th>
                <th>Action</th>
                <th>Outcome</th>
                <th>Detail</th>
              </tr>
            </thead>
            <tbody>
              {audit.slice(0, 25).map((a) => (
                <tr key={a.id}>
                  <td className="mono subtle" style={{ whiteSpace: 'nowrap' }}>{new Date(a.created_at).toLocaleString()}</td>
                  <td className="mono">{a.action}</td>
                  <td>
                    <span className={`status-inline ${a.outcome === 'denied' ? 'err' : 'ok'}`}>
                      <span className={`dot ${a.outcome === 'denied' ? 'err' : 'ok'}`} />
                      {a.outcome}
                    </span>
                  </td>
                  <td className="muted" style={{ fontSize: 12 }}>{a.detail || a.resource_id || '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
};
