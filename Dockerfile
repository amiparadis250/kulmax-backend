# Kulmax API + worker: one image, two commands (see deploy/docker-compose.prod.yml).
#   API:    the default CMD (Uvicorn, WEB_CONCURRENCY workers, default 2)
#   Worker: python -m app.worker   (run exactly ONE)
#   Migrations are NOT run on start: deploy/deploy.sh runs `alembic upgrade head` once.

# --- build: resolve and install the locked dependencies into /opt/venv (no dev tools) ---
FROM python:3.13-slim AS build
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv
COPY --from=ghcr.io/astral-sh/uv:0.5.11 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# --- runtime: Python + the venv + the app; no uv, no build cache ---
FROM python:3.13-slim AS run
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    WEB_CONCURRENCY=2
RUN useradd --create-home --uid 10001 kulmax
WORKDIR /app
COPY --from=build /opt/venv /opt/venv
COPY --chown=kulmax alembic.ini tasks.py run.py ./
COPY --chown=kulmax migrations ./migrations
COPY --chown=kulmax app ./app
COPY --chown=kulmax scripts ./scripts
COPY --chown=kulmax seed_data ./seed_data
# Uploaded receipts (a Docker volume in production; owned by kulmax so the API can write).
RUN mkdir -p /app/uploads && chown kulmax /app/uploads
USER kulmax

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"

# Uvicorn reads the worker count from WEB_CONCURRENCY. Behind Caddy: trust its X-Forwarded-*
# headers (the API is only reachable from the Docker network, never published).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips=*"]
