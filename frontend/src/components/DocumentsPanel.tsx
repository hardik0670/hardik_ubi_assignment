import React, { useRef, useState } from 'react';
import { api } from '../api';
import type { ClientWorkspace, DocumentItem, UploadResultItem } from '../types';

interface Props {
  client: ClientWorkspace;
  documents: DocumentItem[];
  canDelete: boolean;
  onRefresh: () => Promise<void>;
  onInspect: (docId: string, page?: number, bbox?: number[] | null) => void;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export const DocumentsPanel: React.FC<Props> = ({ client, documents, canDelete, onRefresh, onInspect }) => {
  const fileRef = useRef<HTMLInputElement>(null);
  const [dragOver, setDragOver] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [simulateFailures, setSimulateFailures] = useState(false);
  const [batchResults, setBatchResults] = useState<UploadResultItem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [copiedLink, setCopiedLink] = useState(false);

  const handleFiles = async (fileList: FileList | null) => {
    if (!fileList || fileList.length === 0) return;
    setError(null);
    setUploading(true);
    try {
      const res = await api.uploadDocuments(client.id, Array.from(fileList), simulateFailures ? 1 : 0);
      setBatchResults(res.results);
      setSimulateFailures(false);
      await onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Upload failed');
    } finally {
      setUploading(false);
      if (fileRef.current) fileRef.current.value = '';
    }
  };

  const handleRetry = async (docId: string) => {
    setError(null);
    try {
      await api.retryDocument(client.id, docId, 0);
      await onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Retry failed');
    }
  };

  const handleDelete = async (docId: string, filename: string) => {
    if (!window.confirm(`Delete "${filename}" from ${client.name}? Cached answers will be invalidated.`)) return;
    try {
      await api.deleteDocument(client.id, docId);
      await onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Delete failed');
    }
  };

  const copyLink = () => {
    navigator.clipboard.writeText(`${window.location.origin}/#/clients/${client.id}`).catch(() => {});
    setCopiedLink(true);
    setTimeout(() => setCopiedLink(false), 1600);
  };

  const renderStatus = (doc: DocumentItem) => {
    if (doc.status === 'ready') {
      return <span className="status-inline ok"><span className="dot ok" />Ready</span>;
    }
    if (doc.status === 'failed') {
      return (
        <span className="status-inline err" title={doc.error_message || ''}>
          <span className="dot err" />
          Failed{doc.failure_stage ? ` · ${doc.failure_stage}` : ''}
        </span>
      );
    }
    if (doc.status === 'processing') {
      return (
        <span className="status-inline warn">
          <span className="dot warn" />
          Processing{doc.job_stage ? ` · ${doc.job_stage}` : ''}
        </span>
      );
    }
    return <span className="status-inline idle"><span className="dot idle" />Queued</span>;
  };

  return (
    <div className="page-container">
      {/* Flat inline summary strip */}
      <div className="summary-strip">
        <div className="summary-stats num">
          <span><strong>{client.document_count}</strong> / 50 files</span>
          <span><strong>{client.ready_count}</strong> ready</span>
          <span><strong>{client.processing_count}</strong> processing</span>
          <span><strong>{client.failed_count}</strong> failed</span>
          <span className="mono subtle">index v{client.index_version}</span>
        </div>
        <div style={{ display: 'flex', gap: 8 }}>
          <button type="button" className="btn btn-sm" onClick={copyLink}>
            {copiedLink ? 'Link copied' : 'Copy link'}
          </button>
          <button type="button" className="btn btn-sm" onClick={() => onRefresh()}>
            Refresh
          </button>
        </div>
      </div>

      {/* Compact single-row upload bar */}
      <div
        className={`upload-bar ${dragOver ? 'dragover' : ''}`}
        onDragOver={(e) => {
          e.preventDefault();
          setDragOver(true);
        }}
        onDragLeave={() => setDragOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragOver(false);
          handleFiles(e.dataTransfer.files);
        }}
      >
        <input
          ref={fileRef}
          type="file"
          multiple
          accept=".pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg"
          style={{ display: 'none' }}
          onChange={(e) => handleFiles(e.target.files)}
        />
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
          <button type="button" className="btn btn-primary btn-sm" disabled={uploading} onClick={() => fileRef.current?.click()}>
            {uploading ? 'Uploading…' : 'Upload files'}
          </button>
          <span className="muted" style={{ fontSize: 12.5 }}>
            Drop PDF, PNG, or JPEG here (max 20 MB, 60 pages). Deduplicated by SHA-256.
          </span>
        </div>
        <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12, color: 'var(--ink-muted)', cursor: 'pointer' }}>
          <input type="checkbox" checked={simulateFailures} onChange={(e) => setSimulateFailures(e.target.checked)} />
          Simulate 1 transient failure
        </label>
      </div>

      {error && (
        <div className="notice err" style={{ marginBottom: 14 }}>
          {error}
        </div>
      )}

      {batchResults.length > 0 && (
        <div style={{ display: 'grid', gap: 6, marginBottom: 18 }}>
          {batchResults.map((r, i) => (
            <div
              key={`${r.filename}-${i}`}
              className={`notice ${!r.accepted ? 'err' : r.deduplicated ? '' : 'ok'}`}
              style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12 }}
            >
              <span>
                <strong>{r.filename}</strong> —{' '}
                {!r.accepted
                  ? `Rejected (${r.failure_stage || 'validation'}): ${r.error}`
                  : r.deduplicated
                    ? 'Duplicate content (SHA-256 match); existing document reused.'
                    : 'Queued for background extraction.'}
              </span>
              {r.job_id && <span className="mono subtle">job {r.job_id.slice(0, 8)}</span>}
            </div>
          ))}
        </div>
      )}

      {/* Documents Ledger Table */}
      <div className="table-wrap">
        {documents.length === 0 ? (
          <div style={{ padding: '48px 0', color: 'var(--ink-subtle)', fontSize: 13 }}>
            No documents in {client.name}. Upload files above to begin extraction and indexing.
          </div>
        ) : (
          <table className="ledger">
            <thead>
              <tr>
                <th>File</th>
                <th>Status</th>
                <th>Type</th>
                <th>Pipeline</th>
                <th>Pages</th>
                <th>Size</th>
                <th>Attempts</th>
                <th>Flags</th>
                <th style={{ textAlign: 'right' }}>Actions</th>
              </tr>
            </thead>
            <tbody>
              {documents.map((doc) => (
                <tr key={doc.id}>
                  <td>
                    <div style={{ fontWeight: 500, maxWidth: 300, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {doc.original_filename}
                    </div>
                    <div className="mono subtle" style={{ fontSize: 11 }}>
                      {doc.id.slice(0, 8)} · {doc.sha256_hash.slice(0, 8)}
                    </div>
                    {doc.error_message && doc.status !== 'ready' && (
                      <div style={{ color: 'var(--err)', fontSize: 11.5, marginTop: 3, maxWidth: 340 }}>
                        {doc.error_message}
                      </div>
                    )}
                  </td>
                  <td>{renderStatus(doc)}</td>
                  <td style={{ textTransform: 'capitalize', color: 'var(--ink-2)' }}>{doc.doc_type.replace('_', ' ')}</td>
                  <td className="mono subtle">{doc.extraction_engine || '—'}</td>
                  <td className="num">{doc.page_count || '—'}</td>
                  <td className="num muted">{formatBytes(doc.file_size_bytes)}</td>
                  <td className="num muted">
                    {doc.attempt_count}/{doc.max_attempts}
                    {doc.extraction_ms != null && (
                      <div style={{ fontSize: 11 }} className="subtle">{(doc.extraction_ms / 1000).toFixed(1)}s</div>
                    )}
                  </td>
                  <td>
                    {doc.warnings && doc.warnings.length > 0 ? (
                      <span className="tag warn" title={doc.warnings.join('\n')}>
                        {doc.warnings.length} warning{doc.warnings.length > 1 ? 's' : ''}
                      </span>
                    ) : (
                      <span className="subtle">—</span>
                    )}
                  </td>
                  <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                    <button
                      type="button"
                      className="btn-text"
                      style={{ color: 'var(--link)' }}
                      onClick={() => onInspect(doc.id, 1, null)}
                      disabled={doc.status === 'queued'}
                    >
                      Inspect
                    </button>
                    {(doc.status === 'failed' || doc.status === 'ready') && (
                      <button type="button" className="btn-text" onClick={() => handleRetry(doc.id)}>
                        Retry
                      </button>
                    )}
                    {canDelete && (
                      <button type="button" className="btn-text danger" onClick={() => handleDelete(doc.id, doc.original_filename)}>
                        Delete
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
};
