from __future__ import annotations

import json
import re
from typing import Dict, List, Optional, Tuple

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.database import is_postgres, is_sqlite
from app.models import Document, DocumentChunk
from app.schemas import CitationOut
from app.services.embeddings import cosine_similarity, embed_query

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "did", "do", "does", "for",
    "from", "has", "have", "in", "is", "it", "its", "of", "on", "or", "our",
    "s", "that", "the", "their", "this", "to", "was", "were", "what", "which", "who",
    "will", "with", "listed", "state", "states", "belong", "belongs",
}


def _fts_sanitize(query: str) -> str:
    tokens = [t for t in re.findall(r"[a-zA-Z0-9]+", (query or "").lower()) if len(t) >= 2 and t not in _STOPWORDS]
    if not tokens:
        tokens = [t for t in re.findall(r"[a-zA-Z0-9]+", (query or "").lower()) if len(t) >= 2]
    # Use OR so long natural-language questions match specific clauses even if phrasing differs!
    return " OR ".join(f'"{t}"' for t in tokens[:18])


def _lexical_scores(
    db: Session,
    *,
    firm_id: str,
    client_id: str,
    query: str,
    document_id: Optional[str],
    limit: int = 30,
) -> Dict[str, Tuple[int, float]]:
    """Return {chunk_id: (1-based rank, score)} from BM25/FTS5 (SQLite) or tsvector (Postgres)."""
    ranks: Dict[str, Tuple[int, float]] = {}

    if is_sqlite():
        fts_query = _fts_sanitize(query)
        if not fts_query:
            return ranks
        sql = """
            SELECT f.chunk_id, bm25(chunks_fts, 0.0, 0.0, 0.0, 0.0, 2.5, 1.5, 0.5) AS score
            FROM chunks_fts f
            INNER JOIN document_chunks c ON c.id = f.chunk_id
            INNER JOIN documents d ON d.id = c.document_id
            WHERE chunks_fts MATCH :q
              AND f.firm_id = :fid
              AND f.client_id = :clid
              AND c.is_published = 1
              AND d.status = 'ready'
              AND d.is_active_index = 1
        """
        params = {"q": fts_query, "fid": firm_id, "clid": client_id, "lim": limit}
        if document_id:
            sql += " AND f.document_id = :did"
            params["did"] = document_id
        sql += " ORDER BY score ASC LIMIT :lim"
        try:
            rows = db.execute(text(sql), params).fetchall()
            for rank_i, (cid, sc) in enumerate(rows, start=1):
                ranks[cid] = (rank_i, float(-sc))
        except Exception:
            return ranks
        return ranks

    if is_postgres():
        tokens = [t for t in re.findall(r"[a-zA-Z0-9]+", (query or "").lower()) if len(t) >= 2 and t not in _STOPWORDS]
        if not tokens:
            return ranks
        ts_query = " | ".join(tokens[:16])
        sql = """
            SELECT c.id, ts_rank_cd(c.search_vector, to_tsquery('english', :q)) AS score
            FROM document_chunks c
            INNER JOIN documents d ON d.id = c.document_id
            WHERE c.search_vector @@ to_tsquery('english', :q)
              AND c.firm_id = :fid
              AND c.client_id = :clid
              AND c.is_published = TRUE
              AND d.status = 'ready'
              AND d.is_active_index = TRUE
        """
        params = {"q": ts_query, "fid": firm_id, "clid": client_id, "lim": limit}
        if document_id:
            sql += " AND c.document_id = :did"
            params["did"] = document_id
        sql += " ORDER BY score DESC LIMIT :lim"
        try:
            rows = db.execute(text(sql), params).fetchall()
            for rank_i, (cid, sc) in enumerate(rows, start=1):
                ranks[cid] = (rank_i, float(sc))
        except Exception:
            return ranks
        return ranks

    return ranks


