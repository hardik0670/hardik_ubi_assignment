from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

# Isolate tests completely from dev DB and external API calls
_TEST_DIR = tempfile.mkdtemp(prefix="pd_pytest_")
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_TEST_DIR, 'test.db').as_posix()}"
os.environ["RUN_IN_PROCESS_WORKER"] = "false"
os.environ["SEED_DEMO_DATA"] = "true"
os.environ["SEED_DEMO_FIXTURES"] = "false"
os.environ["GEMINI_API_KEY"] = ""  # Deterministic offline tests; live Gemini tested separately
os.environ["JWT_SECRET"] = "test-secret-key-practice-desk-1234567890"
os.environ["WORKER_MAX_RETRIES"] = "3"

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.database import SessionLocal, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.seed import seed_demo_data  # noqa: E402

FIXTURES_DIR = BACKEND_DIR.parent / "demo_fixtures" / "UBI_SDE_Dense_Demo_Fixtures"


@pytest.fixture(scope="session")
def test_client():
    get_settings.cache_clear()
    init_db()
    db = SessionLocal()
    try:
        ids = seed_demo_data(db, ingest_fixtures=False)
    finally:
        db.close()
    with TestClient(app) as client:
        client.demo_ids = ids  # type: ignore[attr-defined]
        yield client


def login_token(client: TestClient, email: str, password: str = "PracticeDeskDemo!2026") -> str:
    resp = client.post("/api/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
