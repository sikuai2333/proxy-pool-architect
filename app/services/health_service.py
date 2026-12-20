from app.models.health import HealthResponse


def build_health_response(*, db_ok: bool | None = None) -> HealthResponse:
    return HealthResponse(status="ok" if db_ok is not False else "error")
