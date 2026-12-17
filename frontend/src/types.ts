export interface User {
  id: string;
  email: string;
  full_name: string;
}

export interface FirmMembership {
  firm_id: string;
  firm_name: string;
  firm_slug: string;
  is_solo: boolean;
  role: 'owner' | 'admin' | 'accountant' | 'client';
}

export interface AuthResponse {
  access_token: string;
  token_type: string;
  user: User;
  memberships: FirmMembership[];
}

export interface ClientWorkspace {
  id: string;
  firm_id: string;
  name: string;
  slug: string;
  description: string | null;
  index_version: number;
  access_level: string;
  document_count: number;
  ready_count: number;
  processing_count: number;
  failed_count: number;
  created_at: string;
}

export interface Member {
  user_id: string;
  email: string;
  full_name: string;
  role: string;
  assigned_client_ids: string[];
}

export interface DocumentItem {
  id: string;
  firm_id: string;
  client_id: string;
  original_filename: string;
  mime_type: string;
  file_ext: string;
  file_size_bytes: number;
  sha256_hash: string;
  page_count: number;
  status: 'queued' | 'processing' | 'ready' | 'failed';
  failure_stage: string | null;
  error_message: string | null;
  doc_type: string;
  extraction_engine: string | null;
  is_active_index: boolean;
  index_generation: number;
  summary: Record<string, unknown>;
  warnings: string[];
  job_id: string | null;
  job_stage: string | null;
  attempt_count: number;
  max_attempts: number;
  extraction_ms: number | null;
  indexing_ms: number | null;
  deduplicated: boolean;
  created_at: string;
  updated_at: string;
  indexed_at: string | null;
}

export interface UploadResultItem {
  filename: string;
  accepted: boolean;
  deduplicated: boolean;
  document_id: string | null;
  job_id: string | null;
  status: string | null;
  error: string | null;
  failure_stage: string | null;
}

export interface ExtractionField {
  id: string;
  document_id: string;
  page_number: number;
  field_group: string;
  field_name: string;
  field_value: string | null;
  value_type: string;
  bbox: number[] | null;
  text_anchor: string | null;
  confidence: number;
  source_method: string;
  is_ambiguous: boolean;
}

export interface ExtractionRow {
  id: string;
  document_id: string;
  page_number: number;
  table_index: number;
  section_name: string | null;
  row_index: number;
  row_kind: string;
  description: string | null;
  quantity: number | null;
  unit_price: number | null;
  amount: number | null;
  raw_cells: Record<string, unknown>;
  bbox: number[] | null;
  text_anchor: string | null;
  is_handwritten: boolean;
  is_ambiguous: boolean;
}

export interface ExtractionFlag {
  id: string;
  document_id: string;
  page_number: number;
  flag_type: string;
  severity: 'info' | 'warning' | 'critical';
  message: string;
  expected_value: string | null;
  observed_value: string | null;
  bbox: number[] | null;
  text_anchor: string | null;
}

export interface PageTranscription {
  page_number: number;
  width: number;
  height: number;
  rotation_applied: number;
  is_scanned: boolean;
  has_handwriting: boolean;
  extraction_method: string;
  transcription_text: string;
  confidence_note: string | null;
}

export interface StructuredInvoiceField {
  value: string | null;
  page_number: number | null;
  bbox: number[] | null;
  text_anchor: string | null;
}

export interface DocumentExtraction {
  document: DocumentItem;
  pages: PageTranscription[];
  fields: ExtractionField[];
  rows: ExtractionRow[];
  flags: ExtractionFlag[];
  structured_invoice: {
    document_id: string;
    vendor: StructuredInvoiceField;
    invoice_number: StructuredInvoiceField;
    original_invoice_reference: StructuredInvoiceField;
    date: StructuredInvoiceField;
    currency: StructuredInvoiceField;
    bill_to: StructuredInvoiceField;
    seller: StructuredInvoiceField;
    manufacturer: StructuredInvoiceField;
    gst_registrant: StructuredInvoiceField;
    displayed_total: StructuredInvoiceField;
    subtotal: StructuredInvoiceField;
    tax_total: StructuredInvoiceField;
    line_items: Array<{
      description: string | null;
      quantity: number | null;
      unit_price: number | null;
      amount: number | null;
      page_number: number;
      bbox: number[] | null;
      text_anchor: string | null;
      is_handwritten: boolean;
      is_ambiguous: boolean;
    }>;
    reconciliation: {
      computed_line_sum?: number | null;
      subtotal?: number | null;
      tax_total?: number | null;
      displayed_total?: number | null;
      reconciliation_mismatch?: boolean;
      reconciliation_delta?: number | null;
      line_item_count?: number;
    };
  } | null;
}

export interface Citation {
  chunk_id: string;
  document_id: string;
  filename: string;
  page_number: number;
  page_end: number;
  parent_section: string | null;
  section_path: string | null;
  chunk_type: string;
  snippet: string;
  surrounding_context: string | null;
  bbox: number[] | null;
  text_anchor: string | null;
  score: number;
  bm25_rank: number | null;
  vector_rank: number | null;
}

export interface ConflictItem {
  topic: string;
  description: string;
  sources: Array<{
    document_id?: string;
    filename?: string;
    page_number?: number;
    parent_section?: string | null;
    summary: string;
  }>;
}

export interface ChatSession {
  id: string;
  firm_id: string;
  client_id: string;
  title: string;
  doc_scope_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface ChatMessage {
  id: string;
  session_id: string;
  role: 'user' | 'assistant';
  content: string;
  citations: Citation[];
  conflicts: ConflictItem[];
  not_found: boolean;
  cache_status: 'HIT' | 'MISS' | 'BYPASS' | null;
  cache_key: string | null;
  model_id: string | null;
  latency_ms: number | null;
  index_version: number | null;
  created_at: string;
}

export interface AuditEntry {
  id: string;
  client_id: string | null;
  user_id: string | null;
  action: string;
  resource_type: string;
  resource_id: string | null;
  outcome: 'allowed' | 'denied';
  detail: string | null;
  created_at: string;
}

export interface MetricsData {
  jobs: { queued: number; processing: number; ready: number; failed: number };
  avg_extraction_ms: number;
  avg_indexing_ms: number;
  cache: {
    hits: number;
    misses: number;
    bypasses: number;
    hit_rate: number;
    active_db_entries: number;
    l1_size: number;
    ttl_seconds: number;
    max_entries: number;
  };
  circuit_breaker: {
    status: string;
    consecutive_failures: number;
    threshold: number;
    cooldown_remaining_seconds: number;
  };
  limits: Record<string, number>;
  providers: {
    gemini_model: string;
    embedding_model: string;
    tesseract_available: boolean;
  };
}
