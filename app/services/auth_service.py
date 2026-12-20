from __future__ import annotations

import hashlib
import hmac
import secrets
from time import monotonic
from typing import Literal

from fastapi.security import HTTPBasicCredentials

from app.core.config import Settings
from app.models.auth import AuthMethod, AuthSession, RuntimeAuthConfig
from app.storage.sqlite_store import SQLiteStore
from app.utils.time import utc_now_iso, utc_plus_seconds_iso

LOGIN_MAX_FAILURES = 5
LOGIN_LOCK_SECONDS = 300
RUNTIME_AUTH_KV_KEY = "runtime:auth"
_PBKDF2_ITERATIONS = 240_000


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, _PBKDF2_ITERATIONS
    )
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt_hex, digest_hex = encoded.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt, int(iterations)
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


async def load_runtime_auth(store: SQLiteStore) -> RuntimeAuthConfig | None:
    raw = await store.get_kv(RUNTIME_AUTH_KV_KEY)
    if not raw:
        return None
    try:
        return RuntimeAuthConfig.model_validate_json(raw)
    except ValueError:
        return None


async def save_runtime_auth(store: SQLiteStore, config: RuntimeAuthConfig) -> None:
    await store.set_kv(RUNTIME_AUTH_KV_KEY, config.model_dump_json())


class LoginThrottle:
    """Per-client lockout after repeated failed logins (in-memory)."""

    def __init__(
        self,
        max_failures: int = LOGIN_MAX_FAILURES,
        lock_seconds: int = LOGIN_LOCK_SECONDS,
    ) -> None:
        self._max_failures = max_failures
        self._lock_seconds = lock_seconds
        self._failures: dict[str, list[float]] = {}

    def retry_after(self, client: str) -> int:
        """Seconds the client still has to wait, or 0 when it may try."""
        now = monotonic()
        recent = [t for t in self._failures.get(client, []) if now - t < self._lock_seconds]
        if recent:
            self._failures[client] = recent
        else:
            self._failures.pop(client, None)
        if len(recent) < self._max_failures:
            return 0
        return max(int(self._lock_seconds - (now - recent[0])) + 1, 1)

    def record_failure(self, client: str) -> None:
        if len(self._failures) > 10_000:
            self._failures.clear()
        self._failures.setdefault(client, []).append(monotonic())

    def record_success(self, client: str) -> None:
        self._failures.pop(client, None)


class AuthenticatedAdmin(AuthSession):
    auth_method: AuthMethod


class AuthService:
    """Mandatory admin authentication backed by runtime SQLite config or env."""

    def __init__(
        self,
        store: SQLiteStore,
        settings: Settings,
        runtime_config: RuntimeAuthConfig | None = None,
    ) -> None:
        self._store = store
        self._settings = settings
        self._runtime_config = runtime_config

    @property
    def runtime_config(self) -> RuntimeAuthConfig | None:
        return self._runtime_config

    @property
    def configured(self) -> bool:
        if self._runtime_config is not None:
            return bool(
                self._runtime_config.username.strip()
                and self._runtime_config.password_hash.strip()
            )
        return bool(
            self._settings.auth_admin_username.strip()
            and self._settings.auth_admin_password
        )

    @property
    def setup_required(self) -> bool:
        return not self.configured

    @property
    def auth_source(self) -> Literal["runtime", "env", "none"]:
        if self._runtime_config is not None and self.configured:
            return "runtime"
        if self.configured:
            return "env"
        return "none"

    @property
    def current_username(self) -> str | None:
        if self._runtime_config is not None:
            return self._runtime_config.username or None
        username = self._settings.auth_admin_username.strip()
        return username or None

    @property
    def cookie_name(self) -> str:
        return self._settings.auth_session_cookie_name

    @property
    def session_ttl_seconds(self) -> int:
        return self._settings.auth_session_ttl_seconds

    @property
    def cookie_secure(self) -> bool:
        return self._settings.auth_session_secure

    @property
    def cookie_samesite(self) -> Literal["lax", "strict", "none"]:
        return self._settings.auth_session_samesite

    def verify_admin_credentials(self, username: str, password: str) -> bool:
        if self._runtime_config is not None:
            username_ok = hmac.compare_digest(username, self._runtime_config.username)
            password_ok = verify_password(password, self._runtime_config.password_hash)
            return username_ok and password_ok
        expected_username = self._settings.auth_admin_username.strip()
        expected_password = self._settings.auth_admin_password
        if not expected_username or not expected_password:
            return False
        return hmac.compare_digest(username, expected_username) and hmac.compare_digest(
            password, expected_password
        )

    def verify_current_password(self, password: str) -> bool:
        username = self.current_username
        if not username:
            return False
        return self.verify_admin_credentials(username, password)

    def session_admin(self, session: AuthSession) -> AuthenticatedAdmin:
        return AuthenticatedAdmin(
            username=session.username,
            created_at=session.created_at,
            expires_at=session.expires_at,
            auth_method="session",
        )

    def basic_admin(self, username: str) -> AuthenticatedAdmin:
        return AuthenticatedAdmin(
            username=username,
            created_at=utc_now_iso(),
            expires_at=utc_plus_seconds_iso(self.session_ttl_seconds),
            auth_method="basic",
        )

    async def create_session(self, username: str) -> tuple[str, AuthSession]:
        token = secrets.token_urlsafe(32)
        session = AuthSession(
            username=username,
            created_at=utc_now_iso(),
            expires_at=utc_plus_seconds_iso(self.session_ttl_seconds),
        )
        await self._store.save_admin_session(
            token,
            session.model_dump_json(),
            self.session_ttl_seconds,
        )
        return token, session

    async def get_session(self, token: str | None) -> AuthSession | None:
        if not token:
            return None
        payload = await self._store.get_admin_session(token)
        if payload is None:
            return None
        try:
            return AuthSession.model_validate_json(payload)
        except ValueError:
            await self._store.delete_admin_session(token)
            return None

    async def delete_session(self, token: str | None) -> None:
        if token:
            await self._store.delete_admin_session(token)

    async def authenticate(
        self,
        *,
        cookie_token: str | None,
        credentials: HTTPBasicCredentials | None,
    ) -> AuthenticatedAdmin | None:
        session = await self.get_session(cookie_token)
        if session is not None:
            return self.session_admin(session)

        if credentials and self.verify_admin_credentials(
            credentials.username,
            credentials.password,
        ):
            return self.basic_admin(credentials.username)

        return None
