"""Models for fetch sources created from the dashboard (persisted in SQLite)."""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator, model_validator

from app.models.url_import import ProxyListFileType

FetchSourceType = Literal["url_list", "clash", "static"]

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_PLAIN_FILE_TYPES = {"http", "https", "socks4", "socks5", "all"}
_MAX_URLS = 50
_MAX_STATIC = 5000


class FetchSourceBase(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    type: FetchSourceType = "url_list"
    enabled: bool = True
    urls: list[str] = Field(default_factory=list, max_length=_MAX_URLS)
    file_type: ProxyListFileType = "all"
    proxies: list[str] = Field(default_factory=list, max_length=_MAX_STATIC)

    @field_validator("name")
    @classmethod
    def _valid_name(cls, value: str) -> str:
        if not _NAME_RE.fullmatch(value):
            raise ValueError(
                "name may only contain letters, digits, '.', '_' and '-', "
                "and must start with a letter or digit"
            )
        return value

    @field_validator("urls")
    @classmethod
    def _valid_urls(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for raw in value:
            url = raw.strip()
            if not url:
                continue
            if len(url) > 2048:
                raise ValueError("url is too long")
            parsed = urlparse(url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                raise ValueError(f"only http(s) URLs with a host are supported: {url[:60]}")
            if (
                not re.fullmatch(r"[A-Za-z0-9.-]+", parsed.hostname)
                and not parsed.hostname.startswith("[")
            ):
                raise ValueError("URL host contains unsupported characters")
            if url not in cleaned:
                cleaned.append(url)
        return cleaned

    @field_validator("proxies")
    @classmethod
    def _valid_proxies(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for raw in value:
            item = raw.strip()
            if not item:
                continue
            if len(item) > 512:
                raise ValueError("proxy entry is too long")
            if item not in cleaned:
                cleaned.append(item)
        return cleaned

    @field_validator("file_type")
    @classmethod
    def _valid_file_type(cls, value: str) -> str:
        if value not in _PLAIN_FILE_TYPES:
            raise ValueError("file_type must be one of all, http, https, socks4, socks5")
        return value

    @model_validator(mode="after")
    def _check_kind_fields(self) -> FetchSourceBase:
        if self.type in {"url_list", "clash"} and not self.urls:
            raise ValueError(f"{self.type} source requires at least one URL")
        if self.type == "static" and not self.proxies:
            raise ValueError("static source requires at least one proxy")
        return self


class FetchSourceCreate(FetchSourceBase):
    pass


class FetchSourceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    type: FetchSourceType | None = None
    enabled: bool | None = None
    urls: list[str] | None = Field(default=None, max_length=_MAX_URLS)
    file_type: ProxyListFileType | None = None
    proxies: list[str] | None = Field(default=None, max_length=_MAX_STATIC)


class FetchSource(FetchSourceBase):
    id: str
    created_at: str
    updated_at: str


class FetchSourceListResponse(BaseModel):
    items: list[FetchSource]


class FetchSourceRunResponse(BaseModel):
    source_id: str
    name: str
    fetched_count: int = 0
    stored_count: int = 0
    new_count: int = 0
    fetched_at: str
    error: str | None = None


class FetchSourceDeleteResponse(BaseModel):
    id: str
    deleted: bool = True
