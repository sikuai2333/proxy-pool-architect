"""Dashboard-managed runtime configuration: fetch sources, rules, admin auth."""

from __future__ import annotations

import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import ValidationError

from app.api.auth import require_admin_auth
from app.api.dependencies import get_runtime_activity, get_store
from app.core.config import get_settings
from app.models.auth import (
    RuntimeAuthConfig,
    SecuritySettingsResponse,
    SecuritySettingsUpdate,
)
from app.models.cleanup import CleanupRunResponse, CleanupSettings
from app.models.fetch_source import (
    FetchSource,
    FetchSourceCreate,
    FetchSourceDeleteResponse,
    FetchSourceListResponse,
    FetchSourceRunResponse,
    FetchSourceUpdate,
)
from app.models.rule import (
    ProxyRule,
    ProxyRuleCreate,
    ProxyRuleDeleteResponse,
    ProxyRuleListResponse,
    ProxyRuleUpdate,
    RuleTestRequest,
    RuleTestResponse,
    SelectionPolicy,
)
from app.models.source_health import SourceHealthListResponse
from app.models.transfer import (
    ConfigExportFormat,
    ConfigImportRequest,
    ConfigImportResponse,
)
from app.services.auth_service import AuthService, hash_password, save_runtime_auth
from app.services.cleanup_service import (
    CleanupService,
    load_cleanup_settings,
    save_cleanup_settings,
)
from app.services.config_service import (
    ConfigTransferError,
    export_config,
    import_config,
)
from app.services.rule_service import (
    load_selection_policy,
    run_rule_test,
    save_selection_policy,
)
from app.services.runtime_activity_service import RuntimeActivityService
from app.services.source_health_service import SourceHealthService
from app.services.source_service import FetchSourceService, SourceError
from app.storage.sqlite_store import SQLiteStore
from app.utils.time import utc_now_iso

router = APIRouter(tags=["runtime-config"], dependencies=[Depends(require_admin_auth)])


def get_source_service(
    store: Annotated[SQLiteStore, Depends(get_store)],
    runtime_activity: Annotated[RuntimeActivityService, Depends(get_runtime_activity)],
) -> FetchSourceService:
    return FetchSourceService(
        store=store,
        settings=get_settings(),
        runtime_activity=runtime_activity,
    )


# ---------------------------------------------------------------------------
# Fetch sources
# ---------------------------------------------------------------------------


@router.get("/sources", response_model=FetchSourceListResponse)
async def list_sources(
    service: Annotated[FetchSourceService, Depends(get_source_service)],
) -> FetchSourceListResponse:
    return FetchSourceListResponse(items=await service.list_sources())


@router.post(
    "/sources",
    response_model=FetchSource,
    status_code=status.HTTP_201_CREATED,
)
async def create_source(
    payload: FetchSourceCreate,
    service: Annotated[FetchSourceService, Depends(get_source_service)],
) -> FetchSource:
    try:
        return await service.create_source(payload)
    except SourceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.patch("/sources/{source_id}", response_model=FetchSource)
async def update_source(
    source_id: str,
    payload: FetchSourceUpdate,
    service: Annotated[FetchSourceService, Depends(get_source_service)],
) -> FetchSource:
    try:
        return await service.update_source(source_id, payload)
    except SourceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.delete("/sources/{source_id}", response_model=FetchSourceDeleteResponse)
async def delete_source(
    source_id: str,
    service: Annotated[FetchSourceService, Depends(get_source_service)],
) -> FetchSourceDeleteResponse:
    try:
        deleted = await service.delete_source(source_id)
    except SourceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="fetch source not found")
    return FetchSourceDeleteResponse(id=source_id, deleted=True)


@router.post("/sources/{source_id}/run", response_model=FetchSourceRunResponse)
async def run_source(
    source_id: str,
    service: Annotated[FetchSourceService, Depends(get_source_service)],
) -> FetchSourceRunResponse:
    try:
        return await service.run_source(source_id)
    except SourceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Selection rules
# ---------------------------------------------------------------------------


@router.get("/rules", response_model=ProxyRuleListResponse)
async def list_rules(
    store: Annotated[SQLiteStore, Depends(get_store)],
) -> ProxyRuleListResponse:
    return ProxyRuleListResponse(items=await store.list_proxy_rules())


