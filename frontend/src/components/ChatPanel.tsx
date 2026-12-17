import React, { useEffect, useRef, useState } from 'react';
import { api } from '../api';
import type { ChatMessage, ChatSession, Citation, ClientWorkspace, DocumentItem } from '../types';

interface Props {
  client: ClientWorkspace;
  documents: DocumentItem[];
  onOpenEvidence: (docId: string, page: number, bbox: number[] | null) => void;
}

const EXAMPLE_QUESTIONS = [
  'Who supplied our steel, who manufactured it, and what GSTIN is listed?',
  'What is the claim deadline for a delayed temperature-controlled shipment?',
  'Who supplied our steel stock, timber and safety shoes?',
  'What is the CEO personal mobile number listed in these documents?',
];

export const ChatPanel: React.FC<Props> = ({ client, documents, onOpenEvidence }) => {
  const readyDocs = documents.filter((d) => d.status === 'ready');
  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [docScope, setDocScope] = useState('');
  const [question, setQuestion] = useState('');
  const [asking, setAsking] = useState(false);
  const [bypassNext, setBypassNext] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const endRef = useRef<HTMLDivElement>(null);

  // Strictly reset chat state on client switch
  useEffect(() => {
    let cancelled = false;
    setSessions([]);
    setActiveSessionId(null);
    setMessages([]);
    setDocScope('');
    setQuestion('');
    setError(null);

    api
      .listChatSessions(client.id)
      .then((list) => {
        if (cancelled) return;
        setSessions(list);
        if (list.length > 0) setActiveSessionId(list[0].id);
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof Error ? err.message : 'Failed to load sessions');
      });

    return () => {
      cancelled = true;
    };
  }, [client.id]);

  useEffect(() => {
    if (!activeSessionId) {
      setMessages([]);
      return;
    }
    let cancelled = false;
    api
      .listMessages(client.id, activeSessionId)
      .then((msgs) => {
        if (!cancelled) setMessages(msgs);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [client.id, activeSessionId]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages.length, asking]);

  const startNewSession = async () => {
    setError(null);
    try {
      const s = await api.createChatSession(client.id, 'New thread', docScope || null);
      setSessions((prev) => [s, ...prev]);
      setActiveSessionId(s.id);
      setMessages([]);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not create thread');
    }
  };

  const sendQuestion = async (rawQ?: string) => {
    const text = (rawQ ?? question).trim();
    if (!text || asking) return;
    setError(null);
    setAsking(true);

    try {
      let sid = activeSessionId;
      if (!sid) {
        const s = await api.createChatSession(client.id, text.slice(0, 60), null);
        setSessions((prev) => [s, ...prev]);
        setActiveSessionId(s.id);
        sid = s.id;
      }

      setMessages((prev) => [
        ...prev,
        {
          id: `temp-${Date.now()}`,
          session_id: sid!,
          role: 'user',
          content: text,
          citations: [],
          conflicts: [],
          not_found: false,
          cache_status: null,
          cache_key: null,
          model_id: null,
          latency_ms: null,
          index_version: client.index_version,
          created_at: new Date().toISOString(),
        },
      ]);
      if (rawQ === undefined) setQuestion('');

      const bypass = bypassNext;
      setBypassNext(false);
      const reply = await api.askChat(client.id, sid, text, docScope || null, bypass);
      setMessages((prev) => [...prev, reply]);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Query failed');
    } finally {
      setAsking(false);
    }
  };

  const renderText = (text: string) =>
    text.split('\n').map((line, i) => {
      const parts = line.split(/(\*\*[^*]+\*\*)/g);
      return (
        <div key={i} style={{ marginBottom: line.trim() === '' ? 7 : 3, lineHeight: 1.55 }}>
          {parts.map((part, j) =>
            part.startsWith('**') && part.endsWith('**') ? (
              <strong key={j}>{part.slice(2, -2)}</strong>
            ) : (
              <span key={j}>{part}</span>
            ),
          )}
        </div>
      );
    });

  const renderCitation = (c: Citation, idx: number) => (
    <div
      key={`${c.chunk_id}-${idx}`}
      className="citation-row"
      onClick={() => onOpenEvidence(c.document_id, c.page_number, c.bbox)}
    >
      <div style={{ minWidth: 0 }}>
        <div style={{ fontSize: 12.5, display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'baseline' }}>
          <span className="mono subtle">E{idx + 1}</span>
          <strong>{c.filename}</strong>
          <span className="muted num">p.{c.page_number}</span>
          {c.parent_section && <span className="subtle">{c.parent_section}</span>}
        </div>
        <div className="muted" style={{ fontSize: 12.5, marginTop: 3, lineHeight: 1.45 }}>
          {c.snippet.slice(0, 260)}{c.snippet.length > 260 ? '…' : ''}
        </div>
        <div className="mono subtle" style={{ fontSize: 10.5, marginTop: 3 }}>
          score {c.score}
          {c.bm25_rank != null ? ` · bm25 #${c.bm25_rank}` : ''}
          {c.vector_rank != null ? ` · vec #${c.vector_rank}` : ''}
        </div>
      </div>
      <span style={{ fontSize: 12, color: 'var(--link)', whiteSpace: 'nowrap', flexShrink: 0, paddingTop: 2 }}>
        Open
      </span>
    </div>
  );

  return (
    <div className="chat-shell">
      <div className="chat-toolbar">
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <select
            className="select"
            style={{ width: 240, height: 30, fontSize: 12.5 }}
            value={docScope}
            onChange={(e) => setDocScope(e.target.value)}
            aria-label="Document scope"
          >
            <option value="">All ready documents ({readyDocs.length})</option>
            {readyDocs.map((d) => (
              <option key={d.id} value={d.id}>
                {d.original_filename}
              </option>
            ))}
          </select>

          {sessions.length > 0 && (
            <select
              className="select"
              style={{ width: 200, height: 30, fontSize: 12.5 }}
              value={activeSessionId || ''}
              onChange={(e) => setActiveSessionId(e.target.value)}
              aria-label="Conversation history"
            >
              {sessions.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.title}
                </option>
              ))}
            </select>
          )}
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
          <span className="mono subtle">index v{client.index_version}</span>
          <button type="button" className="btn btn-sm" onClick={startNewSession}>
            New thread
          </button>
        </div>
      </div>

      <div className="chat-scroll">
        <div className="chat-column">
          {messages.length === 0 && (
            <div style={{ paddingTop: 28 }}>
              <div style={{ fontSize: 15, fontWeight: 600, marginBottom: 4 }}>{client.name}</div>
              <div className="muted" style={{ fontSize: 13, marginBottom: 18 }}>
                Searches only ready documents in this client workspace. Returns exact passages and source pages, or states when not found.
              </div>
              <div style={{ borderTop: '1px solid var(--border)' }}>
                {EXAMPLE_QUESTIONS.map((q) => (
                  <button key={q} type="button" className="prompt-row" onClick={() => sendQuestion(q)}>
                    <span>{q}</span>
                    <span className="subtle" style={{ fontSize: 12 }}>Ask</span>
                  </button>
                ))}
              </div>
            </div>
          )}

          {messages.map((m) =>
            m.role === 'user' ? (
              <div key={m.id} className="chat-q">
                {m.content}
              </div>
            ) : (
              <div key={m.id} className="chat-a">
                <div className="chat-meta mono">
                  <span style={{ color: m.cache_status === 'HIT' ? 'var(--ok)' : 'var(--ink-subtle)' }}>
                    {m.cache_status === 'HIT' ? 'cache hit' : m.cache_status === 'BYPASS' ? 'bypassed' : 'cache miss'}
                  </span>
                  {m.not_found && <span style={{ color: 'var(--warn)' }}>not found</span>}
                  {m.index_version != null && <span>v{m.index_version}</span>}
                  {m.latency_ms != null && <span>{m.latency_ms} ms</span>}
                  {m.cache_key && <span title={m.model_id || ''}>{m.cache_key.slice(0, 10)}</span>}
                </div>

                <div style={{ fontSize: 13.5 }}>{renderText(m.content)}</div>

                {m.conflicts && m.conflicts.length > 0 && (
                  <div style={{ display: 'grid', gap: 8, marginTop: 12 }}>
                    {m.conflicts.map((cf, i) => (
                      <div key={i} className="notice warn">
                        <strong>Conflict — {cf.topic}:</strong> {cf.description}
                        {cf.sources.map((s, si) => (
                          <div key={si} style={{ marginTop: 3, fontSize: 12 }}>
                            {s.filename || 'Source'}{s.page_number ? ` p.${s.page_number}` : ''}: {s.summary}
                          </div>
                        ))}
                      </div>
                    ))}
                  </div>
                )}

                {m.citations && m.citations.length > 0 && (
                  <div className="citation-list">
                    {m.citations.map((c, idx) => renderCitation(c, idx))}
                  </div>
                )}
              </div>
            ),
          )}

          {asking && <div className="subtle">Searching indexed documents…</div>}
          <div ref={endRef} />
        </div>
      </div>

      <div className="chat-composer">
        <div className="chat-composer-inner">
          {error && <div className="notice err">{error}</div>}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              sendQuestion();
            }}
            style={{ display: 'flex', gap: 8, alignItems: 'center' }}
          >
            <input
              className="input"
              placeholder={`Ask about ${docScope ? 'selected document' : `${readyDocs.length} ready document(s)`}…`}
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              disabled={asking}
            />
            <button
              type="button"
              className="btn"
              onClick={() => setBypassNext((b) => !b)}
              title="Skip cache on next query"
              style={bypassNext ? { borderColor: 'var(--warn-dot)', color: 'var(--warn)' } : undefined}
            >
              {bypassNext ? 'Bypassing' : 'Bypass cache'}
            </button>
            <button type="submit" className="btn btn-primary" disabled={asking || !question.trim()}>
              Ask
            </button>
          </form>
        </div>
      </div>
    </div>
  );
};
