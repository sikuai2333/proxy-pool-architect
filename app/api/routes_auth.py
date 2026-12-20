import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPBasicCredentials

from app.api.auth import authenticate_request, basic_security, get_auth_service
from app.core.config import get_settings
from app.models.auth import (
    AuthLoginRequest,
    AuthSetupRequest,
    AuthStatusResponse,
    RuntimeAuthConfig,
)
from app.services.auth_service import (
    AuthenticatedAdmin,
    AuthService,
    LoginThrottle,
    hash_password,
    save_runtime_auth,
)
from app.services.turnstile_service import TurnstileService
from app.storage.sqlite_store import SQLiteStore
from app.utils.time import utc_now_iso

router = APIRouter(tags=["auth"])


def get_turnstile_service() -> TurnstileService:
    return TurnstileService(get_settings())


def _status(
    service: AuthService,
    authenticated: AuthenticatedAdmin | None = None,
) -> AuthStatusResponse:
    settings = get_settings()
    turnstile_enabled = bool(settings.turnstile_enabled)
    return AuthStatusResponse(
        authenticated=authenticated is not None,
        username=authenticated.username if authenticated is not None else None,
        expires_at=authenticated.expires_at if authenticated is not None else None,
        auth_method=authenticated.auth_method if authenticated is not None else None,
        setup_required=service.setup_required,
        turnstile_enabled=turnstile_enabled,
        turnstile_site_key=(
            settings.turnstile_site_key.strip() if turnstile_enabled else None
        ),
    )


def _client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _check_throttle(request: Request) -> LoginThrottle | None:
    throttle: LoginThrottle | None = getattr(request.app.state, "login_throttle", None)
    if throttle is not None:
        retry_after = throttle.retry_after(_client_key(request))
        if retry_after:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="too many failed login attempts",
                headers={"Retry-After": str(retry_after)},
            )
    return throttle


def _set_session_cookie(response: Response, service: AuthService, token: str) -> None:
    response.set_cookie(
        key=service.cookie_name,
        value=token,
        httponly=True,
        secure=service.cookie_secure,
        samesite=service.cookie_samesite,
        max_age=service.session_ttl_seconds,
        path="/",
    )


def _clear_session_cookie(response: Response, service: AuthService) -> None:
    response.delete_cookie(
        key=service.cookie_name,
        path="/",
        secure=service.cookie_secure,
        httponly=True,
        samesite=service.cookie_samesite,
    )


async def _verify_turnstile(
    turnstile: TurnstileService,
    request: Request,
    token: str | None,
    *,
    expected_action: str,
    throttle: LoginThrottle | None,
) -> None:
    result = await turnstile.verify(
        token,
        remote_ip=request.client.host if request.client else None,
        expected_action=expected_action,
    )
    if result.ok:
        return
    if throttle is not None:
        throttle.record_failure(_client_key(request))
    if result.unavailable:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="verification unavailable",
        )
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="verification failed",
    )


@router.get("/auth/session", response_model=AuthStatusResponse)
async def get_auth_session(
    request: Request,
    service: Annotated[AuthService, Depends(get_auth_service)],
    credentials: Annotated[HTTPBasicCredentials | None, Depends(basic_security)],
) -> AuthStatusResponse:
    authenticated: AuthenticatedAdmin | None
    try:
        authenticated = await authenticate_request(request, service, credentials)
    except HTTPException as exc:
        if exc.status_code != status.HTTP_429_TOO_MANY_REQUESTS:
            raise
        # Locked-out Basic credentials must not be verified; report as signed out.
        authenticated = None
    return _status(service, authenticated)


@router.post("/auth/login", response_model=AuthStatusResponse)
async def login(
    payload: AuthLoginRequest,
    request: Request,
    response: Response,
    service: Annotated[AuthService, Depends(get_auth_service)],
    turnstile: Annotated[TurnstileService, Depends(get_turnstile_service)],
) -> AuthStatusResponse:
    throttle = _check_throttle(request)
    if service.setup_required:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="administrator account is not configured",
        )

    await _verify_turnstile(
        turnstile,
        request,
        payload.turnstile_token,
        expected_action="login",
        throttle=throttle,
    )

    username = payload.username.strip()
    if not service.verify_admin_credentials(username, payload.password):
        if throttle is not None:
            throttle.record_failure(_client_key(request))
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid credentials",
        )

    if throttle is not None:
        throttle.record_success(_client_key(request))
    token, session = await service.create_session(username)
    _set_session_cookie(response, service, token)
    return _status(
        service,
        AuthenticatedAdmin(
            username=session.username,
            created_at=session.created_at,
            expires_at=session.expires_at,
            auth_method="session",
        ),
    )


@router.post("/auth/setup", response_model=AuthStatusResponse)
async def setup_admin(
    payload: AuthSetupRequest,
    request: Request,
    response: Response,
    service: Annotated[AuthService, Depends(get_auth_service)],
    turnstile: Annotated[TurnstileService, Depends(get_turnstile_service)],
) -> AuthStatusResponse:
    if not service.setup_required:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="administrator account already exists",
        )
    throttle = _check_throttle(request)

    expected_token: str | None = getattr(request.app.state, "setup_token", None)
    if not expected_token:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="setup is not available",
        )
    if not hmac.compare_digest(payload.setup_token.strip(), expected_token):
        if throttle is not None:
            throttle.record_failure(_client_key(request))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="invalid setup token",
        )

    await _verify_turnstile(
        turnstile,
        request,
        payload.turnstile_token,
        expected_action="setup",
        throttle=throttle,
    )

    username = payload.username.strip()
    if not username:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="username is required",
        )

    config = RuntimeAuthConfig(
        enabled=True,
        username=username,
        password_hash=hash_password(payload.password),
        updated_at=utc_now_iso(),
    )
    store: SQLiteStore = request.app.state.store
    await save_runtime_auth(store, config)
    request.app.state.auth_runtime = config
    request.app.state.setup_token = None
    if throttle is not None:
        throttle.record_success(_client_key(request))

    token, session = await service.create_session(username)
    _set_session_cookie(response, service, token)
    fresh_service = AuthService(store, get_settings(), config)
    return _status(
        fresh_service,
        AuthenticatedAdmin(
            username=session.username,
            created_at=session.created_at,
            expires_at=session.expires_at,
            auth_method="session",
        ),
    )


@router.post("/auth/logout", response_model=AuthStatusResponse)
async def logout(
    request: Request,
    response: Response,
    service: Annotated[AuthService, Depends(get_auth_service)],
) -> AuthStatusResponse:
    await service.delete_session(request.cookies.get(service.cookie_name))
    _clear_session_cookie(response, service)
    return _status(service, None)
