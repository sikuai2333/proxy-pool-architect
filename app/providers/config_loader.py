from importlib import import_module
from pathlib import Path
from typing import Any, cast

import yaml

from app.core.config import Settings
from app.models.provider import ProviderSpec
from app.models.proxy import ProxyScheme
from app.models.url_import import ProxyListFileType
from app.providers.base import ProxyProvider
from app.providers.clash_subscription_provider import ClashSubscriptionProvider
from app.providers.core_adapter_provider import CoreAdapterProvider
from app.providers.naming import derive_source_name
from app.providers.static_provider import StaticProvider
from app.providers.tor_provider import TorProvider
from app.providers.url_list_provider import UrlListProvider


class ProviderConfigError(ValueError):
    """Raised when provider configuration cannot be loaded safely."""


def load_provider_specs(path: str) -> list[ProviderSpec]:
    config_path = Path(path)
    if not config_path.exists():
        return []

    payload = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    providers = payload.get("providers", [])
    if not isinstance(providers, list):
        raise ProviderConfigError("providers must be a list")
    return [ProviderSpec.model_validate(provider) for provider in providers]


def build_providers_from_specs(
    specs: list[ProviderSpec],
    settings: Settings,
) -> list[ProxyProvider]:
    return [_build_provider(spec, settings) for spec in specs]


def _build_provider(spec: ProviderSpec, settings: Settings) -> ProxyProvider:
    provider_type = spec.type.lower()
    options = spec.options
    if provider_type == "static":
        return StaticProvider(
            proxies=_string_list(options.get("proxies")),
            enabled=spec.enabled,
            name=str(options.get("name", "static")),
        )
    if provider_type in {"url_list", "url_lists"}:
        file_type = str(options.get("file_type", "all")).lower()
        if file_type not in {"http", "https", "socks4", "socks5", "all"}:
            raise ProviderConfigError(f"unsupported url_list file_type: {file_type}")
        urls = _string_list(options.get("urls"))
        default_name = derive_source_name(urls[0]) if urls else "url_lists"
        return UrlListProvider(
            urls=urls,
            name=str(options.get("name", default_name)),
            enabled=spec.enabled,
            timeout_seconds=float(
                options.get("timeout_seconds", settings.provider_url_timeout_seconds)
            ),
            concurrency=int(options.get("concurrency", settings.provider_url_concurrency)),
            github_mirrors=settings.github_mirrors or None,
            file_type=cast(ProxyListFileType, file_type),
            max_bytes=settings.provider_url_max_bytes,
            max_proxies=settings.provider_source_max_proxies,
            block_private=settings.safe_block_private_networks,
        )
    if provider_type in {
        "clash",
        "clash_subscription",
        "flclash",
        "v2ray_subscription",
        "xray_subscription",
        "universal_subscription",
    }:
        urls = _string_list(options.get("urls"))
        default_name = derive_source_name(urls[0]) if urls else "clash_subscription"
        return ClashSubscriptionProvider(
            urls=urls,
            files=_string_list(options.get("files")),
            enabled=spec.enabled,
            timeout_seconds=float(
                options.get("timeout_seconds", settings.provider_url_timeout_seconds)
            ),
            concurrency=int(options.get("concurrency", settings.provider_url_concurrency)),
            name=str(options.get("name", default_name)),
            max_bytes=settings.provider_url_max_bytes,
            block_private=settings.safe_block_private_networks,
        )
    if provider_type == "tor":
        return TorProvider(
            socks_host=str(options.get("socks_host", "127.0.0.1")),
            socks_port=int(options.get("socks_port", 9050)),
            enabled=spec.enabled,
            name=str(options.get("name", "tor")),
        )
    if provider_type in {
        "core_adapter",
        "core",
        "mihomo",
        "clash_core",
        "sing_box",
        "sing-box",
        "flclash_core",
        "v2ray",
        "xray",
    }:
        return CoreAdapterProvider(
            core_name=str(options.get("core_name", provider_type)),
            enabled=spec.enabled,
            command=_optional_string_list(options.get("command")),
            working_dir=_optional_string(options.get("working_dir")),
            config_file=_optional_string(options.get("config_file")),
            local_scheme=_optional_proxy_scheme(options.get("local_scheme")),
            local_host=str(options.get("local_host", "127.0.0.1")),
            local_port=_optional_int(options.get("local_port")),
            readiness_url=_optional_string(options.get("readiness_url")),
            startup_timeout_seconds=float(options.get("startup_timeout_seconds", 10.0)),
            shutdown_on_exit=bool(options.get("shutdown_on_exit", True)),
        )
    if provider_type == "custom":
        if spec.class_path is None:
            raise ProviderConfigError("custom provider requires class_path")
        provider_class = _load_provider_class(
            spec.class_path,
            settings.provider_plugin_allowed_prefixes,
        )
        provider_factory = cast(Any, provider_class)
        return cast(ProxyProvider, provider_factory(enabled=spec.enabled, **options))

    raise ProviderConfigError(f"unsupported provider type: {spec.type}")


def _load_provider_class(
    class_path: str,
    allowed_prefixes: list[str],
) -> type[ProxyProvider]:
    if not any(class_path.startswith(prefix) for prefix in allowed_prefixes):
        raise ProviderConfigError(f"provider class is not allowed: {class_path}")

    module_name, _, class_name = class_path.rpartition(".")
    if not module_name or not class_name:
        raise ProviderConfigError(f"invalid provider class path: {class_path}")

    module = import_module(module_name)
    provider_class = getattr(module, class_name)
    if not issubclass(provider_class, ProxyProvider):
        raise ProviderConfigError(f"class is not a ProxyProvider: {class_path}")
    return cast(type[ProxyProvider], provider_class)


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value]
    raise ProviderConfigError("expected a list of strings")


def _optional_string_list(value: Any) -> list[str] | None:
    if value is None:
        return None
    return _string_list(value)


def _optional_string(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def _optional_int(value: Any) -> int | None:
    if value is None:
        return None
    return int(value)


def _optional_proxy_scheme(value: Any) -> ProxyScheme | None:
    if value is None:
        return None
    scheme = str(value)
    if scheme not in {"http", "https", "socks4", "socks5"}:
        raise ProviderConfigError(f"unsupported local_scheme: {scheme}")
    return cast(ProxyScheme, scheme)
