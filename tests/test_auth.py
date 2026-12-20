import asyncio
import tempfile
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import Settings, get_settings
from app.main import create_app
from app.services.auth_service import load_runtime_auth
from app.services.turnstile_service import TurnstileResult, TurnstileService
from app.storage.sqlite_store import SQLiteStore
from tests.helpers import ADMIN_PASSWORD, ADMIN_USERNAME, install_admin


def make_app() -> tuple[FastAPI, SQLiteStore]:
    app = create_app()
    store = SQLiteStore(tempfile.mktemp(suffix=".db"))
    app.state.store = store
    return app, store


def restore_settings(snapshot: Settings) -> None:
    settings = get_settings()
    for field, value in snapshot.model_dump().items():
        setattr(settings, field, value)


def test_session_reports_setup_required_when_unconfigured() -> None:
    app, _ = make_app()
    client = TestClient(app)  # type: ignore[arg-type]

    response = client.get("/api/auth/session")

    assert response.status_code == 200
    assert response.json() == {
        "authenticated": False,
        "username": None,
        "expires_at": None,
        "auth_method": None,
        "setup_required": True,
        "turnstile_enabled": False,
        "turnstile_site_key": None,
    }


def test_setup_creates_first_admin_and_session() -> None:
    app, store = make_app()
    token = app.state.setup_token  # type: ignore[attr-defined]
    client = TestClient(app)  # type: ignore[arg-type]

    wrong = client.post(
        "/api/auth/setup",
        json={
            "setup_token": "wrong-token",
            "username": "admin",
            "password": "long-password-1",
        },
    )
    assert wrong.status_code == 400

    short = client.post(
        "/api/auth/setup",
        json={"setup_token": token, "username": "admin", "password": "short"},
    )
    assert short.status_code == 422

    created = client.post(
        "/api/auth/setup",
        json={
            "setup_token": token,
            "username": "admin",
            "password": "long-password-1",
        },
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["authenticated"] is True
    assert body["setup_required"] is False
    assert "admin_session=" in created.headers["set-cookie"]
    assert app.state.setup_token is None  # type: ignore[attr-defined]

    session = client.get("/api/auth/session")
    assert session.json()["authenticated"] is True
    assert session.json()["username"] == "admin"

    again = client.post(
        "/api/auth/setup",
        json={
            "setup_token": token,
            "username": "other",
            "password": "long-password-2",
        },
    )
    assert again.status_code == 409

    persisted = asyncio.run(load_runtime_auth(store))
    assert persisted is not None and persisted.username == "admin"
    assert "long-password-1" not in persisted.password_hash

    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/stats").status_code == 401
    login = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "long-password-1"},
    )
    assert login.status_code == 200
    assert client.get("/api/stats").status_code == 200


def test_login_is_required_for_admin_apis_and_console() -> None:
    app, _ = make_app()
    install_admin(app)  # type: ignore[arg-type]
    client = TestClient(app)  # type: ignore[arg-type]

    for path in (
        "/api/settings",
        "/api/stats",
        "/api/config/export",
        "/api/api-keys",
        "/api/sources",
        "/api/rules",
        "/api/proxy",
        "/api/proxy/options",
        "/api/events",
    ):
        assert client.get(path).status_code == 401, path

    login = client.post(
        "/api/auth/login",
        json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
    )
    assert login.status_code == 200
    assert "admin_session=" in login.headers["set-cookie"]
    assert client.get("/api/settings").status_code == 200
    assert client.get("/api/proxy/options").status_code == 200

    logout = client.post("/api/auth/logout")
    assert logout.status_code == 200
    assert logout.json()["authenticated"] is False
    assert client.get("/api/settings").status_code == 401


def test_basic_auth_allows_api_access() -> None:
    app, _ = make_app()
    install_admin(app)  # type: ignore[arg-type]
    client = TestClient(app)  # type: ignore[arg-type]

    ok = client.get("/api/stats", auth=(ADMIN_USERNAME, ADMIN_PASSWORD))
    assert ok.status_code == 200
    assert "total" in ok.json()

    bad = client.get("/api/stats", auth=(ADMIN_USERNAME, "wrong-password"))
    assert bad.status_code == 401
    assert "ProxyPool" not in bad.headers.get("www-authenticate", "")


def test_env_credentials_work_without_runtime_config() -> None:
    settings = get_settings()
    original = settings.model_copy(deep=True)
    settings.auth_admin_username = "env-admin"
    settings.auth_admin_password = "env-password-2333"
    try:
        app, _ = make_app()
        client = TestClient(app)  # type: ignore[arg-type]
        session = client.get("/api/auth/session").json()
        assert session["setup_required"] is False
        login = client.post(
            "/api/auth/login",
            json={"username": "env-admin", "password": "env-password-2333"},
        )
        assert login.status_code == 200
        security = client.get("/api/settings/security")
        assert security.status_code == 200
        assert security.json()["auth_source"] == "env"
        assert security.json()["configured"] is True
    finally:
        restore_settings(original)


def test_login_throttle_after_repeated_failures() -> None:
    app, _ = make_app()
    install_admin(app)  # type: ignore[arg-type]
    client = TestClient(app)  # type: ignore[arg-type]
    for _ in range(5):
        response = client.post(
            "/api/auth/login",
            json={"username": ADMIN_USERNAME, "password": "wrong-password"},
        )
        assert response.status_code == 401
    locked = client.post(
        "/api/auth/login",
        json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
    )
    assert locked.status_code == 429
    assert "Retry-After" in locked.headers


