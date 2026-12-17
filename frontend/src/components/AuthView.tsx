import React, { useState } from 'react';
import { api, setToken } from '../api';
import type { AuthResponse } from '../types';

interface Props {
  onAuthenticated: (res: AuthResponse) => void;
}

const DEMO_ACCOUNTS = [
  { email: 'owner@patelrao.demo', label: 'Patel & Rao — Owner (all clients)' },
  { email: 'assigned@patelrao.demo', label: 'Arjun Rao — Accountant (Juniper, Meridian)' },
  { email: 'unassigned@patelrao.demo', label: 'Priya Nair — Unassigned member (none)' },
  { email: 'client.juniper@patelrao.demo', label: 'Kiran Shah — Client user (Juniper)' },
  { email: 'owner@vermaledger.demo', label: 'Verma Ledger — Owner (Firm B)' },
];

export const AuthView: React.FC<Props> = ({ onAuthenticated }) => {
  const [mode, setMode] = useState<'login' | 'signup'>('login');
  const [email, setEmail] = useState('owner@patelrao.demo');
  const [password, setPassword] = useState('PracticeDeskDemo!2026');
  const [fullName, setFullName] = useState('');
  const [firmName, setFirmName] = useState('');
  const [isSolo, setIsSolo] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const res =
        mode === 'login'
          ? await api.login({ email, password })
          : await api.signup({
              full_name: fullName,
              email,
              password,
              firm_name: firmName,
              is_solo: isSolo,
            });
      setToken(res.access_token);
      onAuthenticated(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Authentication failed');
    } finally {
      setLoading(false);
    }
  };

  const fillDemo = (demoEmail: string) => {
    setMode('login');
    setEmail(demoEmail);
    setPassword('PracticeDeskDemo!2026');
    setError(null);
  };

  return (
    <div className="auth-page">
      <div className="auth-box">
        <div style={{ fontSize: 16, fontWeight: 600, letterSpacing: '-0.02em' }}>Practice Desk</div>
        <div className="subtle" style={{ fontSize: 12.5, marginTop: 2 }}>
          Client document review for accounting firms
        </div>

        <div className="auth-tabs">
          <button
            type="button"
            className={`tab-link ${mode === 'login' ? 'active' : ''}`}
            style={{ paddingBottom: 8 }}
            onClick={() => setMode('login')}
          >
            Sign in
          </button>
          <button
            type="button"
            className={`tab-link ${mode === 'signup' ? 'active' : ''}`}
            style={{ paddingBottom: 8 }}
            onClick={() => setMode('signup')}
          >
            Create firm
          </button>
        </div>

        {error && (
          <div className="notice err" style={{ marginBottom: 14 }}>
            {error}
          </div>
        )}

        <form onSubmit={submit} style={{ display: 'grid', gap: 12 }}>
          {mode === 'signup' && (
            <>
              <div>
                <label className="field-label">Full name</label>
                <input className="input" required value={fullName} onChange={(e) => setFullName(e.target.value)} />
              </div>
              <div>
                <label className="field-label">Firm name</label>
                <input className="input" required value={firmName} onChange={(e) => setFirmName(e.target.value)} />
              </div>
              <label style={{ display: 'flex', alignItems: 'center', gap: 7, fontSize: 12.5, color: 'var(--ink-muted)', cursor: 'pointer' }}>
                <input type="checkbox" checked={isSolo} onChange={(e) => setIsSolo(e.target.checked)} />
                Solo practice
              </label>
            </>
          )}
          <div>
            <label className="field-label">Email</label>
            <input className="input" type="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
          </div>
          <div>
            <label className="field-label">Password</label>
            <input className="input" type="password" required minLength={8} value={password} onChange={(e) => setPassword(e.target.value)} />
          </div>
          <button className="btn btn-primary" type="submit" disabled={loading} style={{ height: 36, marginTop: 4 }}>
            {loading ? 'Signing in…' : mode === 'login' ? 'Sign in' : 'Create firm'}
          </button>
        </form>

        {mode === 'login' && (
          <div style={{ marginTop: 22, paddingTop: 14, borderTop: '1px solid var(--border)' }}>
            <div style={{ fontSize: 11, fontWeight: 500, color: 'var(--ink-subtle)', marginBottom: 6 }}>
              Demo accounts (password prefilled)
            </div>
            <div>
              {DEMO_ACCOUNTS.map((d) => (
                <button key={d.email} type="button" className="demo-row" onClick={() => fillDemo(d.email)}>
                  <span>{d.label}</span>
                  <span className="mono subtle" style={{ fontSize: 10.5 }}>Use</span>
                </button>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
