"""Shared authentication helpers for TestClient-based tests."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models.auth import RuntimeAuthConfig
from app.services.auth_service import hash_password, save_runtime_auth
from app.storage.sqlite_store import SQLiteStore
from app.utils.time import utc_now_iso

ADMIN_USERNAME = "admin"
ADMIN_PASSWORD = "test-password-2333"


def runtime_auth_config() -> RuntimeAuthConfig:
    return RuntimeAuthConfig(
        enabled=True,
        username=ADMIN_USERNAME,
        password_hash=hash_password(ADMIN_PASSWORD),
        updated_at=utc_now_iso(),
    )


async def persist_admin(store: SQLiteStore) -> None:
    await save_runtime_auth(store, runtime_auth_config())


def install_admin(app: FastAPI) -> None:
    """Attach runtime admin credentials without touching the database."""
    app.state.auth_runtime = runtime_auth_config()


def login_admin(client: TestClient) -> None:
    response = client.post(
        "/api/auth/login",
        json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
    )
    assert response.status_code == 200, response.text


def admin_client(app: FastAPI) -> TestClient:
    """TestClient with runtime credentials and an active session cookie."""
    install_admin(app)
    client = TestClient(app)
    login_admin(client)
    return client
