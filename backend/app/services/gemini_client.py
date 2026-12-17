from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Any, Dict, List, Optional

from app.config import get_settings

logger = logging.getLogger(__name__)


class CircuitBreaker:
    """Thread-safe circuit breaker protecting external OCR/LLM calls."""

    def __init__(self, threshold: int = 4, cooldown_seconds: int = 60):
        self.threshold = threshold
        self.cooldown_seconds = cooldown_seconds
        self._failure_count = 0
        self._opened_at: Optional[float] = None
        self._lock = threading.Lock()

    def allow(self) -> bool:
        with self._lock:
            if self._opened_at is None:
                return True
            if (time.monotonic() - self._opened_at) >= self.cooldown_seconds:
                # Half-open: let one probe through
                self._opened_at = None
                self._failure_count = max(0, self.threshold - 1)
                return True
            return False

    def record_success(self) -> None:
        with self._lock:
            self._failure_count = 0
            self._opened_at = None

    def record_failure(self) -> None:
        with self._lock:
            self._failure_count += 1
            if self._failure_count >= self.threshold:
                self._opened_at = time.monotonic()

    def state(self) -> Dict[str, Any]:
        with self._lock:
            is_open = self._opened_at is not None and (time.monotonic() - self._opened_at) < self.cooldown_seconds
            remaining = 0
            if is_open and self._opened_at is not None:
                remaining = max(0, int(self.cooldown_seconds - (time.monotonic() - self._opened_at)))
            return {
                "status": "open" if is_open else "closed",
                "consecutive_failures": self._failure_count,
                "threshold": self.threshold,
                "cooldown_remaining_seconds": remaining,
            }


_breaker: Optional[CircuitBreaker] = None
_client = None
_client_key: Optional[str] = None
_client_lock = threading.Lock()


def get_breaker() -> CircuitBreaker:
    global _breaker
    if _breaker is None:
        s = get_settings()
        _breaker = CircuitBreaker(s.circuit_breaker_threshold, s.circuit_breaker_cooldown_seconds)
    return _breaker


def _get_genai_client():
    global _client, _client_key
    s = get_settings()
    key = s.gemini_api_key.strip()
    if not key:
        return None
    with _client_lock:
        if _client is not None and _client_key == key:
            return _client
        try:
            from google import genai

            _client = genai.Client(api_key=key)
            _client_key = key
            return _client
        except Exception as exc:
            logger.warning("Failed to initialize google-genai client: %s", exc)
            return None


def is_gemini_available() -> bool:
    s = get_settings()
    return bool(s.gemini_api_key.strip()) and get_breaker().allow() and (_get_genai_client() is not None)


def _strip_json_fences(raw: str) -> str:
    txt = (raw or "").strip()
    m = re.match(r"^```(?:json)?\s*(.*?)\s*```$", txt, flags=re.DOTALL | re.IGNORECASE)
    if m:
        return m.group(1).strip()
    # Find first { ... } or [ ... ] if model added preamble
    first_obj = txt.find("{")
    last_obj = txt.rfind("}")
    if first_obj != -1 and last_obj > first_obj:
        return txt[first_obj : last_obj + 1]
    return txt


def call_gemini_vision_json(
    image_bytes: bytes,
    mime_type: str,
    prompt: str,
    *,
    max_retries: int = 2,
) -> Optional[Dict[str, Any]]:
    """Call Gemini multimodal model with retry/backoff and circuit breaker. Returns parsed dict or None."""
    if not is_gemini_available():
        return None

    client = _get_genai_client()
    if client is None:
        return None

    s = get_settings()
    breaker = get_breaker()

    from google.genai import types

    last_exc: Optional[Exception] = None
    for attempt in range(max_retries + 1):
        try:
            response = client.models.generate_content(
                model=s.gemini_model,
                contents=[
                    types.Part.from_bytes(data=image_bytes, mime_type=mime_type),
                    prompt,
                ],
                config=types.GenerateContentConfig(
                    temperature=0.0,
                    response_mime_type="application/json",
                ),
            )
            raw_text = getattr(response, "text", None) or ""
            parsed = json.loads(_strip_json_fences(raw_text))
            breaker.record_success()
            return parsed if isinstance(parsed, dict) else {"data": parsed}
        except Exception as exc:
            last_exc = exc
            err_str = str(exc).lower()
            is_transient = any(tok in err_str for tok in ("429", "quota", "rate", "503", "500", "timeout", "unavailable"))
            if is_transient and attempt < max_retries:
                time.sleep(min(6.0, 1.5 * (2**attempt)))
                continue
            breaker.record_failure()
            logger.warning("Gemini vision call failed (attempt %d): %s", attempt + 1, exc)
            break

    if last_exc:
        logger.debug("Gemini vision fallback triggered after: %s", last_exc)
    return None


def call_gemini_text_json(prompt: str, *, max_retries: int = 2) -> Optional[Dict[str, Any]]:
    """Call Gemini text model expecting JSON output, protected by circuit breaker."""
    if not is_gemini_available():
        return None
    client = _get_genai_client()
    if client is None:
        return None

    s = get_settings()
    breaker = get_breaker()
    from google.genai import types

    for attempt in range(max_retries + 1):
        try:
            response = client.models.generate_content(
                model=s.gemini_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=0.1,
                    response_mime_type="application/json",
                ),
            )
            raw_text = getattr(response, "text", None) or ""
            parsed = json.loads(_strip_json_fences(raw_text))
            breaker.record_success()
            return parsed if isinstance(parsed, dict) else {"data": parsed}
        except Exception as exc:
            err_str = str(exc).lower()
            is_transient = any(tok in err_str for tok in ("429", "quota", "rate", "503", "500", "timeout", "unavailable"))
            if is_transient and attempt < max_retries:
                time.sleep(min(5.0, 1.2 * (2**attempt)))
                continue
            breaker.record_failure()
            logger.warning("Gemini text call failed: %s", exc)
            break
    return None


def call_gemini_embed(texts: List[str], *, task_type: str = "RETRIEVAL_DOCUMENT") -> Optional[List[List[float]]]:
    """Generate normalized embeddings via gemini-embedding-001 (configurable dim)."""
    if not texts or not is_gemini_available():
        return None
    client = _get_genai_client()
    if client is None:
        return None

    s = get_settings()
    breaker = get_breaker()
    from google.genai import types

    results: List[List[float]] = []
    batch_size = 50
    try:
        for i in range(0, len(texts), batch_size):
            batch = [t[:6000] if t else " " for t in texts[i : i + batch_size]]
            resp = client.models.embed_content(
                model=s.gemini_embedding_model,
                contents=batch,
                config=types.EmbedContentConfig(
                    output_dimensionality=s.embedding_dim,
                    task_type=task_type,
                ),
            )
            embs = getattr(resp, "embeddings", None) or []
            if len(embs) != len(batch):
                raise RuntimeError(f"Expected {len(batch)} embeddings, got {len(embs)}")
            for emb in embs:
                results.append([float(v) for v in emb.values])
        breaker.record_success()
        return results
    except Exception as exc:
        breaker.record_failure()
        logger.warning("Gemini embedding call failed; falling back to local embeddings: %s", exc)
        return None
