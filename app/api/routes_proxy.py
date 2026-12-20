from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse
from loguru import logger

from app.api.auth import require_admin_auth, require_proxy_access
from app.api.dependencies import get_runtime_activity, get_store
from app.core.config import get_settings
from app.models.api import (
    DeleteProxyResponse,
    ProxyFilterOptionsResponse,
    ProxyListResponse,
    ProxyResponse,
    ProxyResponseFormat,
    ReportProxyRequest,
    ReportProxyResponse,
)
from app.models.api_key import ApiKey, ProxyAccessContext
from app.models.proxy import ProxyAnonymity, ProxyFilters, ProxyPool, ProxyScheme
from app.services.proxy_service import ProxyService
from app.services.runtime_activity_service import RuntimeActivityService
from app.storage.sqlite_store import SQLiteStore
from app.utils.proxy_url import format_proxy_url

router = APIRouter(tags=["proxy"])


def apply_api_key_filters(
    filters: ProxyFilters,
    key: ApiKey | None,
    *,
    requested_scheme: ProxyScheme | None = None,
    requested_country: str | None = None,
) -> ProxyFilters:
    """Enforce the scheme/country restrictions attached to an API key."""
    if key is None:
        return filters
    allowed_schemes = list(key.allowed_schemes)
    allowed_countries = [country.upper() for country in key.allowed_countries]
    if requested_scheme is not None and allowed_schemes and requested_scheme not in allowed_schemes:
        raise HTTPException(
            status_code=403,
            detail="scheme is not allowed for this API key",
        )
    if (
        requested_country is not None
        and allowed_countries
        and requested_country.upper() not in allowed_countries
    ):
        raise HTTPException(
            status_code=403,
            detail="country is not allowed for this API key",
        )
    updates: dict[str, object] = {}
    if allowed_schemes and requested_scheme is None:
        updates["schemes"] = allowed_schemes
    if allowed_countries and requested_country is None:
        updates["countries"] = allowed_countries
    if not updates:
        return filters
    return filters.model_copy(update=updates)


def get_proxy_service(store: Annotated[SQLiteStore, Depends(get_store)]) -> ProxyService:
    settings = get_settings()
    return ProxyService(
        store,
        cooldown_seconds=settings.cooldown_seconds,
        session_affinity_ttl_seconds=settings.session_affinity_ttl_seconds,
        dead_fail_threshold=settings.dead_fail_threshold,
    )


@router.get(
    "/proxy",
    response_model=ProxyResponse,
    responses={200: {"content": {"application/json": {}, "text/plain": {}}}},
)
async def get_proxy(
    service: Annotated[ProxyService, Depends(get_proxy_service)],
    access: Annotated[ProxyAccessContext, Depends(require_proxy_access)],
    scheme: ProxyScheme | None = None,
    anonymity: ProxyAnonymity | None = None,
    country: str | None = None,
    min_score: int | None = None,
    session_id: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    response_format: Annotated[ProxyResponseFormat, Query(alias="format")] = "json",
) -> ProxyResponse | PlainTextResponse:
    filters = apply_api_key_filters(
        ProxyFilters(
            scheme=scheme,
            anonymity=anonymity,
            country=country,
            min_score=min_score,
        ),
        access.api_key,
        requested_scheme=scheme,
        requested_country=country,
    )
    proxy = await service.get_proxy(filters, session_id=session_id)
    if proxy is None:
        raise HTTPException(status_code=404, detail="proxy not found")
    if response_format == "text":
        return PlainTextResponse(format_proxy_url(proxy, include_credentials=False))
    return ProxyResponse.from_endpoint(proxy)


