from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


# -------- Auth --------
class SignupRequest(BaseModel):
    full_name: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=8, max_length=128)
    firm_name: str = Field(min_length=1, max_length=200)
    is_solo: bool = False


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=128)


class UserOut(BaseModel):
    id: str
    email: str
    full_name: str


class FirmMembershipOut(BaseModel):
    firm_id: str
    firm_name: str
    firm_slug: str
    is_solo: bool
    role: str


class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut
    memberships: List[FirmMembershipOut]


class MeResponse(BaseModel):
    user: UserOut
    memberships: List[FirmMembershipOut]


# -------- Firms & Clients --------
class CreateClientRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: Optional[str] = None


class ClientWorkspaceOut(BaseModel):
    id: str
    firm_id: str
    name: str
    slug: str
    description: Optional[str]
    index_version: int
    access_level: str
    document_count: int = 0
    ready_count: int = 0
    processing_count: int = 0
    failed_count: int = 0
    created_at: datetime


class InviteMemberRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    full_name: str = Field(min_length=1, max_length=200)
    password: Optional[str] = Field(default=None, min_length=8, max_length=128)
    role: str = Field(pattern="^(admin|accountant|client)$")


class MemberOut(BaseModel):
    user_id: str
    email: str
    full_name: str
    role: str
    assigned_client_ids: List[str] = []


class GrantClientAccessRequest(BaseModel):
    user_id: str
    access_level: str = Field(default="collaborate", pattern="^(manage|collaborate|client_upload_chat)$")


# -------- Documents & Extraction --------
class DocumentOut(BaseModel):
    id: str
    firm_id: str
    client_id: str
    original_filename: str
    mime_type: str
    file_ext: str
    file_size_bytes: int
    sha256_hash: str
    page_count: int
    status: str
    failure_stage: Optional[str]
    error_message: Optional[str]
    doc_type: str
    extraction_engine: Optional[str]
    is_active_index: bool
    index_generation: int
    summary: Dict[str, Any] = {}
    warnings: List[str] = []
    job_id: Optional[str] = None
    job_stage: Optional[str] = None
    attempt_count: int = 0
    max_attempts: int = 3
    extraction_ms: Optional[int] = None
    indexing_ms: Optional[int] = None
    deduplicated: bool = False
    created_at: datetime
    updated_at: datetime
    indexed_at: Optional[datetime] = None


class UploadResultItem(BaseModel):
    filename: str
    accepted: bool
    deduplicated: bool = False
    document_id: Optional[str] = None
    job_id: Optional[str] = None
    status: Optional[str] = None
    error: Optional[str] = None
    failure_stage: Optional[str] = None


class UploadBatchResponse(BaseModel):
    firm_id: str
    client_id: str
    results: List[UploadResultItem]


class ExtractionFieldOut(BaseModel):
    id: str
    document_id: str
    page_number: int
    field_group: str
    field_name: str
    field_value: Optional[str]
    value_type: str
    bbox: Optional[List[float]] = None
    text_anchor: Optional[str] = None
    confidence: float
    source_method: str
    is_ambiguous: bool


class ExtractionRowOut(BaseModel):
    id: str
    document_id: str
    page_number: int
    table_index: int
    section_name: Optional[str]
    row_index: int
    row_kind: str
    description: Optional[str]
    quantity: Optional[float]
    unit_price: Optional[float]
    amount: Optional[float]
    raw_cells: Dict[str, Any] = {}
    bbox: Optional[List[float]] = None
    text_anchor: Optional[str] = None
    is_handwritten: bool
    is_ambiguous: bool


class ExtractionFlagOut(BaseModel):
    id: str
    document_id: str
    page_number: int
    flag_type: str
    severity: str
    message: str
    expected_value: Optional[str]
    observed_value: Optional[str]
    bbox: Optional[List[float]] = None
    text_anchor: Optional[str] = None


class PageTranscriptionOut(BaseModel):
    page_number: int
    width: float
    height: float
    rotation_applied: int
    is_scanned: bool
    has_handwriting: bool
    extraction_method: str
    transcription_text: str
    confidence_note: Optional[str]


class DocumentExtractionResponse(BaseModel):
    document: DocumentOut
    pages: List[PageTranscriptionOut]
    fields: List[ExtractionFieldOut]
    rows: List[ExtractionRowOut]
    flags: List[ExtractionFlagOut]
    structured_invoice: Optional[Dict[str, Any]] = None


# -------- Search & Chat --------
class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=1500)
    document_id: Optional[str] = None
    top_k: int = Field(default=8, ge=1, le=20)
    bypass_cache: bool = False


class CitationOut(BaseModel):
    chunk_id: str
    document_id: str
    filename: str
    page_number: int
    page_end: int
    parent_section: Optional[str]
    section_path: Optional[str]
    chunk_type: str
    snippet: str
    surrounding_context: Optional[str]
    bbox: Optional[List[float]] = None
    text_anchor: Optional[str] = None
    score: float
    bm25_rank: Optional[int] = None
    vector_rank: Optional[int] = None


class SearchResponse(BaseModel):
    firm_id: str
    client_id: str
    index_version: int
    query: str
    document_scope: str
    cache_status: str
    cache_key: str
    latency_ms: int
    results: List[CitationOut]


class CreateChatSessionRequest(BaseModel):
    title: Optional[str] = "New conversation"
    doc_scope_id: Optional[str] = None


class ChatMessageRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    document_id: Optional[str] = None
    bypass_cache: bool = False


class ConflictItem(BaseModel):
    topic: str
    description: str
    sources: List[Dict[str, Any]]


class ChatMessageOut(BaseModel):
    id: str
    session_id: str
    role: str
    content: str
    citations: List[CitationOut] = []
    conflicts: List[ConflictItem] = []
    not_found: bool = False
    cache_status: Optional[str] = None
    cache_key: Optional[str] = None
    model_id: Optional[str] = None
    latency_ms: Optional[int] = None
    index_version: Optional[int] = None
    created_at: datetime


class ChatSessionOut(BaseModel):
    id: str
    firm_id: str
    client_id: str
    title: str
    doc_scope_id: Optional[str]
    created_at: datetime
    updated_at: datetime
