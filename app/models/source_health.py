"""Models describing per-source health and auto-disable state."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

SourceOrigin = Literal["dynamic", "configured"]


class SourceHealthRecord(BaseModel):
    """Persisted counters for one provider/source."""

    source: str
    fetch_runs: int = 0
    fetch_failures: int = 0
    consecutive_failures: int = 0
    last_fetch_at: str | None = None
    last_fetch_count: int | None = None
    last_error: str | None = None
    validation_attempts: int = 0
    validation_successes: int = 0
    auto_disabled_at: str | None = None
    auto_disabled_reason: str | None = None


class SourceProxyStats(BaseModel):
    """Live aggregate of the stored proxies attributed to one source."""

    total: int = 0
    validated: int = 0
    elite: int = 0
    raw: int = 0
    cooldown: int = 0
    dead: int = 0
    avg_latency_ms: float | None = None
    successes: int = 0
    failures: int = 0


class SourceHealthItem(BaseModel):
    name: str
    origin: SourceOrigin
    enabled: bool
    source_id: str | None = None

    total_proxies: int = Field(default=0, ge=0)
    validated_proxies: int = Field(default=0, ge=0)
    elite_proxies: int = Field(default=0, ge=0)
    raw_proxies: int = Field(default=0, ge=0)
    cooldown_proxies: int = Field(default=0, ge=0)
    dead_proxies: int = Field(default=0, ge=0)
    avg_latency_ms: float | None = None
    attempt_success_rate: float | None = None

    fetch_runs: int = Field(default=0, ge=0)
    fetch_failures: int = Field(default=0, ge=0)
    consecutive_failures: int = Field(default=0, ge=0)
    last_fetch_at: str | None = None
    last_fetch_count: int | None = None
    last_error: str | None = None

    validation_attempts: int = Field(default=0, ge=0)
    validation_successes: int = Field(default=0, ge=0)
    validation_success_rate: float | None = None

    auto_disabled_at: str | None = None
    auto_disabled_reason: str | None = None


class SourceHealthListResponse(BaseModel):
    items: list[SourceHealthItem]
