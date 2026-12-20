from app.services.runtime_activity_service import RuntimeActivityService
from app.storage.keys import POOL_NAMES
from app.storage.sqlite_store import SQLiteStore
from app.utils.time import parse_utc_datetime, utc_today

METRICS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


class MetricsService:
    def __init__(
        self,
        store: SQLiteStore,
        runtime_activity: RuntimeActivityService | None = None,
    ) -> None:
        self._store = store
        self._runtime_activity = runtime_activity

    async def render_prometheus(self) -> str:
        pools = await self._store.count_by_pool()
        average_latency, successes, attempts = await self._store.aggregate_quality()
        source_counts = {
            source: total for source, (total, _) in (await self._store.count_by_source()).items()
        }
        source_stats = await self._store.source_proxy_stats()
        health = await self._store.list_source_health()

        lines = [
            "# HELP proxy_pool_proxies Number of proxies by pool.",
            "# TYPE proxy_pool_proxies gauge",
        ]
        for pool in POOL_NAMES:
            lines.append(f'proxy_pool_proxies{{pool="{pool}"}} {pools.get(pool, 0)}')

        lines.extend(
            [
                "# HELP proxy_pool_total_proxies Total number of stored proxies.",
                "# TYPE proxy_pool_total_proxies gauge",
                f"proxy_pool_total_proxies {sum(pools.values())}",
                "# HELP proxy_pool_average_latency_ms "
                "Average latency for proxies with latency data.",
                "# TYPE proxy_pool_average_latency_ms gauge",
                f"proxy_pool_average_latency_ms {average_latency or 0.0}",
                "# HELP proxy_pool_success_rate Success rate across stored proxy attempts.",
                "# TYPE proxy_pool_success_rate gauge",
                f"proxy_pool_success_rate {_success_rate(successes, attempts)}",
                "# HELP proxy_pool_source_proxies Number of proxies by provider source.",
                "# TYPE proxy_pool_source_proxies gauge",
            ]
        )
        for source, count in sorted(source_counts.items()):
            lines.append(f'proxy_pool_source_proxies{{source="{_escape_label(source)}"}} {count}')

        lines.extend(
            [
                "# HELP proxy_pool_source_valid_proxies Validated proxies by source.",
                "# TYPE proxy_pool_source_valid_proxies gauge",
            ]
        )
        for source, stats in sorted(source_stats.items()):
            label = _escape_label(source)
            lines.append(
                f'proxy_pool_source_valid_proxies{{source="{label}"}} {stats.validated}'
            )
            lines.append(
                f'proxy_pool_source_elite_proxies{{source="{label}"}} {stats.elite}'
            )
            lines.append(
                f'proxy_pool_source_valid_rate{{source="{label}"}} '
                f"{_success_rate(stats.validated, stats.total)}"
            )
            if stats.avg_latency_ms is not None:
                lines.append(
                    f'proxy_pool_source_average_latency_ms{{source="{label}"}} '
                    f"{stats.avg_latency_ms}"
                )
            stat_attempts = stats.successes + stats.failures
            if stat_attempts > 0:
                lines.append(
                    f'proxy_pool_source_attempt_success_rate{{source="{label}"}} '
                    f"{_success_rate(stats.successes, stat_attempts)}"
                )

        if health:
            lines.extend(
                [
                    "# HELP proxy_pool_source_fetch_runs Fetch job runs by source.",
                    "# TYPE proxy_pool_source_fetch_runs counter",
                ]
            )
            for source, record in sorted(health.items()):
                label = _escape_label(source)
                lines.append(
                    f'proxy_pool_source_fetch_runs{{source="{label}"}} {record.fetch_runs}'
                )
                lines.append(
                    f'proxy_pool_source_fetch_failures{{source="{label}"}} '
                    f"{record.fetch_failures}"
                )
                lines.append(
                    f'proxy_pool_source_consecutive_failures{{source="{label}"}} '
                    f"{record.consecutive_failures}"
                )
                lines.append(
                    f'proxy_pool_source_auto_disabled{{source="{label}"}} '
                    f"{1 if record.auto_disabled_at else 0}"
                )

        await self._append_api_key_metrics(lines)
        self._append_validation_metrics(lines)
        return "\n".join(lines) + "\n"

    async def _append_api_key_metrics(self, lines: list[str]) -> None:
        keys = await self._store.list_api_keys()
        if not keys:
            return
        today = await self._store.get_api_key_usage_map(utc_today())
        lines.extend(
            [
                "# HELP proxy_pool_api_key_requests_total Total /api/proxy requests per key.",
                "# TYPE proxy_pool_api_key_requests_total counter",
            ]
        )
        for key in keys:
            labels = f'id="{_escape_label(key.id)}",name="{_escape_label(key.name)}"'
            lines.append(
                f"proxy_pool_api_key_requests_total{{{labels}}} {key.request_count}"
            )
            lines.append(
                f"proxy_pool_api_key_today_requests{{{labels}}} {today.get(key.id, 0)}"
            )
            lines.append(
                f"proxy_pool_subscription_requests_total{{{labels}}} "
                f"{key.subscription_request_count}"
            )

    def _append_validation_metrics(self, lines: list[str]) -> None:
        if self._runtime_activity is None:
            return
        jobs, _ = self._runtime_activity.list_validation_jobs(limit=1)
        if not jobs:
            return
        job = jobs[0]
        lines.extend(
            [
                "# HELP proxy_pool_validation_last_checked Proxies checked in the last job.",
                "# TYPE proxy_pool_validation_last_checked gauge",
                f"proxy_pool_validation_last_checked {job.checked_count}",
                "# HELP proxy_pool_validation_last_success Successful checks in the last job.",
                "# TYPE proxy_pool_validation_last_success gauge",
                f"proxy_pool_validation_last_success {job.success_count}",
                "# HELP proxy_pool_validation_last_fail Failed checks in the last job.",
                "# TYPE proxy_pool_validation_last_fail gauge",
                f"proxy_pool_validation_last_fail {job.fail_count}",
                "# HELP proxy_pool_validation_last_timeout Timeouts in the last job.",
                "# TYPE proxy_pool_validation_last_timeout gauge",
                f"proxy_pool_validation_last_timeout {job.timeout_count}",
            ]
        )
        finished = job.finished_at or job.started_at
        try:
            timestamp = parse_utc_datetime(finished).timestamp()
        except ValueError:
            return
        lines.extend(
            [
                "# HELP proxy_pool_validation_last_run_timestamp_seconds "
                "Unix timestamp when the last validation job finished.",
                "# TYPE proxy_pool_validation_last_run_timestamp_seconds gauge",
                f"proxy_pool_validation_last_run_timestamp_seconds {timestamp}",
            ]
        )


def _success_rate(successes: int, attempts: int) -> float:
    if attempts == 0:
        return 0.0
    return successes / attempts


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')
