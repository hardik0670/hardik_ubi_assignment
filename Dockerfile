# Multi-stage Dockerfile — compatible with Hugging Face Spaces (port 7860, 16 GB RAM Free),
# Render Free, Railway, Fly.io, and local Docker Compose.

# ---------- Stage 1: Build React SPA ----------
FROM node:20-alpine AS frontend-builder
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm ci || npm install
COPY frontend/ ./
RUN npm run build

# ---------- Stage 2: Python API + Worker + Tesseract OCR ----------
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_HOST=0.0.0.0 \
    APP_PORT=7860 \
    RUN_IN_PROCESS_WORKER=true

# System deps: Tesseract OCR fallback + English data + image libs
RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    tesseract-ocr-eng \
    libgl1 \
    libglib2.0-0 \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r backend/requirements.txt

COPY backend/ ./backend/
COPY --from=frontend-builder /web/dist ./frontend/dist
COPY demo_fixtures/ ./demo_fixtures/

# Hugging Face Spaces runs as non-root UID 1000
RUN useradd -m -u 1000 user && mkdir -p /app/data && chown -R user:user /app
USER user

WORKDIR /app/backend
EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -f http://127.0.0.1:${PORT:-${APP_PORT:-7860}}/api/health || exit 1

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-${APP_PORT:-7860}}"]