@router.post(
    "/rules",
    response_model=ProxyRule,
    status_code=status.HTTP_201_CREATED,
)
async def create_rule(
    payload: ProxyRuleCreate,
    request: Request,
    store: Annotated[SQLiteStore, Depends(get_store)],
) -> ProxyRule:
    now = utc_now_iso()
    rule = ProxyRule(
        id=f"rule-{secrets.token_hex(6)}",
        created_at=now,
        updated_at=now,
        **payload.model_dump(),
    )
    await store.save_proxy_rule(rule)
    _record(request, "proxy_rule_created", f"Selection rule {rule.name} was created.")
    return rule


@router.patch("/rules/{rule_id}", response_model=ProxyRule)
async def update_rule(
    rule_id: str,
    payload: ProxyRuleUpdate,
    request: Request,
    store: Annotated[SQLiteStore, Depends(get_store)],
) -> ProxyRule:
    current = await store.get_proxy_rule(rule_id)
    if current is None:
        raise HTTPException(status_code=404, detail="rule not found")
    changes = payload.model_dump(exclude_unset=True)
    merged = {**current.model_dump(), **changes}
    try:
        validated = ProxyRuleCreate.model_validate(
            {key: merged[key] for key in ProxyRuleCreate.model_fields}
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors(include_url=False)) from exc
    updated = current.model_copy(
        update={**validated.model_dump(), "updated_at": utc_now_iso()}
    )
    await store.save_proxy_rule(updated)
    _record(request, "proxy_rule_updated", f"Selection rule {updated.name} was updated.")
    return updated


@router.delete("/rules/{rule_id}", response_model=ProxyRuleDeleteResponse)
async def delete_rule(
    rule_id: str,
    request: Request,
    store: Annotated[SQLiteStore, Depends(get_store)],
) -> ProxyRuleDeleteResponse:
    deleted = await store.delete_proxy_rule(rule_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="rule not found")
    _record(request, "proxy_rule_deleted", f"Selection rule {rule_id} was deleted.")
    return ProxyRuleDeleteResponse(id=rule_id, deleted=True)


@router.post("/rules/test", response_model=RuleTestResponse)
async def test_rules(
    payload: RuleTestRequest,
    store: Annotated[SQLiteStore, Depends(get_store)],
) -> RuleTestResponse:
    return await run_rule_test(store, payload)


# ---------------------------------------------------------------------------
# Source health
# ---------------------------------------------------------------------------


@router.get("/source-health", response_model=SourceHealthListResponse)
async def list_source_health(
    store: Annotated[SQLiteStore, Depends(get_store)],
) -> SourceHealthListResponse:
    service = SourceHealthService(store, get_settings())
    return SourceHealthListResponse(items=await service.list_health())


# ---------------------------------------------------------------------------
# Selection policy (per-source score weights)
# ---------------------------------------------------------------------------


@router.get("/settings/selection", response_model=SelectionPolicy)
async def get_selection_settings(
    store: Annotated[SQLiteStore, Depends(get_store)],
) -> SelectionPolicy:
    return await load_selection_policy(store)


@router.put("/settings/selection", response_model=SelectionPolicy)
async def update_selection_settings(
    payload: SelectionPolicy,
    request: Request,
    store: Annotated[SQLiteStore, Depends(get_store)],
) -> SelectionPolicy:
    await save_selection_policy(store, payload)
    _record(request, "selection_policy_updated", "Source weights were updated.")
    return payload


# ---------------------------------------------------------------------------
# Cleanup policy
# ---------------------------------------------------------------------------


@router.get("/settings/cleanup", response_model=CleanupSettings)
async def get_cleanup_settings(
    store: Annotated[SQLiteStore, Depends(get_store)],
) -> CleanupSettings:
    return await load_cleanup_settings(store, get_settings())


@router.put("/settings/cleanup", response_model=CleanupSettings)
async def update_cleanup_settings(
    payload: CleanupSettings,
    request: Request,
    store: Annotated[SQLiteStore, Depends(get_store)],
) -> CleanupSettings:
    await save_cleanup_settings(store, payload)
    _record(request, "cleanup_settings_updated", "Cleanup policy was updated.")
    return payload


