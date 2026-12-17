from __future__ import annotations

import hashlib
import json
import re
import threading
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import QueryCacheEntry


def normalize_query(text: str) -> str:
    lowered = (text or "").strip().lower()
    return re.sub(r"\s+", " ", lowered)


def build_cache_key(
    *,
    firm_id: str,
    client_id: str,
    doc_scope: str,
    index_version: int,
    model_id: str,
    query: str,
    kind: str = "chat",
) -> str:
    """Deterministic, tenant-and-version-scoped cache key.
    Any change in firm, client, document filter, index_version (after a new Ready doc
    or deletion), model_id, or normalized query yields a completely distinct key —
    making stale or cross-tenant reuse structurally impossible."""
    norm = normalize_query(query)
    raw = f"{kind}|{firm_id}|{client_id}|{doc_scope}|v{index_version}|{model_id}|{norm}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class ScopedQueryCache:
    """Two-tier cache: in-memory bounded LRU (L1) backed by DB table (L2)."""

    def __init__(self) -> None:
        self._l1: OrderedDict[str, Tuple[datetime, Dict[str, Any]]] = OrderedDict()
        self._lock = threading.Lock()
        self._hits = 0
        self._misses = 0
        self._bypasses = 0

    def get(
        self,
        db: Session,
        cache_key: str,
        *,
        firm_id: str,
        client_id: str,
        bypass: bool = False,
    ) -> Optional[Dict[str, Any]]:
        if bypass:
            with self._lock:
                self._bypasses += 1
            return None

        now = datetime.now(timezone.utc)
        with self._lock:
            entry = self._l1.get(cache_key)
            if entry is not None:
                expires_at, payload = entry
                if _as_utc(expires_at) > now:
                    self._l1.move_to_end(cache_key)
                    self._hits += 1
                    # Best-effort hit count bump in DB
                    try:
                        row = (
                            db.query(QueryCacheEntry)
                            .filter(
                                QueryCacheEntry.cache_key == cache_key,
                                QueryCacheEntry.firm_id == firm_id,
                                QueryCacheEntry.client_id == client_id,
                            )
                            .first()
                        )
                        if row:
                            row.hit_count += 1
                            row.last_accessed_at = now
                            db.commit()
                    except Exception:
                        db.rollback()
                    return payload
                else:
                    self._l1.pop(cache_key, None)

        # L2 DB lookup (strictly tenant + client scoped as defense-in-depth)
        row = (
            db.query(QueryCacheEntry)
            .filter(
                QueryCacheEntry.cache_key == cache_key,
                QueryCacheEntry.firm_id == firm_id,
                QueryCacheEntry.client_id == client_id,
            )
            .first()
        )
        if row is not None:
            if _as_utc(row.expires_at) > now:
                payload = json.loads(row.response_json)
                row.hit_count += 1
                row.last_accessed_at = now
                db.commit()
                self._put_l1(cache_key, _as_utc(row.expires_at), payload)
                with self._lock:
                    self._hits += 1
                return payload
            else:
                db.delete(row)
                db.commit()

        with self._lock:
            self._misses += 1
        return None

    def set(
        self,
        db: Session,
        cache_key: str,
        *,
        firm_id: str,
        client_id: str,
        doc_scope: str,
        index_version: int,
        model_id: str,
        query: str,
        payload: Dict[str, Any],
    ) -> None:
        settings = get_settings()
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=settings.cache_ttl_seconds)
        serialized = json.dumps(payload, ensure_ascii=False)

        existing = db.get(QueryCacheEntry, cache_key)
        if existing:
            existing.response_json = serialized
            existing.expires_at = expires_at
            existing.last_accessed_at = now
        else:
            db.add(
                QueryCacheEntry(
                    cache_key=cache_key,
                    firm_id=firm_id,
                    client_id=client_id,
                    doc_scope=doc_scope,
                    index_version=index_version,
                    model_id=model_id,
                    normalized_query=normalize_query(query),
                    response_json=serialized,
                    hit_count=0,
                    created_at=now,
                    expires_at=expires_at,
                    last_accessed_at=now,
                )
            )
        db.commit()

        # Bound DB size (evict expired first, then LRU beyond max_entries)
        total = db.query(QueryCacheEntry).count()
        if total > settings.cache_max_entries:
            db.query(QueryCacheEntry).filter(QueryCacheEntry.expires_at <= now).delete()
            overflow = db.query(QueryCacheEntry).count() - settings.cache_max_entries
            if overflow > 0:
                oldest = (
                    db.query(QueryCacheEntry)
                    .order_by(QueryCacheEntry.last_accessed_at.asc())
                    .limit(overflow)
                    .all()
                )
                for old in oldest:
                    db.delete(old)
            db.commit()

        self._put_l1(cache_key, expires_at, payload)

    def _put_l1(self, cache_key: str, expires_at: datetime, payload: Dict[str, Any]) -> None:
        settings = get_settings()
        with self._lock:
            self._l1[cache_key] = (expires_at, payload)
            self._l1.move_to_end(cache_key)
            while len(self._l1) > settings.cache_max_entries:
                self._l1.popitem(last=False)

    def invalidate_client(self, db: Session, firm_id: str, client_id: str) -> int:
        """Actively drop cached entries for a client workspace when index_version bumps."""
        deleted = (
            db.query(QueryCacheEntry)
            .filter(QueryCacheEntry.firm_id == firm_id, QueryCacheEntry.client_id == client_id)
            .delete()
        )
        db.commit()
        with self._lock:
            # Clear L1 (safe & tiny; bounded by max_entries)
            self._l1.clear()
        return int(deleted or 0)

    def stats(self, db: Session, *, firm_id: Optional[str] = None, client_id: Optional[str] = None) -> Dict[str, Any]:
        settings = get_settings()
        q = db.query(QueryCacheEntry)
        if firm_id:
            q = q.filter(QueryCacheEntry.firm_id == firm_id)
        if client_id:
            q = q.filter(QueryCacheEntry.client_id == client_id)
        now = datetime.now(timezone.utc)
        active_entries = q.filter(QueryCacheEntry.expires_at > now).count()
        with self._lock:
            total = self._hits + self._misses
            hit_rate = round(self._hits / total, 3) if total > 0 else 0.0
            return {
                "hits": self._hits,
                "misses": self._misses,
                "bypasses": self._bypasses,
                "hit_rate": hit_rate,
                "active_db_entries": active_entries,
                "l1_size": len(self._l1),
                "ttl_seconds": settings.cache_ttl_seconds,
                "max_entries": settings.cache_max_entries,
            }


query_cache = ScopedQueryCache()
