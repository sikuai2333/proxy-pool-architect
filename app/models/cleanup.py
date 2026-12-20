"""Models for proxy-library cleanup policy (retention, low-score, dedupe)."""

from __future__ import annotations

from pydantic import BaseModel, Field


class CleanupSettings(BaseModel):
    enabled: bool = True
    # Maximum proxies retained per source; 0 = unlimited. The highest-ranked
    # proxies (elite > checked > raw > cooldown > dead, then score/latency) win.
    source_retention_limit: int = Field(default=5000, ge=0, le=1_000_000)
    # Non-raw proxies with score <= threshold and no check for longer than
    # ``low_score_max_age_seconds`` are removed.
    low_score_threshold: int = Field(default=10, ge=-100, le=100)
    low_score_max_age_seconds: int = Field(default=259200, ge=60, le=31_536_000)
    # Raw proxies that were never validated within this age are removed.
    stale_raw_max_age_seconds: int = Field(default=604800, ge=60, le=31_536_000)
    # Keep only the best proxy for each host:port pair.
    dedupe_endpoints: bool = True


class CleanupRunResponse(BaseModel):
    enabled: bool
    removed_over_limit: int = Field(default=0, ge=0)
    removed_low_score: int = Field(default=0, ge=0)
    removed_stale_raw: int = Field(default=0, ge=0)
    removed_duplicates: int = Field(default=0, ge=0)
    total_removed: int = Field(default=0, ge=0)