@router.post("/settings/cleanup/run", response_model=CleanupRunResponse)
async def run_cleanup_now(
    request: Request,
    store: Annotated[SQLiteStore, Depends(get_store)],
) -> CleanupRunResponse:
    policy = await load_cleanup_settings(store, get_settings())
    result = await CleanupService(store, policy).run()
    _record(request, "cleanup_run", f"Cleanup removed {result.total_removed} proxies.")
    return result


# ---------------------------------------------------------------------------
# Configuration export / import
# ---------------------------------------------------------------------------


@router.get("/config/export")
async def export_runtime_config(
    store: Annotated[SQLiteStore, Depends(get_store)],
    export_format: Annotated[ConfigExportFormat, Query(alias="format")] = "json",
) -> Response:
    content, media_type, filename = await export_config(
        store, get_settings(), export_format
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/config/import", response_model=ConfigImportResponse)
async def import_runtime_config(
    payload: ConfigImportRequest,
    request: Request,
    store: Annotated[SQLiteStore, Depends(get_store)],
) -> ConfigImportResponse:
    try:
        result = await import_config(store, get_settings(), payload)
    except ConfigTransferError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    _record(
        request,
        "config_imported",
        f"Configuration imported ({result.mode}): "
        f"{result.sources_created + result.sources_updated} source(s), "
        f"{result.rules_created + result.rules_updated} rule(s).",
    )
    return result


# ---------------------------------------------------------------------------
# Admin authentication settings
# ---------------------------------------------------------------------------


def _security_response(request: Request) -> SecuritySettingsResponse:
    settings = get_settings()
    runtime: RuntimeAuthConfig | None = getattr(request.app.state, "auth_runtime", None)
    store: SQLiteStore = request.app.state.store
    service = AuthService(store, settings, runtime)
    return SecuritySettingsResponse(
        username=service.current_username,
        auth_source=service.auth_source,
        configured=service.configured,
        turnstile_enabled=bool(settings.turnstile_enabled),
    )


@router.get("/settings/security", response_model=SecuritySettingsResponse)
async def get_security_settings(request: Request) -> SecuritySettingsResponse:
    return _security_response(request)


@router.put("/settings/security", response_model=SecuritySettingsResponse)
async def update_security_settings(
    payload: SecuritySettingsUpdate,
    request: Request,
    store: Annotated[SQLiteStore, Depends(get_store)],
) -> SecuritySettingsResponse:
    settings = get_settings()
    runtime: RuntimeAuthConfig | None = getattr(request.app.state, "auth_runtime", None)
    service = AuthService(store, settings, runtime)
    current_username = service.current_username
    if not service.configured or not current_username:
        raise HTTPException(
            status_code=409, detail="administrator account is not configured"
        )
    if not service.verify_current_password(payload.current_password):
        # Deliberately not 401: the caller is authenticated; the confirmation failed.
        raise HTTPException(status_code=400, detail="current password is incorrect")

    if payload.username is None and payload.password is None:
        raise HTTPException(status_code=422, detail="nothing to update")

    username = (payload.username or "").strip() or current_username
    if not username:
        raise HTTPException(status_code=422, detail="username is required")

    current_hash = runtime.password_hash if runtime is not None else ""
    if not current_hash and settings.auth_admin_password:
        current_hash = hash_password(settings.auth_admin_password)
    password_hash = hash_password(payload.password) if payload.password else current_hash

    config = RuntimeAuthConfig(
        enabled=True,
        username=username,
        password_hash=password_hash,
        updated_at=utc_now_iso(),
    )
    await save_runtime_auth(store, config)
    request.app.state.auth_runtime = config
    _record(request, "security_settings_updated", "Administrator credentials were updated.")
    return _security_response(request)


def _record(request: Request, event_type: str, message: str) -> None:
    runtime_activity: RuntimeActivityService | None = getattr(
        request.app.state, "runtime_activity", None
    )
    if runtime_activity is not None:
        runtime_activity.record_event(event_type, "info", message)
