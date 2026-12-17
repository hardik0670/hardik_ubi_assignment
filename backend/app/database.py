from __future__ import annotations

import logging
from pathlib import Path
from typing import Generator

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


def _build_engine():
    settings = get_settings()
    url = settings.database_url

    # Normalize Render/Neon postgres:// URLs for SQLAlchemy psycopg3
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+psycopg://", 1)
    elif url.startswith("postgresql://") and "+psycopg" not in url:
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)

    connect_args = {}
    engine_kwargs = {"pool_pre_ping": True, "future": True}

    if url.startswith("sqlite"):
        db_path = url.replace("sqlite:///", "", 1)
        if db_path and db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        connect_args = {"check_same_thread": False, "timeout": 30}
    else:
        engine_kwargs.update({"pool_size": 10, "max_overflow": 20})

    eng = create_engine(url, connect_args=connect_args, **engine_kwargs)

    if url.startswith("sqlite"):
        @event.listens_for(eng, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record):
            cur = dbapi_connection.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA foreign_keys=ON;")
            cur.execute("PRAGMA busy_timeout=15000;")
            cur.close()

    return eng


engine = _build_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


def is_postgres() -> bool:
    return engine.dialect.name == "postgresql"


def is_sqlite() -> bool:
    return engine.dialect.name == "sqlite"


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    """Create tables and dialect-specific full-text / vector indexes."""
    # Import models to register metadata
    from app import models  # noqa: F401

    if is_postgres():
        with engine.begin() as conn:
            try:
                conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector;"))
            except Exception as exc:
                logger.warning("Could not enable pgvector extension (falling back to JSON vectors): %s", exc)

    Base.metadata.create_all(bind=engine)

    if is_sqlite():
        with engine.begin() as conn:
            # FTS5 index synced manually in indexing stage for fast BM25 retrieval
            conn.execute(
                text(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                        chunk_id UNINDEXED,
                        firm_id UNINDEXED,
                        client_id UNINDEXED,
                        document_id UNINDEXED,
                        parent_section,
                        text,
                        surrounding_context,
                        tokenize = 'porter unicode61'
                    );
                    """
                )
            )
    elif is_postgres():
        settings = get_settings()
        dim = int(settings.embedding_dim)
        with engine.begin() as conn:
            conn.execute(
                text(
                    """
                    ALTER TABLE document_chunks
                    ADD COLUMN IF NOT EXISTS search_vector tsvector
                    GENERATED ALWAYS AS (
                        setweight(to_tsvector('english', coalesce(parent_section, '')), 'A') ||
                        setweight(to_tsvector('english', coalesce(text, '')), 'B') ||
                        setweight(to_tsvector('english', coalesce(surrounding_context, '')), 'C')
                    ) STORED;
                    """
                )
            )
            conn.execute(
                text(
                    """
                    CREATE INDEX IF NOT EXISTS ix_chunks_search_vector
                    ON document_chunks USING GIN (search_vector);
                    """
                )
            )
            try:
                conn.execute(
                    text(
                        f"ALTER TABLE document_chunks ADD COLUMN IF NOT EXISTS embedding_vec vector({dim});"
                    )
                )
                conn.execute(
                    text(
                        """
                        CREATE INDEX IF NOT EXISTS ix_chunks_embedding_vec
                        ON document_chunks USING hnsw (embedding_vec vector_cosine_ops);
                        """
                    )
                )
            except Exception as exc:
                logger.warning("pgvector column/index setup skipped: %s", exc)
