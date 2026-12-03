from typing import Literal

from app.core.config import Settings
from app.models.health import HealthResponse


def build_health_response(
    settings: Settings,
    scheduler_running: bool = False,
    db_ok: bool | None = None,
) -> HealthResponse:
    db_status: Literal["ok", "error", "unknown"]
    if db_ok is None:
        db_status = "ok" if settings.db_path else "unknown"
    else:
        db_status = "ok" if db_ok else "error"
    return HealthResponse(
        status="ok",
        app=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env,
        db_configured=bool(settings.db_path),
        db=db_status,
        scheduler="running" if scheduler_running else "stopped",
    )
