from time import perf_counter

import httpx

from app.models.proxy import ProxyEndpoint
from app.models.validation import ValidationResult
from app.validators.base import ProxyValidator
from app.validators.probe import classify_probe_exception, probe_get


class ConnectivityValidator(ProxyValidator):
    """Check that a proxy really relays a request to ``test_url``.

    ``expect_text`` guards against the very common "fake success": hijacked or
    misconfigured proxies answer 200 with a login page, an ad or their own
    index page. A status code alone would let those into the pool, so the body
    must contain the marker the genuine test endpoint always returns
    (``origin`` for httpbin-style endpoints). Set it to an empty string when
    pointing ``TEST_URL`` at an endpoint without such a marker.
    """

    def __init__(
        self,
        test_url: str,
        timeout_seconds: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
        expect_text: str | None = None,
        connect_timeout_seconds: float | None = None,
    ) -> None:
        self._test_url = test_url
        self._timeout_seconds = timeout_seconds
        self._transport = transport
        self._expect_text = expect_text or None
        self._connect_timeout_seconds = connect_timeout_seconds

    async def validate(self, proxy: ProxyEndpoint) -> ValidationResult:
        started_at = perf_counter()
        try:
            response = await probe_get(
                proxy,
                self._test_url,
                timeout_seconds=self._timeout_seconds,
                transport=self._transport,
                connect_timeout_seconds=self._connect_timeout_seconds,
            )
        except Exception as exc:
            return ValidationResult(
                validator="connectivity",
                ok=False,
                error=classify_probe_exception(exc),
                latency_ms=self._elapsed_ms(started_at),
            )

        latency_ms = self._elapsed_ms(started_at)
        if response.status_code >= 400:
            return ValidationResult(
                validator="connectivity",
                ok=False,
                latency_ms=latency_ms,
                status_code=response.status_code,
                error=f"status_{response.status_code}",
            )
        if response.status_code >= 300:
            # The test endpoint never redirects; a redirect is a captive portal.
            return ValidationResult(
                validator="connectivity",
                ok=False,
                latency_ms=latency_ms,
                status_code=response.status_code,
                error="unexpected_redirect",
            )
        if self._expect_text is not None and self._expect_text not in response.text:
            return ValidationResult(
                validator="connectivity",
                ok=False,
                latency_ms=latency_ms,
                status_code=response.status_code,
                error="unexpected_response",
            )

        return ValidationResult(
            validator="connectivity",
            ok=True,
            latency_ms=latency_ms,
            status_code=response.status_code,
        )

    @staticmethod
    def _elapsed_ms(started_at: float) -> int:
        return max(round((perf_counter() - started_at) * 1000), 0)
