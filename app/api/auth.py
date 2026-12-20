from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from app.core.config import get_settings
from app.models.api_key import ProxyAccessContext
from app.models.auth import RuntimeAuthConfig
from app.services.api_key_service import ApiKeyLimitError, ApiKeyService
from app.services.auth_service import AuthenticatedAdmin, AuthService, LoginThrottle
from app.storage.sqlite_store import SQLiteStore

basic_security = HTTPBasic(auto_error=False)
_AUTH_REALM = 'Basic realm="Admin"'


def get_auth_service(request: Request) -> AuthService:
    store: SQLiteStore = request.app.state.store
    runtime_config: RuntimeAuthConfig | None = getattr(request.app.state, "auth_runtime", None)
    return AuthService(
        store=store,
        settings=get_settings(),
        runtime_config=runtime_config,
    )


def _unauthorized_exception() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="authentication required",
        headers={"WWW-Authenticate": _AUTH_REALM},
    )


def _throttle_for(request: Request) -> tuple[LoginThrottle | None, str]:
    throttle: LoginThrottle | None = getattr(request.app.state, "login_throttle", None)
    client = request.client.host if request.client else "unknown"
    return throttle, client


async def authenticate_request(
    request: Request,
    service: AuthService,
    credentials: HTTPBasicCredentials | None,
) -> AuthenticatedAdmin | None:
    """Authenticate via session cookie or HTTP Basic, throttling Basic guesses.

    Returns ``None`` when unauthenticated; raises HTTP 429 when the client is
    locked out after repeated failures.
    """
    session = await service.get_session(request.cookies.get(service.cookie_name))
    if session is not None:
        return service.session_admin(session)

    if credentials is None:
        return None

    throttle, client = _throttle_for(request)
    if throttle is not None:
        retry_after = throttle.retry_after(client)
        if retry_after:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="too many failed login attempts",
                headers={"Retry-After": str(retry_after)},
            )

    if service.verify_admin_credentials(credentials.username, credentials.password):
        if throttle is not None:
            throttle.record_success(client)
        return service.basic_admin(credentials.username)

    if throttle is not None:
        throttle.record_failure(client)
    return None


async def require_admin_auth(
    request: Request,
    service: Annotated[AuthService, Depends(get_auth_service)],
    credentials: Annotated[HTTPBasicCredentials | None, Depends(basic_security)],
) -> AuthenticatedAdmin:
    authenticated = await authenticate_request(request, service, credentials)
    if authenticated is None:
        raise _unauthorized_exception()
    return authenticated


def get_api_key_service(request: Request) -> ApiKeyService:
    store: SQLiteStore = request.app.state.store
    return ApiKeyService(store)


def extract_api_key(request: Request) -> str | None:
    """Read a downstream API key from ``X-API-Key`` or a Bearer token."""
    header = request.headers.get("x-api-key")
    if header and header.strip():
        return header.strip()
    authorization = request.headers.get("authorization", "")
    scheme, _, param = authorization.partition(" ")
    if scheme.lower() == "bearer" and param.strip():
        return param.strip()
    return None


async def require_proxy_access(
    request: Request,
    service: Annotated[AuthService, Depends(get_auth_service)],
    key_service: Annotated[ApiKeyService, Depends(get_api_key_service)],
    credentials: Annotated[HTTPBasicCredentials | None, Depends(basic_security)],
) -> ProxyAccessContext:
    """Allow an admin (session/Basic) or a downstream API key.

    There is no anonymous fallback: admin authentication is always required
    for the dashboard and admin APIs.
    """
    raw_key = extract_api_key(request)
    authenticated = await authenticate_request(request, service, credentials)
    if authenticated is not None:
        return ProxyAccessContext(
            admin_username=authenticated.username,
            auth_method=authenticated.auth_method,
        )
    if raw_key is None:
        raise _unauthorized_exception()

    key = await key_service.authenticate_api_key(raw_key)
    if key is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid API key",
            headers={"WWW-Authenticate": 'Bearer realm="Admin"'},
        )
    try:
        touched = await key_service.check_and_touch(key)
    except ApiKeyLimitError as exc:
        headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=exc.detail,
            headers=headers,
        ) from exc
    return ProxyAccessContext(api_key=touched, auth_method="api_key")