def _vector_scores(
    db: Session,
    *,
    firm_id: str,
    client_id: str,
    query: str,
    document_id: Optional[str],
    chunks_map: Dict[str, DocumentChunk],
    limit: int = 30,
) -> Dict[str, Tuple[int, float]]:
    """Dense vector similarity over Ready published chunks using matching embedding model."""
    ranks: Dict[str, Tuple[int, float]] = {}
    if not chunks_map:
        return ranks

    # Pick dominant embedding model present in the workspace chunks
    model_counts: Dict[str, int] = {}
    for ch in chunks_map.values():
        m = ch.embedding_model or "local-hash-256"
        model_counts[m] = model_counts.get(m, 0) + 1
    dominant_model = max(model_counts.items(), key=lambda x: x[1])[0]

    q_vec, q_model = embed_query(query, target_model=dominant_model)
    scored: List[Tuple[str, float]] = []

    if is_postgres() and not q_model.startswith("local-hash-"):
        vec_str = "[" + ",".join(f"{x:.6f}" for x in q_vec) + "]"
        sql = """
            SELECT c.id, 1.0 - (c.embedding_vec <=> CAST(:v AS vector)) AS sim
            FROM document_chunks c
            INNER JOIN documents d ON d.id = c.document_id
            WHERE c.firm_id = :fid
              AND c.client_id = :clid
              AND c.is_published = TRUE
              AND d.status = 'ready'
              AND d.is_active_index = TRUE
              AND c.embedding_vec IS NOT NULL
        """
        params = {"v": vec_str, "fid": firm_id, "clid": client_id, "lim": limit}
        if document_id:
            sql += " AND c.document_id = :did"
            params["did"] = document_id
        sql += " ORDER BY c.embedding_vec <=> CAST(:v AS vector) ASC LIMIT :lim"
        try:
            rows = db.execute(text(sql), params).fetchall()
            for rank_i, (cid, sim) in enumerate(rows, start=1):
                ranks[cid] = (rank_i, float(sim))
            return ranks
        except Exception:
            pass

    for cid, ch in chunks_map.items():
        if not ch.embedding_json:
            continue
        try:
            c_vec = json.loads(ch.embedding_json)
        except Exception:
            continue
        if len(c_vec) != len(q_vec):
            continue
        sim = cosine_similarity(q_vec, c_vec)
        if sim > 0.0:
            scored.append((cid, sim))

    scored.sort(key=lambda x: x[1], reverse=True)
    for rank_i, (cid, sim) in enumerate(scored[:limit], start=1):
        ranks[cid] = (rank_i, sim)
    return ranks


