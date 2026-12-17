from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.auth import get_current_user, require_client_access, require_document_access
from app.config import get_settings
from app.database import get_db
from app.models import ChatMessage, ChatSession, User
from app.schemas import (
    ChatMessageOut,
    ChatMessageRequest,
    ChatSessionOut,
    CreateChatSessionRequest,
    SearchRequest,
    SearchResponse,
)
from app.services.cache import build_cache_key, query_cache
from app.services.chat import answer_question
from app.services.retrieval import hybrid_search

router = APIRouter(prefix="/api", tags=["search_and_chat"])


@router.post("/clients/{client_id}/search", response_model=SearchResponse)
def search_documents(
    client_id: str,
    payload: SearchRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ctx = require_client_access(client_id, user, db, action="search_documents")
    assert ctx.client is not None

    if payload.document_id:
        require_document_access(client_id, payload.document_id, user, db, action="search_single_document")

    t0 = time.monotonic()
    settings = get_settings()
    doc_scope = payload.document_id or "all"
    cache_key = build_cache_key(
        firm_id=ctx.firm_id,
        client_id=ctx.client_id,
        doc_scope=f"{doc_scope}:k{payload.top_k}",
        index_version=ctx.client.index_version,
        model_id=settings.active_model_id,
        query=payload.query,
        kind="search",
    )
    cached = query_cache.get(
        db,
        cache_key,
        firm_id=ctx.firm_id,
        client_id=ctx.client_id,
        bypass=payload.bypass_cache,
    )
    if cached is not None:
        return SearchResponse(
            firm_id=ctx.firm_id,
            client_id=ctx.client_id,
            index_version=ctx.client.index_version,
            query=payload.query,
            document_scope=doc_scope,
            cache_status="HIT",
            cache_key=cache_key,
            latency_ms=int((time.monotonic() - t0) * 1000),
            results=cached["results"],
        )

    results = hybrid_search(
        db,
        firm_id=ctx.firm_id,
        client_id=ctx.client_id,
        query=payload.query,
        document_id=payload.document_id,
        top_k=payload.top_k,
    )
    query_cache.set(
        db,
        cache_key,
        firm_id=ctx.firm_id,
        client_id=ctx.client_id,
        doc_scope=f"{doc_scope}:k{payload.top_k}",
        index_version=ctx.client.index_version,
        model_id=settings.active_model_id,
        query=payload.query,
        payload={"results": [r.model_dump() for r in results]},
    )

    return SearchResponse(
        firm_id=ctx.firm_id,
        client_id=ctx.client_id,
        index_version=ctx.client.index_version,
        query=payload.query,
        document_scope=doc_scope,
        cache_status="BYPASS" if payload.bypass_cache else "MISS",
        cache_key=cache_key,
        latency_ms=int((time.monotonic() - t0) * 1000),
        results=results,
    )


@router.get("/clients/{client_id}/chat/sessions", response_model=List[ChatSessionOut])
def list_sessions(
    client_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ctx = require_client_access(client_id, user, db, action="list_chat_sessions")
    rows = (
        db.query(ChatSession)
        .filter(
            ChatSession.firm_id == ctx.firm_id,
            ChatSession.client_id == ctx.client_id,
            ChatSession.user_id == user.id,
        )
        .order_by(ChatSession.updated_at.desc())
        .all()
    )
    return [
        ChatSessionOut(
            id=r.id,
            firm_id=r.firm_id,
            client_id=r.client_id,
            title=r.title,
            doc_scope_id=r.doc_scope_id,
            created_at=r.created_at,
            updated_at=r.updated_at,
        )
        for r in rows
    ]


@router.post("/clients/{client_id}/chat/sessions", response_model=ChatSessionOut, status_code=status.HTTP_201_CREATED)
def create_session(
    client_id: str,
    payload: CreateChatSessionRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ctx = require_client_access(client_id, user, db, action="create_chat_session")
    if payload.doc_scope_id:
        require_document_access(client_id, payload.doc_scope_id, user, db, action="scope_chat_document")
    sess = ChatSession(
        firm_id=ctx.firm_id,
        client_id=ctx.client_id,
        user_id=user.id,
        title=(payload.title or "New conversation").strip()[:200],
        doc_scope_id=payload.doc_scope_id,
    )
    db.add(sess)
    db.commit()
    db.refresh(sess)
    return ChatSessionOut(
        id=sess.id,
        firm_id=sess.firm_id,
        client_id=sess.client_id,
        title=sess.title,
        doc_scope_id=sess.doc_scope_id,
        created_at=sess.created_at,
        updated_at=sess.updated_at,
    )


def _msg_out(m: ChatMessage) -> ChatMessageOut:
    return ChatMessageOut(
        id=m.id,
        session_id=m.session_id,
        role=m.role,
        content=m.content,
        citations=json.loads(m.citations_json) if m.citations_json else [],
        conflicts=json.loads(m.conflicts_json) if m.conflicts_json else [],
        not_found=m.not_found,
        cache_status=m.cache_status,
        cache_key=m.cache_key,
        model_id=m.model_id,
        latency_ms=m.latency_ms,
        index_version=m.index_version,
        created_at=m.created_at,
    )


@router.get("/clients/{client_id}/chat/sessions/{session_id}/messages", response_model=List[ChatMessageOut])
def list_messages(
    client_id: str,
    session_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ctx = require_client_access(client_id, user, db, action="list_chat_messages")
    sess = (
        db.query(ChatSession)
        .filter(
            ChatSession.id == session_id,
            ChatSession.firm_id == ctx.firm_id,
            ChatSession.client_id == ctx.client_id,
            ChatSession.user_id == user.id,
        )
        .first()
    )
    if not sess:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat session not found in this client workspace.")
    msgs = (
        db.query(ChatMessage)
        .filter(ChatMessage.session_id == sess.id, ChatMessage.firm_id == ctx.firm_id, ChatMessage.client_id == ctx.client_id)
        .order_by(ChatMessage.created_at.asc())
        .all()
    )
    return [_msg_out(m) for m in msgs]


@router.post("/clients/{client_id}/chat/sessions/{session_id}/messages", response_model=ChatMessageOut)
def ask_chat(
    client_id: str,
    session_id: str,
    payload: ChatMessageRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ctx = require_client_access(client_id, user, db, action="ask_chat")
    assert ctx.client is not None
    sess = (
        db.query(ChatSession)
        .filter(
            ChatSession.id == session_id,
            ChatSession.firm_id == ctx.firm_id,
            ChatSession.client_id == ctx.client_id,
            ChatSession.user_id == user.id,
        )
        .first()
    )
    if not sess:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat session not found in this client workspace.")

    effective_doc_id = payload.document_id if payload.document_id is not None else sess.doc_scope_id
    if effective_doc_id:
        require_document_access(client_id, effective_doc_id, user, db, action="chat_single_document")

    user_msg = ChatMessage(
        firm_id=ctx.firm_id,
        client_id=ctx.client_id,
        session_id=sess.id,
        role="user",
        content=payload.question.strip(),
        index_version=ctx.client.index_version,
    )
    db.add(user_msg)
    if sess.title == "New conversation":
        sess.title = payload.question.strip()[:60]
    sess.updated_at = datetime.now(timezone.utc)
    db.commit()

    result = answer_question(
        db,
        client=ctx.client,
        question=payload.question.strip(),
        document_id=effective_doc_id,
        bypass_cache=payload.bypass_cache,
    )

    assistant_msg = ChatMessage(
        firm_id=ctx.firm_id,
        client_id=ctx.client_id,
        session_id=sess.id,
        role="assistant",
        content=result["answer"],
        citations_json=json.dumps(result["citations"], ensure_ascii=False),
        conflicts_json=json.dumps(result["conflicts"], ensure_ascii=False),
        not_found=bool(result["not_found"]),
        cache_status=result["cache_status"],
        cache_key=result["cache_key"],
        model_id=result["model_id"],
        latency_ms=result["latency_ms"],
        index_version=result["index_version"],
    )
    db.add(assistant_msg)
    sess.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(assistant_msg)
    return _msg_out(assistant_msg)


@router.get("/clients/{client_id}/cache/stats")
def client_cache_stats(
    client_id: str,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ctx = require_client_access(client_id, user, db, action="cache_stats")
    assert ctx.client is not None
    return {
        "client_id": ctx.client_id,
        "index_version": ctx.client.index_version,
        **query_cache.stats(db, firm_id=ctx.firm_id, client_id=ctx.client_id),
    }
