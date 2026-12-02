# FundFlow AI — backend image (monorepo-aware)
#
# This Dockerfile is used by Railway (railway.json → dockerfilePath:
# "Dockerfile"). The application source lives under `backend/`, so
# the Dockerfile adjusts paths to match the monorepo layout while
# preserving the Railway-style entrypoint contract:
#   - Listens on 0.0.0.0:$PORT (Railway injects PORT)
#   - Health check at /api/health
#   - Single-worker uvicorn for SQLite safety

FROM python:3.12-slim

# Avoid bytecode (.pyc) and force unbuffered stdout so logs are
# visible in Railway's deploy logs.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app/backend

# Install dependencies first — this layer is cached as long as
# backend/requirements.txt doesn't change.
COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# Copy the rest of the backend source (main.py, app/, etc.).
COPY backend/ ./

# Default data location inside the container. Override at runtime via
# the FUNDFLOW_DATA_DIR env var (Railway: Settings → Variables).
ENV FUNDFLOW_DATA_DIR=/data

# Uvicorn listens on this port. Railway injects $PORT automatically.
# Fall back to 8000 for local Docker.
ENV PORT=8000

EXPOSE 8000

# `ENVIRONMENT=production` disables the file-watcher reload and silences
# DEBUG-level SQL echo.
ENV ENVIRONMENT=production

# Health check — Railway uses this to confirm the service is up.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:'+__import__('os').environ.get('PORT','8000')+'/api/health', timeout=3).read()" || exit 1

# Single worker for SQLite safety. Increase only after migrating to
# PostgreSQL or after enabling WAL mode + connection pooling.
# Use the SHELL form (not the JSON array "exec" form) so the shell
# performs variable expansion on $PORT.
CMD uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1
