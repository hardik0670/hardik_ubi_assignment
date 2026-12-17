from __future__ import annotations

import hashlib
import math
import re
from typing import List, Optional, Tuple

from app.config import get_settings
from app.services.gemini_client import call_gemini_embed

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def local_embed_text(text: str, dim: int = 256) -> List[float]:
    """Deterministic signed hashing projection over unigrams & bigrams.
    Works 100% offline with zero dependencies when Gemini API is unavailable."""
    vec = [0.0] * dim
    tokens = _TOKEN_RE.findall((text or "").lower())
    if not tokens:
        return vec

    features = list(tokens)
    for i in range(len(tokens) - 1):
        features.append(f"{tokens[i]}_{tokens[i + 1]}")

    for feat in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "little") % dim
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        # Sublinear TF damping
        vec[idx] += sign * (1.0 + 0.15 if "_" in feat else 1.0)

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0:
        vec = [v / norm for v in vec]
    return vec


def embed_documents(texts: List[str]) -> Tuple[List[List[float]], str]:
    """Embed document chunks via Gemini embeddings with automatic offline fallback."""
    settings = get_settings()
    if settings.gemini_api_key.strip():
        vectors = call_gemini_embed(texts, task_type="RETRIEVAL_DOCUMENT")
        if vectors is not None:
            return vectors, settings.gemini_embedding_model
    dim = 256
    return [local_embed_text(t, dim=dim) for t in texts], f"local-hash-{dim}"


def embed_query(query: str, target_model: Optional[str] = None) -> Tuple[List[float], str]:
    """Embed a query matching the model used to index stored chunks whenever possible."""
    settings = get_settings()
    want_local = target_model and target_model.startswith("local-hash-")
    if not want_local and settings.gemini_api_key.strip():
        vectors = call_gemini_embed([query], task_type="RETRIEVAL_QUERY")
        if vectors is not None and len(vectors) == 1:
            return vectors[0], settings.gemini_embedding_model
    dim = 256
    if target_model and target_model.startswith("local-hash-"):
        try:
            dim = int(target_model.split("-")[-1])
        except ValueError:
            dim = 256
    return local_embed_text(query, dim=dim), f"local-hash-{dim}"


def cosine_similarity(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    denom = math.sqrt(na) * math.sqrt(nb)
    if denom == 0.0:
        return 0.0
    return dot / denom
