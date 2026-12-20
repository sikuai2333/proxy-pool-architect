"""Export/import of dashboard-managed configuration (sources, rules, policies)."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime

import yaml
from pydantic import ValidationError

from app.core.config import Settings
from app.models.fetch_source import FetchSourceCreate, FetchSourceUpdate
from app.models.rule import ProxyRule, ProxyRuleCreate
from app.models.transfer import (
    ConfigDocument,
    ConfigExportFormat,
    ConfigImportRequest,
    ConfigImportResponse,
)
from app.providers.manager import ProviderManager
from app.services.cleanup_service import (
    load_cleanup_settings,
    save_cleanup_settings,
)
from app.services.rule_service import load_selection_policy, save_selection_policy
from app.services.source_service import FetchSourceService, SourceError
from app.storage.sqlite_store import SQLiteStore
from app.utils.time import utc_now_iso


class ConfigTransferError(ValueError):
    def __init__(self, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.status_code = status_code


async def build_export_document(store: SQLiteStore, settings: Settings) -> ConfigDocument:
    sources = [
        FetchSourceCreate(
            name=source.name,
            type=source.type,
            enabled=source.enabled,
            urls=list(source.urls),
            file_type=source.file_type,
            proxies=list(source.proxies),
        )
        for source in await store.list_fetch_sources()
    ]
    rules = [
        ProxyRuleCreate.model_validate(
            {field: getattr(rule, field) for field in ProxyRuleCreate.model_fields}
        )
        for rule in await store.list_proxy_rules()
    ]
    return ConfigDocument(
        version=1,
        exported_at=utc_now_iso(),
        sources=sources,
        rules=rules,
        selection=await load_selection_policy(store),
        cleanup=await load_cleanup_settings(store, settings),
    )


async def export_config(
    store: SQLiteStore,
    settings: Settings,
    fmt: ConfigExportFormat,
) -> tuple[str, str, str]:
    """Return (content, media_type, filename) for the requested format."""
    document = await build_export_document(store, settings)
    payload = document.model_dump(mode="json")
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    if fmt == "yaml":
        content = str(yaml.safe_dump(payload, sort_keys=False, allow_unicode=True))
        return content, "application/yaml; charset=utf-8", f"proxy-pool-config-{stamp}.yaml"
    content = document.model_dump_json(indent=2)
    return content, "application/json; charset=utf-8", f"proxy-pool-config-{stamp}.json"


def parse_config_document(content: str) -> ConfigDocument:
    try:
        loaded = yaml.safe_load(content)
    except yaml.YAMLError as exc:
        raise ConfigTransferError(f"invalid JSON/YAML content: {exc}") from exc
    if not isinstance(loaded, dict):
        raise ConfigTransferError("config document must be a JSON/YAML object")
    try:
        document = ConfigDocument.model_validate(loaded)
    except ValidationError as exc:
        raise ConfigTransferError(
            f"config validation failed: {exc.errors(include_url=False)}"
        ) from exc
    source_names = [source.name for source in document.sources]
    if len(set(source_names)) != len(source_names):
        raise ConfigTransferError("duplicate source names in config document")
    rule_names = [rule.name for rule in document.rules]
    if len(set(rule_names)) != len(rule_names):
        raise ConfigTransferError("duplicate rule names in config document")
    return document


async def import_config(
    store: SQLiteStore,
    settings: Settings,
    payload: ConfigImportRequest,
) -> ConfigImportResponse:
    document = parse_config_document(payload.content)
    source_service = FetchSourceService(store, settings)

    configured_names = {
        provider.name for provider in ProviderManager.from_settings(settings).providers
    }
    for source in document.sources:
        if source.name in configured_names:
            raise ConfigTransferError(
                f"source name {source.name!r} conflicts with a configured provider",
                status_code=409,
            )
        try:
            source_service.validate_payload(source)
        except SourceError as exc:
            raise ConfigTransferError(
                f"source {source.name!r}: {exc}", status_code=exc.status_code
            ) from exc

    existing_sources = {source.name: source for source in await store.list_fetch_sources()}
    existing_rules = {rule.name: rule for rule in await store.list_proxy_rules()}

    sources_created = 0
    sources_updated = 0
    rules_created = 0
    rules_updated = 0

    if payload.mode == "replace":
        incoming_source_names = {source.name for source in document.sources}
        for name, existing_source in existing_sources.items():
            if name not in incoming_source_names:
                await store.delete_fetch_source(existing_source.id)
        for rule in list(existing_rules.values()):
            await store.delete_proxy_rule(rule.id)
        existing_sources = {
            name: existing_source
            for name, existing_source in existing_sources.items()
            if name in incoming_source_names
        }
        existing_rules = {}

    for source in document.sources:
        try:
            current = existing_sources.get(source.name)
            if current is None:
                await source_service.create_source(source)
                sources_created += 1
            else:
                await source_service.update_source(
                    current.id,
                    FetchSourceUpdate(**source.model_dump()),
                )
                sources_updated += 1
        except SourceError as exc:
            raise ConfigTransferError(str(exc), status_code=exc.status_code) from exc

    now = utc_now_iso()
    for rule_payload in document.rules:
        current_rule = existing_rules.get(rule_payload.name)
        if current_rule is None:
            await store.save_proxy_rule(
                ProxyRule(
                    id=f"rule-{secrets.token_hex(6)}",
                    created_at=now,
                    updated_at=now,
                    **rule_payload.model_dump(),
                )
            )
            rules_created += 1
        else:
            updated_rule = current_rule.model_copy(
                update={**rule_payload.model_dump(), "updated_at": now}
            )
            await store.save_proxy_rule(updated_rule)
            rules_updated += 1

    await save_selection_policy(store, document.selection)
    cleanup_updated = False
    if document.cleanup is not None:
        await save_cleanup_settings(store, document.cleanup)
        cleanup_updated = True

    return ConfigImportResponse(
        mode=payload.mode,
        sources_created=sources_created,
        sources_updated=sources_updated,
        rules_created=rules_created,
        rules_updated=rules_updated,
        selection_updated=True,
        cleanup_updated=cleanup_updated,
    )
