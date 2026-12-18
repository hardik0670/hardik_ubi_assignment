import React, { useState } from 'react';
import { ArrowRight } from 'lucide-react';
import { api, setToken } from '../api';
import type { AuthResponse } from '../types';

interface Props {
  onAuthenticated: (res: AuthResponse) => void;
}

const DEMO_ACCOUNTS = [
  { email: 'owner@patelrao.demo', name: 'Meera Patel', role: 'Owner · all 3 clients', firm: 'Patel & Rao' },
  { email: 'assigned@patelrao.demo', name: 'Arjun Rao', role: 'Accountant · Juniper, Meridian', firm: 'Patel & Rao' },
  { email: 'unassigned@patelrao.demo', name: 'Priya Nair', role: 'Unassigned · 0 clients', firm: 'Patel & Rao' },
  { email: 'client.juniper@patelrao.demo', name: 'Kiran Shah', role: 'Client · Juniper only', firm: 'Patel & Rao' },
  { email: 'owner@vermaledger.demo', name: 'Rohan Verma', role: 'Owner · Northstar Foods', firm: 'Verma Ledger' },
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
    <div className="landing-shell">
      <div className="landing-grid">
        {/* Left: Editorial copy + restrained document ledger preview */}
        <section className="landing-left">
          <header className="landing-brand">
            <span className="landing-wordmark">Practice Desk</span>
            <span className="landing-divider-dot" aria-hidden="true" />
            <span className="landing-tag">Accounting workspaces</span>
          </header>

          <div className="landing-copy">
            <h1 className="landing-headline">
              Verify every invoice, clause, and GSTIN against the original page.
            </h1>
            <p className="landing-sub">
              Isolated client workspaces for accounting practices. Process digital PDFs, registers, and
              handwritten scans in the background while keeping indexed records searchable.
            </p>
          </div>

          {/* Crisp flat sheet preview illustrating real app behavior */}
          <div className="landing-preview" aria-hidden="true">
            <div className="preview-bar">
              <span className="mono">Patel &amp; Rao / Cedar Fulfilment</span>
              <span className="mono preview-ver">index v3</span>
            </div>

            <div className="preview-q">
              What is the claim deadline for a delayed temperature-controlled shipment?
            </div>

            <div className="preview-a">
              <div className="preview-meta mono">
                <span className="preview-hit">cache hit</span>
                <span>0 ms</span>
                <span>v3</span>
              </div>
              <p className="preview-body">
                Remedy requests must be received within <strong>14 calendar days</strong> after scheduled
                delivery. Schedule C overrides the 30-day standard deadline in Section 01.
              </p>
              <div className="preview-cite">
                <div>
                  <span className="mono muted">E1</span>
                  <span className="preview-cite-file">02_vendor_agreement_24_pages.pdf</span>
                </div>
                <span className="mono preview-cite-loc">p.13 · § 13.2</span>
              </div>
            </div>

            <div className="preview-foot">
              <div className="preview-foot-item">
                <span className="dot ok" />
                <span>187 register rows parsed</span>
              </div>
              <div className="preview-foot-item">
                <span className="dot warn" />
                <span>Total mismatch flagged</span>
              </div>
              <div className="preview-foot-item">
                <span className="dot err" />
                <span>Cross-firm 403 blocked</span>
              </div>
            </div>
          </div>

          <footer className="landing-specs mono">
            <span>PDF · PNG · JPEG</span>
            <span>/</span>
            <span>50 files per client</span>
            <span>/</span>
            <span>SHA-256 deduplicated</span>
          </footer>
        </section>

        {/* Right: Clean elevated sign-in / create-firm panel */}
        <section className="landing-right">
          <div className="landing-card">
            <div className="landing-card-head">
              <h2 className="landing-card-title">
                {mode === 'login' ? 'Sign in to your practice' : 'Create a practice'}
              </h2>
              <p className="landing-card-sub">
                {mode === 'login'
                  ? 'Enter your credentials or pick a seeded review session.'
                  : 'New signups create a separate, isolated firm tenant.'}
              </p>
            </div>

            <div className="landing-mode-switch" role="tablist">
              <button
                type="button"
                role="tab"
                aria-selected={mode === 'login'}
                className={mode === 'login' ? 'active' : ''}
                onClick={() => {
                  setMode('login');
                  setError(null);
                }}
              >
                Sign in
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={mode === 'signup'}
                className={mode === 'signup' ? 'active' : ''}
                onClick={() => {
                  setMode('signup');
                  setError(null);
                }}
              >
                Create firm
              </button>
            </div>

            {error && (
              <div className="notice err" style={{ marginBottom: 14 }}>
                {error}
              </div>
            )}

            <form onSubmit={submit} className="landing-form">
              {mode === 'signup' && (
                <>
                  <div>
                    <label className="field-label" htmlFor="auth-fullname">Full name</label>
                    <input
                      id="auth-fullname"
                      className="input landing-input"
                      required
                      placeholder="Asha Kulkarni"
                      value={fullName}
                      onChange={(e) => setFullName(e.target.value)}
                    />
                  </div>
                  <div>
                    <label className="field-label" htmlFor="auth-firmname">Firm name</label>
                    <input
                      id="auth-firmname"
                      className="input landing-input"
                      required
                      placeholder="Kulkarni Tax Advisory"
                      value={firmName}
                      onChange={(e) => setFirmName(e.target.value)}
                    />
                  </div>
                  <label className="landing-check">
                    <input type="checkbox" checked={isSolo} onChange={(e) => setIsSolo(e.target.checked)} />
                    <span>Solo practitioner (one-person firm)</span>
                  </label>
                </>
              )}

              <div>
                <label className="field-label" htmlFor="auth-email">Work email</label>
                <input
                  id="auth-email"
                  className="input landing-input"
                  type="email"
                  required
                  placeholder="name@firm.com"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                />
              </div>

              <div>
                <label className="field-label" htmlFor="auth-password">Password</label>
                <input
                  id="auth-password"
                  className="input landing-input"
                  type="password"
                  required
                  minLength={8}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                />
              </div>

              <button className="btn btn-primary landing-submit" type="submit" disabled={loading}>
                <span>{loading ? 'Signing in…' : mode === 'login' ? 'Continue to workspace' : 'Create isolated firm'}</span>
                {!loading && <ArrowRight size={15} strokeWidth={1.75} />}
              </button>
            </form>

            {mode === 'login' && (
              <div className="landing-demos">
                <div className="landing-demos-label">
                  <span>Review sessions</span>
                  <span className="mono">password prefilled</span>
                </div>
                <div className="landing-demo-list">
                  {DEMO_ACCOUNTS.map((d) => {
                    const selected = email.toLowerCase() === d.email.toLowerCase();
                    return (
                      <button
                        key={d.email}
                        type="button"
                        className={`landing-demo-item ${selected ? 'selected' : ''}`}
                        onClick={() => fillDemo(d.email)}
                      >
                        <div className="landing-demo-main">
                          <span className="landing-demo-name">{d.name}</span>
                          <span className="landing-demo-role">{d.role}</span>
                        </div>
                        <span className="landing-demo-firm">{d.firm}</span>
                      </button>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        </section>
      </div>

      <div className="landing-author">
        <span>Built by <strong>Hardik Khatri</strong></span>
        <span className="subtle">·</span>
        <a href="mailto:hardik.124294@stu.upes.ac.in">hardik.124294@stu.upes.ac.in</a>
      </div>
    </div>
  );
};
