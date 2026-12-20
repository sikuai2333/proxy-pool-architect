import asyncio
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from loguru import logger
from starlette.middleware.base import RequestResponseEndpoint
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.routes_access import router as access_router
from app.api.routes_access import subscription_router
from app.api.routes_auth import router as auth_router
from app.api.routes_dashboard_api import router as dashboard_api_router
from app.api.routes_health import router as health_router
from app.api.routes_metrics import router as metrics_router
from app.api.routes_proxy import router as proxy_router
from app.api.routes_runtime import router as runtime_router
from app.api.routes_stats import router as stats_router
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.scheduler import SchedulerService
from app.gateway.proxy_gateway import ProxyGateway
from app.services.auth_service import AuthService, LoginThrottle, load_runtime_auth
from app.services.geo_enrich import enrich_in_background
from app.services.geo_service import GeoResolver
from app.services.runtime_activity_service import RuntimeActivityService
from app.storage.sqlite_store import SQLiteStore

_ROOT = Path(__file__).resolve().parent.parent
_DIST_DIR = _ROOT / "dashboard" / "dist"
_LOGIN_PAGE = _ROOT / "dashboard" / "login.html"

_LOGIN_HEADERS = {
    "Cache-Control": "no-store, max-age=0",
    "Content-Security-Policy": (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' https://challenges.cloudflare.com; "
        "frame-src https://challenges.cloudflare.com; "
        "connect-src 'self' https://challenges.cloudflare.com; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: https://challenges.cloudflare.com; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Robots-Tag": "noindex, nofollow",
    "Referrer-Policy": "no-referrer",
}

_FALLBACK_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="robots" content="noindex">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>登录</title></head>
<body><main><h1>管理员登录</h1><p>登录页面资源缺失，请检查部署。</p></main></body></html>
"""

_UNAVAILABLE_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="robots" content="noindex">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>管理控制台</title></head>
<body><main><h1>管理控制台</h1><p>前端资源尚未构建。</p></main></body></html>
"""


def _login_page_response() -> HTMLResponse:
    content = (
        _LOGIN_PAGE.read_text(encoding="utf-8")
        if _LOGIN_PAGE.is_file()
        else _FALLBACK_HTML
    )
    return HTMLResponse(content=content, headers=_LOGIN_HEADERS)


def _serve_admin_asset(relative_path: str) -> FileResponse:
    assets_dir = (_DIST_DIR / "assets").resolve()
    candidate = (assets_dir / relative_path).resolve()
    try:
        candidate.relative_to(assets_dir)
    except ValueError:
        raise HTTPException(status_code=404) from None
    if not candidate.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(
        candidate,
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level, structured=settings.log_json)

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        lifespan=_lifespan,
        # Public API docs reveal the product and its internals; keep them off.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    if settings.allowed_hosts:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    if settings.gzip_minimum_size > 0:
        app.add_middleware(GZipMiddleware, minimum_size=settings.gzip_minimum_size)
    if settings.cors_allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_allowed_origins,
            allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
            allow_headers=["*"],
            allow_credentials=settings.cors_allow_credentials,
        )

    @app.middleware("http")
    async def _security_headers(
        request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    app.state.store = SQLiteStore.from_path(settings.db_path)
    app.state.runtime_activity = RuntimeActivityService(
        event_limit=settings.runtime_event_limit,
        validation_job_limit=settings.runtime_validation_job_limit,
        event_retention_seconds=settings.runtime_event_retention_seconds,
        validation_job_retention_seconds=settings.runtime_validation_job_retention_seconds,
    )
    app.state.scheduler = SchedulerService(
        settings,
        app.state.store,
        runtime_activity=app.state.runtime_activity,
    )
    app.state.metrics_enabled = settings.metrics_enabled
    app.state.login_throttle = LoginThrottle()
    # Runtime admin-auth record saved from the dashboard (loaded in lifespan).
    app.state.auth_runtime = None
    # One-time bootstrap token for the first administrator; printed in logs.
    app.state.setup_token = secrets.token_urlsafe(24)

    if settings.gateway_enabled and (
        settings.gateway_host not in {"127.0.0.1", "::1", "localhost"}
        and not (settings.gateway_username and settings.gateway_password)
    ):
        logger.warning(
            "Proxy gateway listens on {}:{} without authentication; anyone who can "
            "reach it can relay traffic through the pool. Set GATEWAY_USERNAME and "
            "GATEWAY_PASSWORD or bind it to 127.0.0.1.",
            settings.gateway_host,
            settings.gateway_port,
        )

    # --- Proxy gateway ---
    if settings.gateway_enabled:
        app.state.gateway = ProxyGateway(
            store=app.state.store,
            host=settings.gateway_host,
            port=settings.gateway_port,
            default_country=settings.gateway_default_country,
            default_scheme=settings.gateway_default_scheme,
            default_strategy=settings.gateway_default_strategy,
            block_private_targets=settings.gateway_block_private_targets,
            username=settings.gateway_username or None,
            password=settings.gateway_password or None,
        )
    else:
        app.state.gateway = None

    # --- All API routes under /api ---
    api_prefix = "/api"
    app.include_router(auth_router, prefix=api_prefix)
    app.include_router(health_router, prefix=api_prefix)
    app.include_router(subscription_router, prefix=api_prefix)
    app.include_router(access_router, prefix=api_prefix)
    app.include_router(dashboard_api_router, prefix=api_prefix)
    app.include_router(metrics_router, prefix=api_prefix)
    app.include_router(proxy_router, prefix=api_prefix)
    app.include_router(stats_router, prefix=api_prefix)
    app.include_router(runtime_router, prefix=api_prefix)

    # --- Root-level redirects for backward compatibility ---
    @app.get("/health", include_in_schema=False)
    async def health_redirect() -> RedirectResponse:
        return RedirectResponse(url="/api/health", status_code=307)

    @app.get("/metrics", include_in_schema=False)
    async def metrics_redirect() -> RedirectResponse:
        return RedirectResponse(url="/api/metrics", status_code=307)

    # --- Neutral login page and session-protected admin console ---
    async def _has_admin_session(request: Request) -> bool:
        store: SQLiteStore = request.app.state.store
        runtime = getattr(request.app.state, "auth_runtime", None)
        current_settings = get_settings()
        service = AuthService(store, current_settings, runtime)
        token = request.cookies.get(current_settings.auth_session_cookie_name)
        return await service.get_session(token) is not None

    @app.get("/", include_in_schema=False)
    async def root(request: Request) -> Response:
        if await _has_admin_session(request):
            return RedirectResponse(url="/console/", status_code=302)
        return _login_page_response()

    @app.get("/login", include_in_schema=False)
    async def login_page(request: Request) -> Response:
        if await _has_admin_session(request):
            return RedirectResponse(url="/console/", status_code=302)
        return _login_page_response()

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> Response:
        return Response(status_code=204)

    @app.get("/console", include_in_schema=False)
    async def console_redirect(request: Request) -> Response:
        if not await _has_admin_session(request):
            return RedirectResponse(url="/", status_code=302)
        return RedirectResponse(url="/console/", status_code=302)

    @app.get("/console/{path:path}", include_in_schema=False)
    async def console_spa(request: Request, path: str) -> Response:
        authenticated = await _has_admin_session(request)
        if path.startswith("assets/"):
            if not authenticated:
                raise HTTPException(status_code=404)
            return _serve_admin_asset(path[len("assets/") :])
        if not authenticated:
            return RedirectResponse(url="/", status_code=302)
        index_file = _DIST_DIR / "index.html"
        if not index_file.is_file():
            return HTMLResponse(content=_UNAVAILABLE_HTML, status_code=503)
        return FileResponse(
            index_file,
            media_type="text/html",
            headers={"Cache-Control": "no-store, max-age=0", "X-Robots-Tag": "noindex, nofollow"},
        )

    return app


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    scheduler = app.state.scheduler
    store: SQLiteStore = app.state.store

    runtime_auth = await load_runtime_auth(store)
    app.state.auth_runtime = runtime_auth
    auth_service = AuthService(store, settings, runtime_auth)
    if auth_service.setup_required:
        logger.warning(
            "No administrator account is configured. Open the login page and enter this "
            "one-time setup token to create the first administrator: {}",
            getattr(app.state, "setup_token", ""),
        )

    # Retroactively enrich existing proxies with GeoIP data (non-blocking)
    geo_task: asyncio.Task[None] | None = None
    if settings.geo_enabled:
        resolver = GeoResolver.from_settings(settings)
        if resolver is not None:
            geo_task = asyncio.create_task(enrich_in_background(app.state.store, resolver))

    scheduler.start()
    gateway: ProxyGateway | None = app.state.gateway
    if gateway is not None:
        await gateway.start()
    try:
        yield
    finally:
        if gateway is not None:
            await gateway.stop()
        await scheduler.aclose()
        if geo_task is not None and not geo_task.done():
            geo_task.cancel()
            with suppress(asyncio.CancelledError):
                await geo_task
        await store.close()


app = create_app()
