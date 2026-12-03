# ── build frontend ─────────────────────────────────────────────
FROM node:20-slim AS frontend
WORKDIR /build
COPY dashboard/package.json dashboard/pnpm-lock.yaml ./
# "--no-dir" is not a pnpm option; pnpm 10 aborts with
# 'The "paths[0]" argument must be of type string', which broke this stage.
RUN corepack enable pnpm && pnpm install --frozen-lockfile
COPY dashboard/ ./
# The dashboard is served by the backend itself, so it talks to the real API
# on the same origin. (Without these the build used to ship mock data.)
ENV VITE_DASHBOARD_DATA_MODE=live
ENV VITE_API_BASE_URL=/api
RUN pnpm build

# ── runtime ────────────────────────────────────────────────────
FROM python:3.11-slim
WORKDIR /app

COPY pyproject.toml ./
COPY app/ app/
RUN pip install --no-cache-dir . && rm -rf /tmp/pip-*

COPY config/ config/
COPY --from=frontend /build/dist dashboard/dist
RUN mkdir -p /app/data

ENV APP_HOST=0.0.0.0
ENV APP_PORT=8000
ENV DB_PATH=/app/data/proxy_pool.db
ENV SCHEDULER_ENABLED=true
# Collect from the maintained public lists in config/github_proxy_sources.yaml.
ENV PROVIDER_SOURCE_CATALOG_ENABLED=true
ENV PYTHONUNBUFFERED=1

EXPOSE 8000
VOLUME ["/app/data"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
