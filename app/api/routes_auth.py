from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPBasicCredentials

from app.api.auth import basic_security, get_auth_service
from app.models.auth import AuthLoginRequest, AuthStatusResponse
from app.services.auth_service import AuthService, LoginThrottle

router = APIRouter(tags=["auth"])


@router.get("/auth/session", response_model=AuthStatusResponse)
async def get_auth_session(
    request: Request,
    service: Annotated[AuthService, Depends(get_auth_service)],
    credentials: Annotated[HTTPBasicCredentials | None, Depends(basic_security)],
) -> AuthStatusResponse:
    return await service.build_status(
        cookie_token=request.cookies.get(service.cookie_name),
        credentials=credentials,
    )


@router.post("/auth/login", response_model=AuthStatusResponse)
async def login(
    payload: AuthLoginRequest,
    request: Request,
    response: Response,
    service: Annotated[AuthService, Depends(get_auth_service)],
) -> AuthStatusResponse:
    if not service.enabled:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="auth is disabled")

    throttle: LoginThrottle | None = getattr(request.app.state, "login_throttle", None)
    client = request.client.host if request.client else "unknown"
    if throttle is not None:
        retry_after = throttle.retry_after(client)
        if retry_after:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="too many failed login attempts",
                headers={"Retry-After": str(retry_after)},
            )

    if not service.verify_admin_credentials(payload.username, payload.password):
        if throttle is not None:
            throttle.record_failure(client)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid credentials",
            headers={"WWW-Authenticate": 'Basic realm="ProxyPool Architect"'},
        )

    if throttle is not None:
        throttle.record_success(client)
    token, session = await service.create_session(payload.username)
    response.set_cookie(
        key=service.cookie_name,
        value=token,
        httponly=True,
        secure=service.cookie_secure,
        samesite=service.cookie_samesite,
        max_age=service.session_ttl_seconds,
        path="/",
    )
    return AuthStatusResponse(
        enabled=True,
        authenticated=True,
        username=session.username,
        expires_at=session.expires_at,
        auth_method="session",
    )


@router.post("/auth/logout", response_model=AuthStatusResponse)
async def logout(
    request: Request,
    response: Response,
    service: Annotated[AuthService, Depends(get_auth_service)],
) -> AuthStatusResponse:
    await service.delete_session(request.cookies.get(service.cookie_name))
    response.delete_cookie(service.cookie_name, path="/")
    return AuthStatusResponse(enabled=service.enabled, authenticated=False)