@router.get("/proxy/list", response_model=ProxyListResponse)
async def list_proxies(
    service: Annotated[ProxyService, Depends(get_proxy_service)],
    access: Annotated[ProxyAccessContext, Depends(require_proxy_access)],
    pool: ProxyPool | None = None,
    scheme: ProxyScheme | None = None,
    anonymity: ProxyAnonymity | None = None,
    country: str | None = None,
    source: str | None = None,
    q: Annotated[str | None, Query(min_length=1, max_length=255)] = None,
    min_score: int | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ProxyListResponse:
    filters = apply_api_key_filters(
        ProxyFilters(
            scheme=scheme,
            anonymity=anonymity,
            country=country,
            source=source,
            query=q,
            min_score=min_score,
        ),
        access.api_key,
        requested_scheme=scheme,
        requested_country=country,
    )
    proxies, total = await service.list_proxies(
        pool=pool,
        filters=filters,
        limit=limit,
        offset=offset,
    )
    logger.debug(
        "Listed proxies pool={} total={} returned={} limit={} offset={} filtered={}",
        pool or "all",
        total,
        len(proxies),
        limit,
        offset,
        bool(scheme or anonymity or country or source or q or min_score is not None),
    )
    responses = [ProxyResponse.from_endpoint(proxy) for proxy in proxies]
    return ProxyListResponse(
        items=responses,
        total=total,
        proxies=responses,
        count=len(responses),
        limit=limit,
        offset=offset,
    )


@router.get(
    "/proxy/options",
    response_model=ProxyFilterOptionsResponse,
    dependencies=[Depends(require_admin_auth)],
)
async def get_proxy_filter_options(
    store: Annotated[SQLiteStore, Depends(get_store)],
) -> ProxyFilterOptionsResponse:
    countries, sources = await store.list_filter_options()
    return ProxyFilterOptionsResponse(countries=countries, sources=sources)


@router.get(
    "/proxy/{proxy_id}",
    response_model=ProxyResponse,
    dependencies=[Depends(require_admin_auth)],
)
async def get_proxy_detail(
    proxy_id: str,
    service: Annotated[ProxyService, Depends(get_proxy_service)],
) -> ProxyResponse:
    proxy = await service.get_proxy_detail(proxy_id)
    if proxy is None:
        raise HTTPException(status_code=404, detail="proxy not found")
    return ProxyResponse.from_endpoint(proxy)


@router.post(
    "/proxy/report",
    response_model=ReportProxyResponse,
    dependencies=[Depends(require_admin_auth)],
)
async def report_proxy_result(
    report: ReportProxyRequest,
    service: Annotated[ProxyService, Depends(get_proxy_service)],
    runtime_activity: Annotated[RuntimeActivityService, Depends(get_runtime_activity)],
) -> ReportProxyResponse:
    proxy = await service.report_result(report)
    if proxy is None:
        logger.info("Proxy report missed proxy_id={} ok={}", report.proxy_id, report.ok)
        raise HTTPException(status_code=404, detail="proxy not found")
    if not report.ok:
        runtime_activity.record_event(
            "proxy_reported_failure",
            "warning",
            f"Proxy {proxy.id} was reported as failed.",
        )
        logger.info(
            "Proxy report recorded proxy_id={} ok={} status={} score={}",
            proxy.id,
            report.ok,
            proxy.status,
            proxy.score,
        )
    else:
        logger.debug(
            "Proxy report recorded proxy_id={} ok={} status={} score={}",
            proxy.id,
            report.ok,
            proxy.status,
            proxy.score,
        )
    return ReportProxyResponse(
        proxy_id=proxy.id,
        status=proxy.status,
        score=proxy.score,
        success_count=proxy.success_count,
        fail_count=proxy.fail_count,
    )


@router.delete(
    "/proxy/{proxy_id}",
    response_model=DeleteProxyResponse,
    dependencies=[Depends(require_admin_auth)],
)
async def delete_proxy(
    proxy_id: str,
    service: Annotated[ProxyService, Depends(get_proxy_service)],
    runtime_activity: Annotated[RuntimeActivityService, Depends(get_runtime_activity)],
) -> DeleteProxyResponse:
    deleted = await service.delete_proxy(proxy_id)
    if not deleted:
        logger.info("Proxy delete missed proxy_id={}", proxy_id)
        raise HTTPException(status_code=404, detail="proxy not found")
    runtime_activity.record_event(
        "proxy_deleted",
        "info",
        f"Proxy {proxy_id} was deleted from the pool.",
    )
    logger.info("Proxy deleted proxy_id={}", proxy_id)
    return DeleteProxyResponse(proxy_id=proxy_id, deleted=True, ok=True)
