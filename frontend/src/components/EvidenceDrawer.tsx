import React, { useEffect, useState } from 'react';
import { ChevronLeft, ChevronRight, X } from 'lucide-react';
import { api } from '../api';
import type { DocumentExtraction } from '../types';

interface Props {
  clientId: string;
  documentId: string;
  initialPage?: number;
  initialBbox?: number[] | null;
  onClose: () => void;
}

type InspectorTab = 'invoice' | 'rows' | 'flags' | 'transcription';

export const EvidenceDrawer: React.FC<Props> = ({
  clientId,
  documentId,
  initialPage = 1,
  initialBbox = null,
  onClose,
}) => {
  const [data, setData] = useState<DocumentExtraction | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [page, setPage] = useState(initialPage);
  const [highlightBbox, setHighlightBbox] = useState<number[] | null>(initialBbox);
  const [highlightLabel, setHighlightLabel] = useState<string | null>(initialBbox ? 'Cited passage' : null);
  const [tab, setTab] = useState<InspectorTab>('invoice');
  const [rowSearch, setRowSearch] = useState('');

  useEffect(() => {
    setLoading(true);
    setError(null);
    api
      .getExtraction(clientId, documentId)
      .then((res) => {
        setData(res);
        setPage(Math.max(1, Math.min(res.document.page_count || 1, initialPage)));
        if (!res.structured_invoice && res.rows.length > 0) {
          setTab('rows');
        } else if (!res.structured_invoice && res.rows.length === 0) {
          setTab('transcription');
        }
      })
      .catch((err) => setError(err instanceof Error ? err.message : 'Failed to load extraction'))
      .finally(() => setLoading(false));
  }, [clientId, documentId, initialPage]);

  const jumpTo = (pg: number, bbox: number[] | null, label: string) => {
    setPage(pg);
    setHighlightBbox(bbox);
    setHighlightLabel(label);
  };

  const activePageMeta = data?.pages.find((p) => p.page_number === page);
  const totalPages = data?.document.page_count || 1;
  const pageFlags = data?.flags.filter((f) => f.page_number === page && f.bbox) || [];

  const filteredRows = (data?.rows || []).filter((r) => {
    if (!rowSearch.trim()) return true;
    const q = rowSearch.toLowerCase();
    return (
      (r.description || '').toLowerCase().includes(q) ||
      (r.section_name || '').toLowerCase().includes(q) ||
      (r.row_kind || '').toLowerCase().includes(q) ||
      JSON.stringify(r.raw_cells || {}).toLowerCase().includes(q)
    );
  });

  const renderNullable = (v: number | string | null | undefined) => {
    if (v === null || v === undefined || v === '') {
      return <span className="subtle" style={{ fontStyle: 'italic' }}>null</span>;
    }
    return <span className="num">{String(v)}</span>;
  };

  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <div className="drawer-panel" onClick={(e) => e.stopPropagation()}>
        <div className="drawer-header">
          <div style={{ display: 'flex', alignItems: 'baseline', gap: 10, minWidth: 0 }}>
            <span style={{ fontWeight: 600, fontSize: 14, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              {data?.document.original_filename || 'Loading…'}
            </span>
            {data && (
              <span className="mono subtle" style={{ whiteSpace: 'nowrap' }}>
                {data.document.doc_type} · {data.document.extraction_engine || '—'} · {data.document.id.slice(0, 8)}
                {activePageMeta?.rotation_applied ? ` · rotated ${activePageMeta.rotation_applied}°` : ''}
              </span>
            )}
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            {data && (
              <a className="btn btn-sm" href={api.exportJsonUrl(clientId, documentId)} target="_blank" rel="noreferrer">
                Export JSON
              </a>
            )}
            <button type="button" className="btn-icon" onClick={onClose} aria-label="Close">
              <X size={18} />
            </button>
          </div>
        </div>

        {loading && <div className="subtle" style={{ padding: 36 }}>Loading extraction…</div>}
        {error && (
          <div style={{ padding: 20 }}>
            <div className="notice err">{error}</div>
          </div>
        )}

        {data && !loading && (
          <div className="drawer-split">
            {/* Source Page Viewer */}
            <div className="viewer-pane">
              <div className="viewer-bar">
                <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                  <button
                    type="button"
                    className="btn-icon"
                    disabled={page <= 1}
                    onClick={() => {
                      setPage((p) => Math.max(1, p - 1));
                      setHighlightBbox(null);
                      setHighlightLabel(null);
                    }}
                  >
                    <ChevronLeft size={15} />
                  </button>
                  <span className="num">
                    Page <strong>{page}</strong> of {totalPages}
                  </span>
                  <button
                    type="button"
                    className="btn-icon"
                    disabled={page >= totalPages}
                    onClick={() => {
                      setPage((p) => Math.min(totalPages, p + 1));
                      setHighlightBbox(null);
                      setHighlightLabel(null);
                    }}
                  >
                    <ChevronRight size={15} />
                  </button>
                </div>
                {highlightLabel && <span className="muted" style={{ fontSize: 11.5 }}>{highlightLabel}</span>}
              </div>

              <div className="viewer-scroll">
                <div className="page-stage">
                  <img src={api.pageImageUrl(clientId, documentId, page)} alt={`Page ${page}`} />
                  <svg className="bbox-overlay" viewBox="0 0 1 1" preserveAspectRatio="none">
                    {pageFlags.map((fl) =>
                      fl.bbox ? (
                        <rect
                          key={fl.id}
                          x={fl.bbox[0]}
                          y={fl.bbox[1]}
                          width={Math.max(0.01, fl.bbox[2] - fl.bbox[0])}
                          height={Math.max(0.01, fl.bbox[3] - fl.bbox[1])}
                          fill={fl.severity === 'critical' ? 'rgba(185,28,28,0.12)' : 'rgba(180,83,9,0.12)'}
                          stroke={fl.severity === 'critical' ? '#b91c1c' : '#b45309'}
                          strokeWidth="0.003"
                          strokeDasharray="0.008,0.005"
                        />
                      ) : null,
                    )}
                    {highlightBbox && highlightBbox.length === 4 && (
                      <rect
                        x={highlightBbox[0]}
                        y={highlightBbox[1]}
                        width={Math.max(0.012, highlightBbox[2] - highlightBbox[0])}
                        height={Math.max(0.012, highlightBbox[3] - highlightBbox[1])}
                        fill="rgba(29, 78, 216, 0.14)"
                        stroke="#1d4ed8"
                        strokeWidth="0.004"
                      />
                    )}
                  </svg>
                </div>
              </div>

              {highlightBbox && (
                <div
                  style={{
                    padding: '8px 14px',
                    background: 'var(--rail)',
                    borderTop: '1px solid var(--border)',
                    display: 'flex',
                    alignItems: 'center',
                    gap: 10,
                  }}
                >
                  <span className="subtle" style={{ fontSize: 11.5 }}>Crop</span>
                  <img
                    src={api.cropImageUrl(clientId, documentId, page, highlightBbox)}
                    alt="Source crop"
                    style={{ maxHeight: 44, border: '1px solid var(--border-strong)', background: '#fff' }}
                  />
                </div>
              )}
            </div>

            {/* Structured Inspector */}
            <div className="inspector-pane">
              <div className="inspector-tabs">
                <button type="button" className={`tab-link ${tab === 'invoice' ? 'active' : ''}`} onClick={() => setTab('invoice')}>
                  Fields
                </button>
                <button type="button" className={`tab-link ${tab === 'rows' ? 'active' : ''}`} onClick={() => setTab('rows')}>
                  Rows ({data.rows.length})
                </button>
                <button type="button" className={`tab-link ${tab === 'flags' ? 'active' : ''}`} onClick={() => setTab('flags')}>
                  Flags ({data.flags.length})
                </button>
                <button type="button" className={`tab-link ${tab === 'transcription' ? 'active' : ''}`} onClick={() => setTab('transcription')}>
                  Text
                </button>
              </div>

              <div className="inspector-scroll">
                {tab === 'invoice' && (
                  <div style={{ display: 'grid', gap: 20 }}>
                    {data.structured_invoice?.reconciliation?.reconciliation_mismatch && (
                      <div className="notice err">
                        <strong>Total mismatch:</strong> Displayed total ({String(data.structured_invoice.reconciliation.displayed_total ?? 'null')}) differs from row sum ({String(data.structured_invoice.reconciliation.computed_line_sum ?? 'null')}) by{' '}
                        <span className="mono">{String(data.structured_invoice.reconciliation.reconciliation_delta)}</span>. Values preserved verbatim.
                      </div>
                    )}

                    {data.fields.length === 0 ? (
                      <div className="subtle">No key-value fields extracted for this document. See Rows or Text.</div>
                    ) : (
                      <table className="ledger">
                        <thead>
                          <tr>
                            <th>Field</th>
                            <th>Value</th>
                            <th style={{ textAlign: 'right' }}>Page</th>
                          </tr>
                        </thead>
                        <tbody>
                          {data.fields.map((f) => (
                            <tr
                              key={f.id}
                              className="clickable"
                              onClick={() => jumpTo(f.page_number, f.bbox, f.field_name)}
                            >
                              <td>
                                <span style={{ fontWeight: 500 }}>{f.field_name}</span>
                                <span className="subtle" style={{ fontSize: 11.5, marginLeft: 6 }}>{f.field_group}</span>
                              </td>
                              <td>{f.field_value !== null ? f.field_value : renderNullable(null)}</td>
                              <td className="num muted" style={{ textAlign: 'right' }}>{f.page_number}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    )}

                    {data.structured_invoice && data.structured_invoice.line_items.length > 0 && (
                      <div>
                        <div className="section-heading">Line items</div>
                        <div className="table-wrap">
                          <table className="ledger">
                            <thead>
                              <tr>
                                <th>Description</th>
                                <th style={{ textAlign: 'right' }}>Qty</th>
                                <th style={{ textAlign: 'right' }}>Rate</th>
                                <th style={{ textAlign: 'right' }}>Amount</th>
                                <th style={{ textAlign: 'right' }}>Pg</th>
                              </tr>
                            </thead>
                            <tbody>
                              {data.structured_invoice.line_items.map((li, i) => (
                                <tr
                                  key={i}
                                  className="clickable"
                                  onClick={() => jumpTo(li.page_number, li.bbox, `Line ${i + 1}`)}
                                >
                                  <td>
                                    {li.description || renderNullable(null)}
                                    {li.is_handwritten && <span className="tag" style={{ marginLeft: 6 }}>handwritten</span>}
                                    {li.is_ambiguous && <span className="tag warn" style={{ marginLeft: 6 }}>ambiguous</span>}
                                  </td>
                                  <td style={{ textAlign: 'right' }}>{renderNullable(li.quantity)}</td>
                                  <td style={{ textAlign: 'right' }}>{renderNullable(li.unit_price)}</td>
                                  <td style={{ textAlign: 'right' }}>{renderNullable(li.amount)}</td>
                                  <td className="num muted" style={{ textAlign: 'right' }}>{li.page_number}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      </div>
                    )}
                  </div>
                )}

                {tab === 'rows' && (
                  <div style={{ display: 'grid', gap: 12 }}>
                    <input
                      className="input"
                      placeholder="Filter rows…"
                      value={rowSearch}
                      onChange={(e) => setRowSearch(e.target.value)}
                      style={{ height: 32 }}
                    />
                    <div className="subtle" style={{ fontSize: 12 }}>
                      Showing {Math.min(filteredRows.length, 250)} of {filteredRows.length} rows
                    </div>
                    <div className="table-wrap">
                      <table className="ledger">
                        <thead>
                          <tr>
                            <th>Pg</th>
                            <th>Section</th>
                            <th>Cells</th>
                          </tr>
                        </thead>
                        <tbody>
                          {filteredRows.slice(0, 250).map((r) => (
                            <tr
                              key={r.id}
                              className="clickable"
                              onClick={() => jumpTo(r.page_number, r.bbox, `Row ${r.row_index + 1}`)}
                            >
                              <td className="num muted">{r.page_number}</td>
                              <td style={{ whiteSpace: 'nowrap' }}>
                                <div style={{ fontWeight: 500, fontSize: 12 }}>{r.section_name || 'Table'}</div>
                                <div className="subtle" style={{ fontSize: 11 }}>{r.row_kind}</div>
                              </td>
                              <td style={{ fontSize: 12, lineHeight: 1.5 }}>
                                {Object.entries(r.raw_cells || {})
                                  .filter(([, v]) => v !== null && String(v).trim() !== '')
                                  .map(([k, v]) => (
                                    <span key={k} style={{ marginRight: 10, display: 'inline-block' }}>
                                      <span className="subtle">{k}:</span> {String(v)}
                                    </span>
                                  ))}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}

                {tab === 'flags' && (
                  <div style={{ display: 'grid', gap: 8 }}>
                    {data.flags.length === 0 ? (
                      <div className="subtle">No warnings or ambiguous regions flagged.</div>
                    ) : (
                      data.flags.map((fl) => (
                        <div
                          key={fl.id}
                          className={`notice ${fl.severity === 'critical' ? 'err' : fl.severity === 'warning' ? 'warn' : ''}`}
                          style={{ cursor: 'pointer' }}
                          onClick={() => jumpTo(fl.page_number, fl.bbox, fl.flag_type)}
                        >
                          <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 2 }}>
                            <strong style={{ textTransform: 'capitalize' }}>{fl.flag_type.replace(/_/g, ' ')}</strong>
                            <span className="num subtle">p.{fl.page_number}</span>
                          </div>
                          <div>{fl.message}</div>
                          {(fl.expected_value || fl.observed_value) && (
                            <div className="mono" style={{ marginTop: 3 }}>
                              {fl.expected_value ? `expected=${fl.expected_value} ` : ''}
                              {fl.observed_value ? `observed=${fl.observed_value}` : ''}
                            </div>
                          )}
                        </div>
                      ))
                    )}
                  </div>
                )}

                {tab === 'transcription' && (
                  <div style={{ display: 'grid', gap: 10 }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12 }}>
                      <span style={{ fontWeight: 600 }}>Page {page}</span>
                      <span className="mono subtle">{activePageMeta?.extraction_method || '—'}</span>
                    </div>
                    {activePageMeta?.confidence_note && (
                      <div className="notice">{activePageMeta.confidence_note}</div>
                    )}
                    <pre
                      className="mono"
                      style={{
                        whiteSpace: 'pre-wrap',
                        background: 'var(--bg)',
                        border: '1px solid var(--border)',
                        borderRadius: 4,
                        padding: 12,
                        margin: 0,
                        lineHeight: 1.55,
                      }}
                    >
                      {activePageMeta?.transcription_text || '(No text extracted on this page.)'}
                    </pre>
                  </div>
                )}
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