def hybrid_search(
    db: Session,
    *,
    firm_id: str,
    client_id: str,
    query: str,
    document_id: Optional[str] = None,
    top_k: int = 8,
    rrf_k: int = 60,
) -> List[CitationOut]:
    """Hybrid BM25 + dense vector retrieval fused via Reciprocal Rank Fusion (RRF).
    Strictly restricted to READY, published documents inside (firm_id, client_id)."""
    q = (
        db.query(DocumentChunk, Document.original_filename)
        .join(Document, Document.id == DocumentChunk.document_id)
        .filter(
            DocumentChunk.firm_id == firm_id,
            DocumentChunk.client_id == client_id,
            DocumentChunk.is_published.is_(True),
            Document.firm_id == firm_id,
            Document.client_id == client_id,
            Document.status == "ready",
            Document.is_active_index.is_(True),
        )
    )
    if document_id:
        q = q.filter(DocumentChunk.document_id == document_id)

    rows = q.all()
    if not rows:
        return []

    chunks_map: Dict[str, DocumentChunk] = {ch.id: ch for ch, _ in rows}
    filenames: Dict[str, str] = {ch.id: fname for ch, fname in rows}

    lex_ranks = _lexical_scores(
        db, firm_id=firm_id, client_id=client_id, query=query, document_id=document_id, limit=40
    )
    vec_ranks = _vector_scores(
        db,
        firm_id=firm_id,
        client_id=client_id,
        query=query,
        document_id=document_id,
        chunks_map=chunks_map,
        limit=40,
    )

    # Keyword boost for exact identifiers (GSTINs, invoice numbers, clause numbers)
    exact_terms = [t.lower() for t in re.findall(r"[A-Za-z0-9\-/]{4,}", query) if any(c.isdigit() for c in t)]
    # Query content tokens for specificity
    q_tokens = {t for t in re.findall(r"[a-z0-9]+", query.lower()) if len(t) >= 3 and t not in _STOPWORDS}

    candidate_ids = set(lex_ranks.keys()) | set(vec_ranks.keys())
    if not candidate_ids:
        # Fallback simple token overlap so nothing crashes on weird punctuation queries
        for cid, ch in chunks_map.items():
            txt_l = f"{ch.parent_section or ''} {ch.text}".lower()
            if any(t in txt_l for t in q_tokens):
                candidate_ids.add(cid)

    scored_candidates: List[Tuple[str, float]] = []
    for cid in candidate_ids:
        if cid not in chunks_map:
            continue
        score = 0.0
        if cid in lex_ranks:
            score += 1.2 / (rrf_k + lex_ranks[cid][0])
        if cid in vec_ranks:
            score += 1.0 / (rrf_k + vec_ranks[cid][0])

        ch = chunks_map[cid]
        combined_low = f"{ch.parent_section or ''} {ch.text}".lower()

        # Strong boost when exact numbers/codes appear (e.g., GSTIN, invoice #, 14.3, 48 hours)
        for et in exact_terms:
            if et in combined_low:
                score += 0.015

        # Clause-level specificity bonus when query terms cluster tightly in one clause
        if q_tokens:
            hits = sum(1 for t in q_tokens if t in combined_low)
            score += 0.012 * (hits / len(q_tokens))

        # Slight tie-break favoring concise specific clauses/table rows over generic cover text
        if ch.chunk_type in ("clause", "table_row", "handwritten_note"):
            score += 0.002

        scored_candidates.append((cid, score))

    scored_candidates.sort(key=lambda x: x[1], reverse=True)

    # Diversity guard: keep top_k while ensuring we don't starve other matching docs on multi-doc queries
    results: List[CitationOut] = []
    per_doc_counts: Dict[str, int] = {}
    deferred: List[Tuple[str, float]] = []

    for cid, sc in scored_candidates:
        ch = chunks_map[cid]
        cap = 5 if not document_id else top_k
        if per_doc_counts.get(ch.document_id, 0) >= cap:
            deferred.append((cid, sc))
            continue
        per_doc_counts[ch.document_id] = per_doc_counts.get(ch.document_id, 0) + 1
        results.append(
            CitationOut(
                chunk_id=ch.id,
                document_id=ch.document_id,
                filename=filenames[cid],
                page_number=ch.page_number,
                page_end=ch.page_end,
                parent_section=ch.parent_section,
                section_path=ch.section_path,
                chunk_type=ch.chunk_type,
                snippet=ch.text[:900],
                surrounding_context=ch.surrounding_context[:500] if ch.surrounding_context else None,
                bbox=json.loads(ch.bbox_json) if ch.bbox_json else None,
                text_anchor=ch.text_anchor,
                score=round(sc, 5),
                bm25_rank=lex_ranks[cid][0] if cid in lex_ranks else None,
                vector_rank=vec_ranks[cid][0] if cid in vec_ranks else None,
            )
        )
        if len(results) >= top_k:
            break

    if len(results) < top_k:
        for cid, sc in deferred:
            ch = chunks_map[cid]
            results.append(
                CitationOut(
                    chunk_id=ch.id,
                    document_id=ch.document_id,
                    filename=filenames[cid],
                    page_number=ch.page_number,
                    page_end=ch.page_end,
                    parent_section=ch.parent_section,
                    section_path=ch.section_path,
                    chunk_type=ch.chunk_type,
                    snippet=ch.text[:900],
                    surrounding_context=ch.surrounding_context[:500] if ch.surrounding_context else None,
                    bbox=json.loads(ch.bbox_json) if ch.bbox_json else None,
                    text_anchor=ch.text_anchor,
                    score=round(sc, 5),
                    bm25_rank=lex_ranks[cid][0] if cid in lex_ranks else None,
                    vector_rank=vec_ranks[cid][0] if cid in vec_ranks else None,
                )
            )
            if len(results) >= top_k:
                break

    return results
