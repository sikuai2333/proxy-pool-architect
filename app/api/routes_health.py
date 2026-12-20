from fastapi import APIRouter, Request, Response, status

from app.models.health import HealthResponse
from app.services.health_service import build_health_response

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def health(request: Request, response: Response) -> HealthResponse:
    db_ok = await request.app.state.store.ping()
    payload = build_health_response(db_ok=db_ok)
    if payload.status != "ok":
        # Orchestrators (Docker healthcheck, load balancers) look at the status
        # code, so a broken database must not report 200/ok.
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return payload
