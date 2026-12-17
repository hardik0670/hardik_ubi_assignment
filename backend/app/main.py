from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import ROOT_DIR, get_settings
from app.database import SessionLocal, init_db
from app.routers import auth, chat, documents, health, workspace
from app.seed import seed_demo_data
from app.services.queue_worker import worker_pool

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    init_db()

    if settings.seed_demo_data:
        db = SessionLocal()
        try:
            seed_demo_data(db, ingest_fixtures=settings.seed_demo_fixtures)
        finally:
            db.close()

    if settings.run_in_process_worker:
        worker_pool.start()
        logger.info("In-process background worker started")

    yield

    if settings.run_in_process_worker:
        worker_pool.stop()
        logger.info("In-process background worker stopped")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Practice Desk API",
        version="1.0.0",
        description="Multi-tenant Document Intelligence SaaS for Accounting Practices",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(workspace.router)
    app.include_router(documents.router)
    app.include_router(chat.router)

    # Serve built React SPA from frontend/dist when present (single-URL free-tier deployment!)
    dist_dir = ROOT_DIR / "frontend" / "dist"
    if dist_dir.exists() and (dist_dir / "index.html").exists():
        assets_dir = dist_dir / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        async def serve_spa(full_path: str):
            if full_path.startswith("api/"):
                from fastapi import HTTPException

                raise HTTPException(status_code=404, detail="API endpoint not found")
            candidate = (dist_dir / full_path).resolve()
            if full_path and candidate.exists() and candidate.is_file() and str(candidate).startswith(str(dist_dir.resolve())):
                return FileResponse(str(candidate))
            return FileResponse(str(dist_dir / "index.html"))

    return app


app = create_app()
