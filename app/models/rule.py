"""Models for proxy selection rules created from the dashboard."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.models.proxy import ProxyAnonymity, ProxyScheme

RuleAction = Literal["allow", "deny"]
_COUNTRY_CODE_RE = re.compile(r"^[A-Za-z]{2,3}$")
_ASN_RE = re.compile(r"^AS\d+$")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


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


def _clean_sources(value: list[str]) -> list[str]:
    cleaned: list[str] = []
    for raw in value:
        item = raw.strip()
        if not item:
            continue
        if len(item) > 120:
            raise ValueError("source name is too long")
        if item not in cleaned:
            cleaned.append(item)
    return cleaned


def _clean_asns(value: list[str]) -> list[str]:
    cleaned: list[str] = []
    for raw in value:
        item = raw.strip().upper()
        if not item:
            continue
        if item.isdigit():
            item = f"AS{item}"
        if not _ASN_RE.fullmatch(item):
            raise ValueError(f"invalid ASN: {raw!r} (expected e.g. AS64500)")
        if item not in cleaned:
            cleaned.append(item)
    return cleaned


def _clean_weekdays(value: list[int]) -> list[int]:
    cleaned: list[int] = []
    for day in value:
        if day < 0 or day > 6:
            raise ValueError("weekday must be between 0 (Monday) and 6 (Sunday)")
        if day not in cleaned:
            cleaned.append(day)
    return sorted(cleaned)


def _clean_time(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if not _TIME_RE.fullmatch(cleaned):
        raise ValueError(f"invalid time {value!r}, expected HH:MM (UTC)")
    return cleaned


class ProxyRuleBase(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    enabled: bool = True
    action: RuleAction = "deny"
    # Higher priority rules are evaluated first; first matching rule wins.
    priority: int = Field(default=0, ge=-1000, le=1000)
    schemes: list[ProxyScheme] = Field(default_factory=list, max_length=4)
    countries: list[str] = Field(default_factory=list, max_length=300)
    asns: list[str] = Field(default_factory=list, max_length=200)
    anonymity: list[ProxyAnonymity] = Field(default_factory=list, max_length=4)
    sources: list[str] = Field(default_factory=list, max_length=200)
    host_pattern: str | None = Field(default=None, max_length=200)
    min_score: int | None = Field(default=None, ge=0, le=100)
    max_latency_ms: int | None = Field(default=None, ge=0, le=600000)
    # Time-of-day scheduling in UTC. Both ends must be set together; a window
    # whose start is later than its end wraps around midnight.
    active_from: str | None = None
    active_to: str | None = None
    # 0 = Monday ... 6 = Sunday; empty list = every day.
    weekdays: list[int] = Field(default_factory=list, max_length=7)

    @field_validator("countries")
    @classmethod
    def _valid_countries(cls, value: list[str]) -> list[str]:
        return _clean_countries(value)

    @field_validator("sources")
    @classmethod
    def _valid_sources(cls, value: list[str]) -> list[str]:
        return _clean_sources(value)

    @field_validator("asns")
    @classmethod
    def _valid_asns(cls, value: list[str]) -> list[str]:
        return _clean_asns(value)

    @field_validator("weekdays")
    @classmethod
    def _valid_weekdays(cls, value: list[int]) -> list[int]:
        return _clean_weekdays(value)

    @field_validator("active_from", "active_to")
    @classmethod
    def _valid_time(cls, value: str | None) -> str | None:
        return _clean_time(value)

    @field_validator("host_pattern")
    @classmethod
    def _valid_pattern(cls, value: str | None) -> str | None:
        if value is None:
            return None
        pattern = value.strip()
        if not pattern:
            return None
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"invalid host pattern: {exc}") from exc
        return pattern

    @model_validator(mode="after")
    def _valid_schedule(self) -> ProxyRuleBase:
        if (self.active_from is None) != (self.active_to is None):
            raise ValueError("active_from and active_to must be set together")
        return self


class ProxyRuleCreate(ProxyRuleBase):
    pass


class ProxyRuleUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    enabled: bool | None = None
    action: RuleAction | None = None
    priority: int | None = Field(default=None, ge=-1000, le=1000)
    schemes: list[ProxyScheme] | None = Field(default=None, max_length=4)
    countries: list[str] | None = Field(default=None, max_length=300)
    asns: list[str] | None = Field(default=None, max_length=200)
    anonymity: list[ProxyAnonymity] | None = Field(default=None, max_length=4)
    sources: list[str] | None = Field(default=None, max_length=200)
    host_pattern: str | None = Field(default=None, max_length=200)
    min_score: int | None = Field(default=None, ge=0, le=100)
    max_latency_ms: int | None = Field(default=None, ge=0, le=600000)
    active_from: str | None = None
    active_to: str | None = None
    weekdays: list[int] | None = Field(default=None, max_length=7)


class ProxyRule(ProxyRuleBase):
    id: str
    created_at: str
    updated_at: str


class ProxyRuleListResponse(BaseModel):
    items: list[ProxyRule]


class ProxyRuleDeleteResponse(BaseModel):
    id: str
    deleted: bool = True


class SelectionPolicy(BaseModel):
    """Per-source score adjustments (-50..50) applied when picking a proxy."""

    source_weights: dict[str, int] = Field(default_factory=dict)

    @field_validator("source_weights")
    @classmethod
    def _valid_weights(cls, value: dict[str, int]) -> dict[str, int]:
        if len(value) > 200:
            raise ValueError("at most 200 source weights are allowed")
        cleaned: dict[str, int] = {}
        for raw_name, weight in value.items():
            name = raw_name.strip()
            if not name or len(name) > 120:
                raise ValueError("source name must be 1-120 characters")
            if weight < -50 or weight > 50:
                raise ValueError("source weight must be between -50 and 50")
            cleaned[name] = weight
        return cleaned


class RuleTestRequest(BaseModel):
    limit: int = Field(default=500, ge=1, le=5000)
    scheme: ProxyScheme | None = None
    country: str | None = Field(default=None, max_length=3)


class RuleTestRuleHit(BaseModel):
    rule_id: str
    name: str
    priority: int
    action: RuleAction
    active_now: bool
    hits: int = Field(ge=0)
    condition_matches: int = Field(ge=0)


class RuleTestSample(BaseModel):
    proxy_id: str
    source: str
    scheme: ProxyScheme
    country: str | None = None
    asn: str | None = None
    score: int
    allowed: bool
    rule_id: str | None = None
    rule_name: str | None = None


class RuleTestResponse(BaseModel):
    evaluated: int = Field(ge=0)
    allowed: int = Field(ge=0)
    denied: int = Field(ge=0)
    active_rules: int = Field(ge=0)
    selected_proxy_id: str | None = None
    rule_hits: list[RuleTestRuleHit]
    sample: list[RuleTestSample]
