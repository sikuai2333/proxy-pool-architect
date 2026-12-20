# ── build frontend ─────────────────────────────────────────────
FROM node:20.18.1-slim AS frontend
WORKDIR /build
# pnpm is pinned by package.json's packageManager field + pnpm-lock.yaml.
RUN corepack enable && corepack prepare pnpm@10.33.0 --activate
COPY dashboard/package.json dashboard/pnpm-lock.yaml ./
# "--no-dir" is not a pnpm option; pnpm 10 aborts with
# 'The "paths[0]" argument must be of type string', which broke this stage.
RUN pnpm install --frozen-lockfile
COPY dashboard/ ./
# The dashboard is served by the backend itself, so it talks to the real API
# on the same origin. (Without these the build used to ship mock data.)
ENV VITE_DASHBOARD_DATA_MODE=live
ENV VITE_API_BASE_URL=/api
RUN pnpm build

# ── runtime ────────────────────────────────────────────────────
FROM python:3.11.11-slim AS runtime
WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Run as an unprivileged, fixed-UID user so bind mounts and backups are
# predictable. 10001 is also referenced by compose.yaml.
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app

# Runtime dependencies are pinned by requirements.lock (exported from uv.lock).
COPY requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock

COPY app/ app/
COPY config/ config/
COPY dashboard/login.html dashboard/login.html
COPY --from=frontend /build/dist dashboard/dist
RUN mkdir -p /app/data && chown -R app:app /app/data

ENV APP_HOST=0.0.0.0 \
    APP_PORT=8000 \
    DB_PATH=/app/data/proxy_pool.db \
    SCHEDULER_ENABLED=true \
    PROVIDER_SOURCE_CATALOG_ENABLED=true

USER 10001:10001

EXPOSE 8000
VOLUME ["/app/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