def test_turnstile_is_enforced_on_login(monkeypatch) -> None:
    settings = get_settings()
    original = settings.model_copy(deep=True)
    settings.turnstile_enabled = True
    settings.turnstile_site_key = "site-key"
    settings.turnstile_secret_key = "secret-key"
    seen: list[tuple[str | None, str | None]] = []

    async def fake_verify(
        self: TurnstileService,
        token: str | None,
        *,
        remote_ip: str | None = None,
        expected_action: str | None = None,
    ) -> TurnstileResult:
        seen.append((token, expected_action))
        return TurnstileResult(ok=token == "good-token")

    monkeypatch.setattr(TurnstileService, "verify", fake_verify)
    try:
        app, _ = make_app()
        install_admin(app)  # type: ignore[arg-type]
        client = TestClient(app)  # type: ignore[arg-type]

        session = client.get("/api/auth/session").json()
        assert session["turnstile_enabled"] is True
        assert session["turnstile_site_key"] == "site-key"

        missing = client.post(
            "/api/auth/login",
            json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
        )
        assert missing.status_code == 400
        assert client.get("/api/stats").status_code == 401

        bad = client.post(
            "/api/auth/login",
            json={
                "username": ADMIN_USERNAME,
                "password": ADMIN_PASSWORD,
                "turnstile_token": "bad-token",
            },
        )
        assert bad.status_code == 400

        good = client.post(
            "/api/auth/login",
            json={
                "username": ADMIN_USERNAME,
                "password": ADMIN_PASSWORD,
                "turnstile_token": "good-token",
            },
        )
        assert good.status_code == 200
        assert client.get("/api/stats").status_code == 200
        assert seen[-1][1] == "login"
        assert seen[-1][0] == "good-token"
    finally:
        restore_settings(original)


def test_public_surface_is_hidden_before_login() -> None:
    app, _ = make_app()
    install_admin(app)  # type: ignore[arg-type]
    client = TestClient(app)  # type: ignore[arg-type]

    login_page = client.get("/")
    assert login_page.status_code == 200
    assert "text/html" in login_page.headers["content-type"]
    html = login_page.text
    assert "proxy" not in html.lower()
    assert "代理" not in html
    assert "ProxyPool" not in html
    assert "content-security-policy" in login_page.headers
    assert login_page.headers["x-robots-tag"] == "noindex, nofollow"
    assert "console/assets" not in html

    assert client.get("/login").status_code == 200

    console_redirect = client.get("/console/", follow_redirects=False)
    assert console_redirect.status_code == 302
    assert console_redirect.headers["location"] == "/"
    assert client.get("/console/assets/index.js").status_code == 404
    assert client.get("/console/overview", follow_redirects=False).status_code == 302

    for hidden in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(hidden).status_code == 404, hidden

    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}

    session = client.get("/api/auth/session")
    assert session.status_code == 200
    assert "proxy" not in session.text.lower()

    login = client.post(
        "/api/auth/login",
        json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
    )
    assert login.status_code == 200
    authed_root = client.get("/", follow_redirects=False)
    assert authed_root.status_code == 302
    assert authed_root.headers["location"] == "/console/"
    console = client.get("/console/")
    assert console.status_code in {200, 503}
    if console.status_code == 200:
        assert "text/html" in console.headers["content-type"]


def test_turnstile_service_verifies_and_fails_closed(monkeypatch) -> None:
    settings = Settings(
        _env_file=None,
        turnstile_enabled=True,
        turnstile_site_key="site",
        turnstile_secret_key="secret",
        turnstile_expected_hostname="admin.example.com",
    )
    service = TurnstileService(settings)
    payloads: list[dict[str, str]] = []

    class FakeResponse:
        def __init__(self, status_code: int, body: object) -> None:
            self.status_code = status_code
            self._body = body

        def json(self) -> object:
            return self._body

    async def fake_post(self, url, *, data=None, headers=None):  # type: ignore[no-untyped-def]
        payloads.append(dict(data or {}))
        return current_response

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    current_response = FakeResponse(
        200,
        {"success": True, "hostname": "admin.example.com", "action": "login"},
    )
    ok = asyncio.run(
        service.verify("token-1", remote_ip="1.2.3.4", expected_action="login")
    )
    assert ok.ok is True
    assert payloads[-1]["secret"] == "secret"
    assert payloads[-1]["response"] == "token-1"
    assert payloads[-1]["remoteip"] == "1.2.3.4"

    current_response = FakeResponse(200, {"success": True, "hostname": "evil.example"})
    mismatch = asyncio.run(service.verify("token-1", expected_action="login"))
    assert mismatch.ok is False

    current_response = FakeResponse(
        200,
        {"success": False, "error-codes": ["invalid-input-response"]},
    )
    failed = asyncio.run(service.verify("token-1"))
    assert failed.ok is False
    assert "invalid-input-response" in failed.error_codes

    async def raise_error(self, url, *, data=None, headers=None):  # type: ignore[no-untyped-def]
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx.AsyncClient, "post", raise_error)
    unavailable = asyncio.run(service.verify("token-1"))
    assert unavailable.ok is False and unavailable.unavailable is True

    disabled = TurnstileService(Settings(_env_file=None))
    assert asyncio.run(disabled.verify(None)).ok is True


def test_login_page_source_file_is_neutral() -> None:
    path = Path(__file__).resolve().parent.parent / "dashboard" / "login.html"
    html = path.read_text(encoding="utf-8")
    assert "proxy" not in html.lower()
    assert "代理" not in html
