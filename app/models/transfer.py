"""Models for exporting/importing dashboard-managed configuration."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.models.cleanup import CleanupSettings
from app.models.fetch_source import FetchSourceCreate
from app.models.rule import ProxyRuleCreate, SelectionPolicy

ConfigTransferMode = Literal["merge", "replace"]
ConfigExportFormat = Literal["json", "yaml"]


class ConfigDocument(BaseModel):
    """Portable configuration document (no secrets such as API keys/passwords)."""

    version: int = Field(default=1, ge=1, le=1)
    exported_at: str | None = None
    sources: list[FetchSourceCreate] = Field(default_factory=list, max_length=500)
    rules: list[ProxyRuleCreate] = Field(default_factory=list, max_length=500)
    selection: SelectionPolicy = Field(default_factory=SelectionPolicy)
    cleanup: CleanupSettings | None = None


class ConfigImportRequest(BaseModel):
    # JSON or YAML document text, at most 1 MB.
    content: str = Field(min_length=1, max_length=1_000_000)
    mode: ConfigTransferMode = "merge"


class ConfigImportResponse(BaseModel):
    mode: ConfigTransferMode
    sources_created: int = Field(default=0, ge=0)
    sources_updated: int = Field(default=0, ge=0)
    rules_created: int = Field(default=0, ge=0)
    rules_updated: int = Field(default=0, ge=0)
    selection_updated: bool = False
    cleanup_updated: bool = False
