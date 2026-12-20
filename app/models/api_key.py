"""Models for downstream API keys and subscription tokens."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.models.proxy import ProxyScheme

_COUNTRY_CODE_RE = re.compile(r"^[A-Za-z]{2,3}$")
SubscriptionFormat = Literal["clash", "v2ray", "text"]


def _clean_countries(value: list[str]) -> list[str]:
    cleaned: list[str] = []
    for raw in value:
        code = raw.strip().upper()
        if not code:
            continue
        if not _COUNTRY_CODE_RE.fullmatch(code):
            raise ValueError(f"invalid country code: {raw!r}")
        if code not in cleaned:
            cleaned.append(code)
    return cleaned


class ApiKeyBase(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    enabled: bool = True
    # Empty list = unrestricted.
    allowed_schemes: list[ProxyScheme] = Field(default_factory=list, max_length=4)
    allowed_countries: list[str] = Field(default_factory=list, max_length=300)
    # 0 = unlimited. Requests are tracked in a sliding one-minute window.
    rate_limit_per_minute: int = Field(default=60, ge=0, le=100_000)
    # 0 = unlimited. Applies to /api/proxy* calls per UTC day.
    daily_quota: int = Field(default=0, ge=0, le=10_000_000)

    @field_validator("name")
    @classmethod
    def _valid_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("name is required")
        return cleaned

    @field_validator("allowed_countries")
    @classmethod
    def _valid_countries(cls, value: list[str]) -> list[str]:
        return _clean_countries(value)


class ApiKeyCreate(ApiKeyBase):
    pass


class ApiKeyUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    enabled: bool | None = None
    allowed_schemes: list[ProxyScheme] | None = Field(default=None, max_length=4)
    allowed_countries: list[str] | None = Field(default=None, max_length=300)
    rate_limit_per_minute: int | None = Field(default=None, ge=0, le=100_000)
    daily_quota: int | None = Field(default=None, ge=0, le=10_000_000)


class ApiKey(ApiKeyBase):
    id: str
    key_prefix: str
    subscription_token_prefix: str | None = None
    created_at: str
    updated_at: str
    last_used_at: str | None = None
    request_count: int = Field(default=0, ge=0)
    subscription_last_used_at: str | None = None
    subscription_request_count: int = Field(default=0, ge=0)
    today_requests: int = Field(default=0, ge=0)


class ApiKeyCreated(ApiKey):
    """Returned once on creation / rotation; includes the plaintext secrets."""

    key: str
    subscription_token: str


class ApiKeySubscriptionToken(BaseModel):
    id: str
    subscription_token: str


class ApiKeyListResponse(BaseModel):
    items: list[ApiKey]


class ApiKeyDeleteResponse(BaseModel):
    id: str
    deleted: bool = True


class ApiKeyUsageDay(BaseModel):
    day: str
    requests: int = Field(ge=0)
    subscription_requests: int = Field(default=0, ge=0)


class ApiKeyUsageResponse(BaseModel):
    id: str
    name: str
    request_count: int = Field(ge=0)
    subscription_request_count: int = Field(default=0, ge=0)
    today_requests: int = Field(ge=0)
    last_used_at: str | None = None
    subscription_last_used_at: str | None = None
    days: list[ApiKeyUsageDay]


class ProxyAccessContext(BaseModel):
    """Resolved caller for /api/proxy* routes (admin session/Basic or API key)."""

    api_key: ApiKey | None = None
    admin_username: str | None = None
    auth_method: Literal["session", "basic", "api_key"] = "session"

    @property
    def is_api_key(self) -> bool:
        return self.api_key is not None
