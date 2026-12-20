import json
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "ProxyPool Architect"
    app_version: str = "0.1.0"
    app_env: str = "dev"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    auth_enabled: bool = False  # legacy flag; admin login is now always required
    auth_admin_username: str = ""
    auth_admin_password: str = ""
    auth_session_ttl_seconds: int = Field(default=43200, ge=60)
    auth_session_cookie_name: str = "admin_session"
    auth_session_secure: bool = False
    auth_session_samesite: Literal["lax", "strict", "none"] = "lax"
    # Cloudflare Turnstile human verification on the login / setup page.
    turnstile_enabled: bool = False
    turnstile_site_key: str = ""
    turnstile_secret_key: str = ""
    turnstile_verify_url: str = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
    turnstile_timeout_seconds: float = Field(default=5.0, ge=1, le=30)
    turnstile_expected_hostname: str | None = None
    cors_allowed_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"]
    )
    cors_allow_credentials: bool = False
    allowed_hosts: Annotated[list[str], NoDecode] = Field(default_factory=list)
    gzip_minimum_size: int = Field(default=1024, ge=0)
    log_level: str = "INFO"
    log_json: bool = False
    db_path: str = "data/proxy_pool.db"

    provider_static_enabled: bool = True
    provider_static_proxies: Annotated[list[str], NoDecode] = Field(default_factory=list)
    provider_url_lists_enabled: bool = False
    provider_url_list_urls: Annotated[list[str], NoDecode] = Field(default_factory=list)
    provider_url_timeout_seconds: float = Field(default=10.0, gt=0)
    provider_url_concurrency: int = Field(default=5, ge=1)
    provider_url_max_bytes: int = Field(default=5 * 1024 * 1024, ge=1024)
    provider_source_max_proxies: int | None = Field(default=20000, ge=1)
    provider_config_file: str = "config/providers.yaml"
    # Built-in catalog of public proxy lists. Off by default so tests and
    # API-only runs stay network-free; the Docker image turns it on.
    provider_source_catalog_enabled: bool = False
    provider_source_catalog_file: str = "config/github_proxy_sources.yaml"
    provider_plugin_allowed_prefixes: list[str] = Field(default_factory=lambda: ["app.providers."])
    github_mirrors: Annotated[list[str], NoDecode] = Field(default_factory=list)

    geo_enabled: bool = False
    geo_file: str = "config/geo.csv"

    validate_concurrency: int = Field(default=100, ge=1, le=500)
    validate_timeout_seconds: float = Field(default=10.0, ge=1, le=120)
    # Dead proxies often silently drop TCP SYNs; fail those much sooner than
    # the overall probe deadline so validation throughput stays high.
    validate_connect_timeout_seconds: float = Field(default=2.5, ge=0.1, le=120)
    # Server performance governor: adapt validation concurrency to host load
    # and pause between batches when CPU/memory/load average is under pressure.
    performance_governor_enabled: bool = True
    performance_min_concurrency: int = Field(default=8, ge=1, le=500)
    performance_cpu_high_percent: float = Field(default=85.0, ge=1.0, le=100.0)
    performance_cpu_low_percent: float = Field(default=55.0, ge=0.0, le=99.0)
    performance_memory_high_percent: float = Field(default=88.0, ge=1.0, le=100.0)
    performance_memory_low_percent: float = Field(default=72.0, ge=0.0, le=99.0)
    performance_load_high_per_core: float = Field(default=1.5, ge=0.1, le=100.0)
    performance_load_low_per_core: float = Field(default=0.8, ge=0.0, le=100.0)
    performance_sample_interval_seconds: float = Field(default=1.0, ge=0.1, le=60.0)
    performance_max_throttle_seconds: float = Field(default=30.0, ge=0.0, le=600.0)
    test_url: str = "https://httpbin.org/ip"
    # Marker the genuine TEST_URL response always contains; guards against
    # proxies that answer 200 with their own page. Empty string disables it.
    test_expect_text: str = "origin"
    # Must be plain http:// - through https:// a proxy cannot add headers, so
    # every proxy would look "elite".
    anonymity_test_url: str = "http://httpbin.org/get"
    validator_original_ip: str | None = None
    # Echo endpoint used to auto-detect this host's public IP when
    # VALIDATOR_ORIGINAL_IP is not set.
    validator_ip_echo_url: str = "http://httpbin.org/ip"
    revalidate_interval_seconds: int = Field(default=1800, ge=60)
    dead_retention_seconds: int = Field(default=86400, ge=60)
    min_elite_score: int = Field(default=80, ge=0, le=100)
    cooldown_seconds: int = Field(default=300, ge=1, le=2592000)
    # Consecutive failed validations (or downstream failure reports) before a
    # proxy is moved to the dead pool.
    dead_fail_threshold: int = Field(default=2, ge=1, le=100)
    session_affinity_ttl_seconds: int = Field(default=3600, ge=1)

    gateway_enabled: bool = False
    gateway_port: int = 7890
    gateway_host: str = "127.0.0.1"
    gateway_default_country: str | None = None
    gateway_default_scheme: str | None = None
    gateway_default_strategy: str = "best"
    # Refuse CONNECT targets that are literal private/loopback/local hostnames.
    gateway_block_private_targets: bool = True
    # Optional Basic auth for the gateway (both empty = open on gateway_host).
    gateway_username: str = ""
    gateway_password: str = ""

    scheduler_enabled: bool = False
    fetch_interval_seconds: int = Field(default=21600, ge=60, le=604800)
    validate_interval_seconds: int = Field(default=600, ge=30, le=604800)
    validate_batch_size: int = Field(default=300, ge=1)

    # Source health: auto-disable dashboard-managed sources that keep failing.
    source_auto_disable_enabled: bool = True
    source_max_consecutive_failures: int = Field(default=5, ge=1, le=1000)
    source_zero_valid_min_attempts: int = Field(default=50, ge=1, le=1_000_000)

    # Proxy-library cleanup policy defaults (overridable at runtime).
    cleanup_enabled: bool = True
    cleanup_source_retention_limit: int = Field(default=5000, ge=0, le=1_000_000)
    cleanup_low_score_threshold: int = Field(default=10, ge=-100, le=100)
    cleanup_low_score_max_age_seconds: int = Field(default=259200, ge=60, le=31_536_000)
    cleanup_stale_raw_max_age_seconds: int = Field(default=604800, ge=60, le=31_536_000)
    cleanup_dedupe_endpoints: bool = True

    metrics_enabled: bool = True
    safe_authorized_targets_only: bool = True
    safe_block_private_networks: bool = True
    safe_mask_proxy_credentials: bool = True
    runtime_event_limit: int = Field(default=500, ge=1)
    runtime_validation_job_limit: int = Field(default=200, ge=1)
    runtime_event_retention_seconds: int = Field(default=86400, ge=1)
    runtime_validation_job_retention_seconds: int = Field(default=604800, ge=1)

    @model_validator(mode="before")
    @classmethod
    def _parse_list_fields(cls, values: object) -> object:
        if not isinstance(values, dict):
            return values

        for field_name in (
            "cors_allowed_origins",
            "allowed_hosts",
            "github_mirrors",
            "provider_static_proxies",
            "provider_url_list_urls",
        ):
            value = values.get(field_name)
            if value is None or isinstance(value, list):
                continue
            if isinstance(value, str):
                stripped = value.strip()
                if not stripped:
                    values[field_name] = []
                elif stripped.startswith("["):
                    values[field_name] = json.loads(stripped)
                else:
                    values[field_name] = [
                        item.strip() for item in stripped.split(",") if item.strip()
                    ]
        return values

    @model_validator(mode="after")
    def _validate_turnstile_settings(self) -> "Settings":
        if self.turnstile_enabled and (
            not self.turnstile_site_key.strip() or not self.turnstile_secret_key.strip()
        ):
            raise ValueError(
                "TURNSTILE_ENABLED requires both TURNSTILE_SITE_KEY and TURNSTILE_SECRET_KEY"
            )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
