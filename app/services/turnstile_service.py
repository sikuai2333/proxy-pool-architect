"""Server-side verification for Cloudflare Turnstile tokens."""

from __future__ import annotations

from dataclasses import dataclass

import httpx
from loguru import logger

from app.core.config import Settings


@dataclass(frozen=True)
class TurnstileResult:
    ok: bool
    error_codes: tuple[str, ...] = ()
    unavailable: bool = False


class TurnstileService:
    """Calls Cloudflare's siteverify endpoint and fails closed on any error."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    @property
    def enabled(self) -> bool:
        return bool(self._settings.turnstile_enabled)

    @property
    def site_key(self) -> str:
        return self._settings.turnstile_site_key.strip()

    async def verify(
        self,
        token: str | None,
        *,
        remote_ip: str | None = None,
        expected_action: str | None = None,
    ) -> TurnstileResult:
        if not self.enabled:
            return TurnstileResult(ok=True)
        if not token or not token.strip():
            return TurnstileResult(ok=False, error_codes=("missing-input-response",))

        payload: dict[str, str] = {
            "secret": self._settings.turnstile_secret_key.strip(),
            "response": token.strip(),
        }
        if remote_ip:
            payload["remoteip"] = remote_ip

        try:
            async with httpx.AsyncClient(
                timeout=self._settings.turnstile_timeout_seconds
            ) as client:
                response = await client.post(
                    self._settings.turnstile_verify_url,
                    data=payload,
                    headers={"Accept": "application/json"},
                )
            if response.status_code != 200:
                logger.warning(
                    "Turnstile siteverify returned HTTP {}", response.status_code
                )
                return TurnstileResult(
                    ok=False, error_codes=("siteverify-http-error",), unavailable=True
                )
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            # Never log the token or secret; only the failure class.
            logger.warning("Turnstile verification failed: {}", exc.__class__.__name__)
            return TurnstileResult(
                ok=False, error_codes=("siteverify-unavailable",), unavailable=True
            )

        if not isinstance(data, dict) or data.get("success") is not True:
            raw_codes = data.get("error-codes") if isinstance(data, dict) else None
            codes = tuple(str(code) for code in raw_codes) if isinstance(raw_codes, list) else ()
            return TurnstileResult(ok=False, error_codes=codes)

        expected_hostname = (self._settings.turnstile_expected_hostname or "").strip()
        if expected_hostname:
            hostname = str(data.get("hostname") or "").lower()
            if hostname != expected_hostname.lower():
                return TurnstileResult(ok=False, error_codes=("hostname-mismatch",))

        if expected_action:
            action = data.get("action")
            if action is not None and str(action) != expected_action:
                return TurnstileResult(ok=False, error_codes=("action-mismatch",))

        return TurnstileResult(ok=True)
