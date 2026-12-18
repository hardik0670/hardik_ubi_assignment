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
    """Thread-safe circuit breaker protecting external OCR/LLM calls when the entire chain fails."""

    def __init__(self, threshold: int = 6, cooldown_seconds: int = 45):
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
                # Half-open: allow one probe through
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
                "model_cooldowns": _quota_tracker.snapshot(),
            }


class ModelQuotaTracker:
    """Tracks per-model RPM pacing and 429/RPD cooldown windows so exhausting one
    model's quota seamlessly rotates to the next healthy fallback model."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_call: Dict[str, float] = {}
        self._cooldown_until: Dict[str, float] = {}
        self._last_error: Dict[str, str] = {}

    def is_available(self, model: str) -> bool:
        with self._lock:
            until = self._cooldown_until.get(model, 0.0)
            return time.monotonic() >= until

    def pace(self, model: str, min_interval: float) -> None:
        """Sleep just long enough to stay safely under per-model RPM limits."""
        if min_interval <= 0:
            return
        with self._lock:
            last = self._last_call.get(model, 0.0)
            elapsed = time.monotonic() - last
            wait = max(0.0, min_interval - elapsed)
            # Reserve slot immediately so concurrent threads stagger cleanly
            self._last_call[model] = time.monotonic() + wait
        if wait > 0:
            time.sleep(min(wait, 12.0))

    def mark_cooldown(self, model: str, seconds: float, reason: str) -> None:
        with self._lock:
            self._cooldown_until[model] = max(self._cooldown_until.get(model, 0.0), time.monotonic() + seconds)
            self._last_error[model] = reason[:160]

    def clear_error(self, model: str) -> None:
        with self._lock:
            self._last_error.pop(model, None)

    def snapshot(self) -> Dict[str, Dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            out: Dict[str, Dict[str, Any]] = {}
            for model in sorted(set(self._last_call.keys()) | set(self._cooldown_until.keys())):
                rem = max(0, int(self._cooldown_until.get(model, 0.0) - now))
                out[model] = {
                    "cooldown_remaining_seconds": rem,
                    "status": "cooling" if rem > 0 else "ready",
                }
            return out


_breaker: Optional[CircuitBreaker] = None
_quota_tracker = ModelQuotaTracker()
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
    first_obj = txt.find("{")
    last_obj = txt.rfind("}")
    if first_obj != -1 and last_obj > first_obj:
        return txt[first_obj : last_obj + 1]
    return txt


def _parse_cooldown_seconds(err_str: str, default_cooldown: int) -> float:
    low = err_str.lower()
    # Daily quota exhaustion (RPD) -> cool down that model for 1 hour so traffic uses fallbacks cleanly
    if "perday" in low or "per day" in low or "requests per day" in low:
        return 3600.0
    m = re.search(r"retry\s+in\s+(\d+(?:\.\d+)?)\s*s", low)
    if m:
        return max(10.0, min(1800.0, float(m.group(1)) + 2.0))
    return float(default_cooldown)


def _min_interval_for_model(model: str, base_interval: float) -> float:
    """Apply extra pacing for 5 RPM Flash models vs 15 RPM Flash-Lite models."""
    low = model.lower()
    if "flash-lite" in low:
        return base_interval
    # Standard 5 RPM free-tier models need >= 12.2s spacing
    return max(base_interval, 12.2)


def _generate_json_with_failover(contents: Any, *, temperature: float = 0.0) -> Optional[Dict[str, Any]]:
    """Invoke Gemini across the configured model chain with per-model RPM pacing & 429/503 failover."""
    if not is_gemini_available():
        return None
    client = _get_genai_client()
    if client is None:
        return None

    s = get_settings()
    breaker = get_breaker()
    from google.genai import types

    chain = s.gemini_model_chain
    if not chain:
        return None

    tried_any = False
    for model in chain:
        if not _quota_tracker.is_available(model):
            logger.debug("Skipping cooling model %s", model)
            continue
        tried_any = True
        _quota_tracker.pace(model, _min_interval_for_model(model, s.gemini_min_interval_seconds))
        try:
            response = client.models.generate_content(
                model=model,
                contents=contents,
                config=types.GenerateContentConfig(
                    temperature=temperature,
                    response_mime_type="application/json",
                ),
            )
            raw_text = getattr(response, "text", None) or ""
            parsed = json.loads(_strip_json_fences(raw_text))
            _quota_tracker.clear_error(model)
            breaker.record_success()
            return parsed if isinstance(parsed, dict) else {"data": parsed}
        except Exception as exc:
            err_str = str(exc)
            low = err_str.lower()
            if any(tok in low for tok in ("429", "resource_exhausted", "quota", "rate")):
                cd = _parse_cooldown_seconds(err_str, s.gemini_per_model_cooldown_seconds)
                _quota_tracker.mark_cooldown(model, cd, err_str)
                logger.warning("Model %s hit quota/rate limit; cooling %.0fs and failing over", model, cd)
                continue
            if any(tok in low for tok in ("503", "500", "unavailable", "timeout", "overloaded")):
                _quota_tracker.mark_cooldown(model, 25.0, err_str)
                logger.warning("Model %s transient error (%s); failing over to next model", model, err_str[:120])
                continue
            if "404" in low or "not found" in low:
                _quota_tracker.mark_cooldown(model, 86400.0, err_str)
                logger.warning("Model %s unavailable (404); skipping for 24h", model)
                continue
            logger.warning("Model %s failed with non-quota error: %s", model, err_str[:180])
            continue

    if tried_any:
        breaker.record_failure()
    return None


def call_gemini_vision_json(
    image_bytes: bytes,
    mime_type: str,
    prompt: str,
    *,
    max_retries: int = 1,
) -> Optional[Dict[str, Any]]:
    """Call Gemini multimodal model with automatic model-chain failover."""
    from google.genai import types

    contents = [
        types.Part.from_bytes(data=image_bytes, mime_type=mime_type),
        prompt,
    ]
    return _generate_json_with_failover(contents, temperature=0.0)


def call_gemini_text_json(prompt: str, *, max_retries: int = 1) -> Optional[Dict[str, Any]]:
    """Call Gemini text model expecting JSON output with automatic model-chain failover."""
    return _generate_json_with_failover(prompt, temperature=0.1)


def call_gemini_embed(texts: List[str], *, task_type: str = "RETRIEVAL_DOCUMENT") -> Optional[List[List[float]]]:
    """Generate normalized embeddings via gemini-embedding-001 with RPM-safe cooldown fallback."""
    if not texts or not is_gemini_available():
        return None
    s = get_settings()
    emb_model = s.gemini_embedding_model.strip()
    if not _quota_tracker.is_available(emb_model):
        return None

    client = _get_genai_client()
    if client is None:
        return None

    from google.genai import types

    results: List[List[float]] = []
    # Conservative batch size keeps TPM spikes low on Free Tier (30k TPM / 100 RPM)
    batch_size = 25
    try:
        for i in range(0, len(texts), batch_size):
            batch = [t[:4000] if t else " " for t in texts[i : i + batch_size]]
            resp = client.models.embed_content(
                model=emb_model,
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
        _quota_tracker.clear_error(emb_model)
        return results
    except Exception as exc:
        err_str = str(exc)
        low = err_str.lower()
        if any(tok in low for tok in ("429", "resource_exhausted", "quota", "rate")):
            cd = _parse_cooldown_seconds(err_str, 65)
            _quota_tracker.mark_cooldown(emb_model, cd, err_str)
            logger.warning("Embedding model %s hit quota; cooling %.0fs and using local fallback", emb_model, cd)
        else:
            logger.warning("Gemini embedding call failed; falling back to local embeddings: %s", err_str[:160])
        return None
