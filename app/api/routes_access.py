"""Downstream API key management and token-authenticated subscriptions."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response, status

from app.api.auth import require_admin_auth
from app.api.dependencies import get_store
from app.models.api_key import (
    ApiKey,
    ApiKeyCreate,
    ApiKeyCreated,
    ApiKeyDeleteResponse,
    ApiKeyListResponse,
    ApiKeySubscriptionToken,
    ApiKeyUpdate,
    ApiKeyUsageResponse,
    SubscriptionFormat,
)
from app.services.api_key_service import (
    ApiKeyError,
    ApiKeyLimitError,
    ApiKeyService,
)
from app.services.runtime_activity_service import RuntimeActivityService
from app.services.subscription_service import (
    CLASH_CONTENT_TYPE,
    TEXT_CONTENT_TYPE,
    collect_subscription_proxies,
    render_subscription,
)
from app.storage.sqlite_store import SQLiteStore

router = APIRouter(tags=["api-keys"], dependencies=[Depends(require_admin_auth)])
subscription_router = APIRouter(tags=["subscription"])


def get_api_key_service(store: Annotated[SQLiteStore, Depends(get_store)]) -> ApiKeyService:
    return ApiKeyService(store)


@router.get("/api-keys", response_model=ApiKeyListResponse)
async def list_api_keys(
    service: Annotated[ApiKeyService, Depends(get_api_key_service)],
) -> ApiKeyListResponse:
    return ApiKeyListResponse(items=await service.list_keys())


@router.post(
    "/api-keys",
    response_model=ApiKeyCreated,
    status_code=status.HTTP_201_CREATED,
)
async def create_api_key(
    payload: ApiKeyCreate,
    request: Request,
    service: Annotated[ApiKeyService, Depends(get_api_key_service)],
) -> ApiKeyCreated:
    try:
        created, _, _ = await service.create_key(payload)
    except ApiKeyError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    _record(request, "api_key_created", f"API key {created.name} was created.")
    return created


@router.patch("/api-keys/{key_id}", response_model=ApiKey)
async def update_api_key(
    key_id: str,
    payload: ApiKeyUpdate,
    request: Request,
    service: Annotated[ApiKeyService, Depends(get_api_key_service)],
) -> ApiKey:
    try:
        updated = await service.update_key(key_id, payload)
    except ApiKeyError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    _record(request, "api_key_updated", f"API key {updated.name} was updated.")
    return updated


@router.delete("/api-keys/{key_id}", response_model=ApiKeyDeleteResponse)
async def delete_api_key(
    key_id: str,
    request: Request,
    service: Annotated[ApiKeyService, Depends(get_api_key_service)],
) -> ApiKeyDeleteResponse:
    deleted = await service.delete_key(key_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="API key not found")
    _record(request, "api_key_deleted", f"API key {key_id} was deleted.")
    return ApiKeyDeleteResponse(id=key_id, deleted=True)


@router.post(
    "/api-keys/{key_id}/rotate-subscription",
    response_model=ApiKeySubscriptionToken,
)
async def rotate_subscription_token(
    key_id: str,
    request: Request,
    service: Annotated[ApiKeyService, Depends(get_api_key_service)],
) -> ApiKeySubscriptionToken:
    try:
        token = await service.rotate_subscription_token(key_id)
    except ApiKeyError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    _record(request, "api_key_subscription_rotated", f"Subscription token for {key_id} rotated.")
    return ApiKeySubscriptionToken(id=key_id, subscription_token=token)


@router.get("/api-keys/{key_id}/usage", response_model=ApiKeyUsageResponse)
async def get_api_key_usage(
    key_id: str,
    service: Annotated[ApiKeyService, Depends(get_api_key_service)],
) -> ApiKeyUsageResponse:
    try:
        return await service.get_usage(key_id)
    except ApiKeyError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@subscription_router.get("/subscription/{token}")
async def subscription_default(
    token: Annotated[str, Path(min_length=8, max_length=128)],
    request: Request,
    store: Annotated[SQLiteStore, Depends(get_store)],
) -> Response:
    return await _subscription_response(token, "clash", request, store)


@subscription_router.get("/subscription/{token}/{fmt}")
async def subscription_export(
    token: Annotated[str, Path(min_length=8, max_length=128)],
    fmt: SubscriptionFormat,
    request: Request,
    store: Annotated[SQLiteStore, Depends(get_store)],
) -> Response:
    return await _subscription_response(token, fmt, request, store)


async def _subscription_response(
    token: str,
    fmt: SubscriptionFormat,
    request: Request,
    store: SQLiteStore,
) -> Response:
    service = ApiKeyService(store)
    key = await service.authenticate_subscription(token)
    if key is None:
        # 404 avoids revealing whether a token merely exists but is disabled.
        raise HTTPException(status_code=404, detail="subscription not found")
    try:
        touched = await service.check_and_touch(key, subscription=True)
    except ApiKeyLimitError as exc:
        headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=exc.detail,
            headers=headers,
        ) from exc
    proxies = await collect_subscription_proxies(store, touched)
    content = render_subscription(proxies, fmt)
    if fmt == "clash":
        media_type = CLASH_CONTENT_TYPE
        filename = "proxy-pool-clash.yaml"
    elif fmt == "v2ray":
        media_type = TEXT_CONTENT_TYPE
        filename = "proxy-pool-v2ray.txt"
    else:
        media_type = TEXT_CONTENT_TYPE
        filename = "proxy-pool.txt"
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Profile-Update-Interval": "6",
            "Cache-Control": "no-store",
        },
    )


def _record(request: Request, event_type: str, message: str) -> None:
    runtime_activity: RuntimeActivityService | None = getattr(
        request.app.state, "runtime_activity", None
    )
    if runtime_activity is not None:
        runtime_activity.record_event(event_type, "info", message)
