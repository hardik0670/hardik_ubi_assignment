from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import List

from pydantic_settings import BaseSettings, SettingsConfigDict


ROOT_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # App
    app_env: str = "development"
    app_host: str = "0.0.0.0"
    app_port: int = 7860

    # Security
    jwt_secret: str = "dev-only-secret-change-in-production-practice-desk-2026"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 720
    cors_origins: str = "http://localhost:5173,http://localhost:7860,http://127.0.0.1:7860"

    # Database
    database_url: str = f"sqlite:///{(ROOT_DIR / 'data' / 'practice_desk.db').as_posix()}"

    # Storage
    storage_backend: str = "db"  # db | local
    storage_dir: str = str(ROOT_DIR / "data" / "storage")

    # Worker
    run_in_process_worker: bool = True
    worker_poll_interval_seconds: float = 0.8
    worker_concurrency: int = 2
    worker_lease_seconds: int = 120
    worker_max_retries: int = 3
    max_active_jobs_per_firm: int = 2

    # Upload limits
    max_files_per_client: int = 50
    max_file_size_mb: int = 20
    max_pages_per_document: int = 60

    # Gemini API (optional free tier; empty = offline fallback)
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    # Comma-separated automatic failover chain when primary model hits 429/503/quota
    gemini_fallback_models: str = "gemini-3.1-flash-lite,gemini-2.5-flash-lite,gemini-3.6-flash"
    # Client-side per-model pacing to stay safely under 15 RPM free-tier limit
    gemini_min_interval_seconds: float = 4.2
    gemini_per_model_cooldown_seconds: int = 65
    gemini_embedding_model: str = "gemini-embedding-001"
    embedding_dim: int = 768
    gemini_timeout_seconds: int = 45
    circuit_breaker_threshold: int = 6
    circuit_breaker_cooldown_seconds: int = 45

    @property
    def gemini_model_chain(self) -> List[str]:
        chain = [self.gemini_model.strip()] if self.gemini_model.strip() else []
        for m in self.gemini_fallback_models.split(","):
            nm = m.strip()
            if nm and nm not in chain:
                chain.append(nm)
        return chain

    # Cache
    cache_ttl_seconds: int = 600
    cache_max_entries: int = 500

    # Seeding
    seed_demo_data: bool = True
    seed_demo_fixtures: bool = False
    demo_password: str = "PracticeDeskDemo!2026"

    @property
    def max_file_size_bytes(self) -> int:
        return self.max_file_size_mb * 1024 * 1024

    @property
    def cors_origin_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgres")

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def active_model_id(self) -> str:
        if self.gemini_api_key.strip():
            return f"{self.gemini_model}+{self.gemini_embedding_model}"
        return "local-offline-v1"


@lru_cache()
def get_settings() -> Settings:
    return Settings()
