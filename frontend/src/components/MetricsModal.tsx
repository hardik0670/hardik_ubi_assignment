import React, { useEffect, useState } from 'react';
import { X } from 'lucide-react';
import { api } from '../api';
import type { MetricsData } from '../types';

interface Props {
  onClose: () => void;
}

export const MetricsModal: React.FC<Props> = ({ onClose }) => {
  const [data, setData] = useState<MetricsData | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = () => {
    api
      .metrics()
      .then(setData)
      .catch((e) => setError(e instanceof Error ? e.message : 'Failed to load status'));
  };

  useEffect(() => {
    load();
  }, []);

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-box" onClick={(e) => e.stopPropagation()}>
        <div className="drawer-header" style={{ height: 46 }}>
          <span style={{ fontWeight: 600, fontSize: 13.5 }}>Queue & cache status</span>
          <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
            <button type="button" className="btn btn-sm" onClick={load}>Refresh</button>
            <button type="button" className="btn-icon" onClick={onClose} aria-label="Close">
              <X size={16} />
            </button>
          </div>
        </div>
        <div style={{ padding: '16px 20px' }}>
          {error && <div className="notice err">{error}</div>}
          {!data && !error && <div className="subtle">Loading…</div>}
          {data && (
            <table className="kv-table num">
              <tbody>
                <tr><td>Queue (queued / processing / ready / failed)</td><td>{data.jobs.queued} / {data.jobs.processing} / {data.jobs.ready} / {data.jobs.failed}</td></tr>
                <tr><td>Avg extraction / indexing latency</td><td>{data.avg_extraction_ms} ms / {data.avg_indexing_ms} ms</td></tr>
                <tr><td>Cache hit rate</td><td>{(data.cache.hit_rate * 100).toFixed(1)}% ({data.cache.hits} hits, {data.cache.misses} misses)</td></tr>
                <tr><td>Cache entries (DB / L1)</td><td>{data.cache.active_db_entries} / {data.cache.l1_size} (TTL {data.cache.ttl_seconds}s)</td></tr>
                <tr><td>Vision / LLM model</td><td className="mono">{data.providers.gemini_model}</td></tr>
                <tr><td>Embedding model</td><td className="mono">{data.providers.embedding_model}</td></tr>
                <tr><td>Tesseract OCR fallback</td><td>{data.providers.tesseract_available ? 'Installed' : 'Not installed'}</td></tr>
                <tr><td>Provider circuit breaker</td><td>{data.circuit_breaker.status}</td></tr>
                <tr><td>Max active jobs per firm</td><td>{data.limits.max_active_jobs_per_firm}</td></tr>
                <tr><td>Workspace limits</td><td>{data.limits.max_files_per_client} files · {data.limits.max_file_size_mb} MB · {data.limits.max_pages_per_document} pages</td></tr>
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
};
