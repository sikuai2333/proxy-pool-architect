"""Issuance, lookup, rate limiting and usage accounting for API keys."""

from __future__ import annotations

import hashlib
import math
import secrets
import threading
import time
from collections import deque
from typing import Any

from pydantic import ValidationError

from app.models.api_key import (
    ApiKey,
    ApiKeyCreate,
    ApiKeyCreated,
    ApiKeyUpdate,
    ApiKeyUsageDay,
    ApiKeyUsageResponse,
)
from app.storage.sqlite_store import SQLiteStore
from app.utils.time import utc_now_iso, utc_today

API_KEY_PREFIX = "pp_"
SUBSCRIPTION_PREFIX = "sub_"
API_KEY_PREFIX_LEN = 10


class ApiKeyError(ValueError):
    status_code = 400


class ApiKeyNotFoundError(ApiKeyError):
    status_code = 404


class ApiKeyConflictError(ApiKeyError):
    status_code = 409


class ApiKeyValidationError(ApiKeyError):
    status_code = 422


class ApiKeyLimitError(Exception):
    """Raised when a key exceeds its rate limit or daily quota."""

    def __init__(self, detail: str, retry_after: int | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        self.retry_after = retry_after


def generate_token(prefix: str) -> str:
    return f"{prefix}{secrets.token_urlsafe(32)}"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def token_prefix(token: str) -> str:
    return token[:API_KEY_PREFIX_LEN]


class SlidingWindowLimiter:
    """In-process per-key sliding one-minute window (single-node deployment)."""

    def __init__(self, window_seconds: float = 60.0) -> None:
        self._window = window_seconds
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def check_and_record(self, bucket: str, limit: int, now: float | None = None) -> int:
        """Record a hit unless the bucket is full.

        Returns 0 when allowed, otherwise the number of seconds to wait.
        """
        if limit <= 0:
            return 0
        current = time.monotonic() if now is None else now
        cutoff = current - self._window
        with self._lock:
            events = self._events.setdefault(bucket, deque())
            while events and events[0] <= cutoff:
                events.popleft()
            if len(events) >= limit:
                wait = self._window - (current - events[0])
                return max(1, math.ceil(wait))
            events.append(current)
            return 0

    def reset(self) -> None:
        with self._lock:
            self._events.clear()


api_key_rate_limiter = SlidingWindowLimiter()


class ApiKeyService:
    def __init__(self, store: SQLiteStore) -> None:
        self._store = store

    async def list_keys(self) -> list[ApiKey]:
        keys = await self._store.list_api_keys()
        usage = await self._store.get_api_key_usage_map(utc_today())
        return [
            key.model_copy(update={"today_requests": usage.get(key.id, 0)})
            for key in keys
        ]

    async def get_key(self, key_id: str) -> ApiKey | None:
        key = await self._store.get_api_key(key_id)
        if key is None:
            return None
        today = await self._store.get_api_key_daily_requests(key_id, utc_today())
        return key.model_copy(update={"today_requests": today})

    async def create_key(self, payload: ApiKeyCreate) -> tuple[ApiKeyCreated, str, str]:
        keys = await self._store.list_api_keys()
        if any(existing.name == payload.name for existing in keys):
            raise ApiKeyConflictError(f"an API key named {payload.name!r} already exists")
        now = utc_now_iso()
        key_id = f"key-{secrets.token_hex(6)}"
        raw_key = generate_token(API_KEY_PREFIX)
        raw_subscription = generate_token(SUBSCRIPTION_PREFIX)
        record = ApiKey(
            id=key_id,
            created_at=now,
            updated_at=now,
            key_prefix=token_prefix(raw_key),
            subscription_token_prefix=token_prefix(raw_subscription),
            **payload.model_dump(),
        )
        await self._store.save_api_key(
            record, hash_token(raw_key), hash_token(raw_subscription)
        )
        created = ApiKeyCreated(
            **record.model_dump(),
            key=raw_key,
            subscription_token=raw_subscription,
        )
        return created, raw_key, raw_subscription

    async def update_key(self, key_id: str, payload: ApiKeyUpdate) -> ApiKey:
        current = await self._store.get_api_key(key_id)
        if current is None:
            raise ApiKeyNotFoundError("API key not found")
        changes: dict[str, Any] = payload.model_dump(exclude_unset=True)
        merged = {**current.model_dump(), **changes}
        try:
            validated = ApiKeyCreate.model_validate(
                {key: merged[key] for key in ApiKeyCreate.model_fields}
            )
        except ValidationError as exc:
            raise ApiKeyValidationError(str(exc)) from exc
        if validated.name != current.name:
            keys = await self._store.list_api_keys()
            if any(k.name == validated.name and k.id != key_id for k in keys):
                raise ApiKeyConflictError(
                    f"an API key named {validated.name!r} already exists"
                )
        hashes = await self._store.get_api_key_hashes(key_id)
        if hashes is None:
            raise ApiKeyNotFoundError("API key not found")
        key_hash, subscription_hash = hashes
        updated = current.model_copy(
            update={**validated.model_dump(), "updated_at": utc_now_iso()}
        )
        await self._store.save_api_key(updated, key_hash, subscription_hash)
        today = await self._store.get_api_key_daily_requests(key_id, utc_today())
        return updated.model_copy(update={"today_requests": today})

    async def delete_key(self, key_id: str) -> bool:
        return await self._store.delete_api_key(key_id)

    async def rotate_subscription_token(self, key_id: str) -> str:
        current = await self._store.get_api_key(key_id)
        if current is None:
            raise ApiKeyNotFoundError("API key not found")
        hashes = await self._store.get_api_key_hashes(key_id)
        if hashes is None:
            raise ApiKeyNotFoundError("API key not found")
        key_hash, _ = hashes
        raw_subscription = generate_token(SUBSCRIPTION_PREFIX)
        updated = current.model_copy(
            update={
                "subscription_token_prefix": token_prefix(raw_subscription),
                "updated_at": utc_now_iso(),
            }
        )
        await self._store.save_api_key(
            updated, key_hash, hash_token(raw_subscription)
        )
        return raw_subscription

    async def get_usage(self, key_id: str) -> ApiKeyUsageResponse:
        key = await self._store.get_api_key(key_id)
        if key is None:
            raise ApiKeyNotFoundError("API key not found")
        days: list[ApiKeyUsageDay] = await self._store.get_api_key_usage(key_id)
        today = next((item.requests for item in days if item.day == utc_today()), 0)
        return ApiKeyUsageResponse(
            id=key.id,
            name=key.name,
            request_count=key.request_count,
            subscription_request_count=key.subscription_request_count,
            today_requests=today,
            last_used_at=key.last_used_at,
            subscription_last_used_at=key.subscription_last_used_at,
            days=days,
        )

    async def authenticate_api_key(self, raw_key: str) -> ApiKey | None:
        if not raw_key.startswith(API_KEY_PREFIX):
            return None
        key = await self._store.get_api_key_by_hash(hash_token(raw_key))
        if key is None or not key.enabled:
            return None
        return key

    async def authenticate_subscription(self, token: str) -> ApiKey | None:
        if not token.startswith(SUBSCRIPTION_PREFIX):
            return None
        key = await self._store.get_api_key_by_subscription_hash(hash_token(token))
        if key is None or not key.enabled:
            return None
        return key

    async def check_and_touch(self, key: ApiKey, *, subscription: bool = False) -> ApiKey:
        """Enforce rate limit / daily quota, then persist usage counters."""
        scope = "sub" if subscription else "key"
        retry_after = api_key_rate_limiter.check_and_record(
            f"{scope}:{key.id}", key.rate_limit_per_minute
        )
        if retry_after:
            raise ApiKeyLimitError("API key rate limit exceeded", retry_after)
        day = utc_today()
        if not subscription and key.daily_quota > 0:
            used = await self._store.get_api_key_daily_requests(key.id, day)
            if used >= key.daily_quota:
                raise ApiKeyLimitError("API key daily quota exceeded")
        updated = await self._store.touch_api_key(
            key.id, utc_now_iso(), day, subscription=subscription
        )
        return updated or key
