"""Adaptive concurrency and throttling for proxy validation.

The governor watches host CPU, memory and load average and adjusts how many
validation probes may run at once:

* low load  -> quickly raise the worker limit back towards the configured max
* high load -> shrink the worker limit and sleep between validation batches

It deliberately avoids third-party dependencies: on Linux metrics come from
``/proc`` and ``os.getloadavg``; on platforms without those it degrades to a
no-op that simply uses the configured concurrency.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path

from app.core.config import Settings


@dataclass(frozen=True)
class SystemLoad:
    cpu_percent: float | None
    memory_percent: float | None
    load_per_core: float | None


@dataclass(frozen=True)
class PerformanceThresholds:
    cpu_high: float = 85.0
    cpu_low: float = 55.0
    memory_high: float = 88.0
    memory_low: float = 72.0
    load_high: float = 1.5
    load_low: float = 0.8


@dataclass(frozen=True)
class GovernorDecision:
    load: SystemLoad
    status: str
    concurrency: int
    throttle_seconds: float


class SystemLoadSampler:
    """Read CPU, memory and load average from the host without extra packages."""

    def __init__(self, proc_root: str = "/proc") -> None:
        self._proc = Path(proc_root)
        self._previous_cpu: tuple[int, int] | None = None

    def _read_cpu_times(self) -> tuple[int, int] | None:
        try:
            line = (self._proc / "stat").read_text(encoding="ascii").splitlines()[0]
        except (OSError, IndexError, UnicodeDecodeError):
            return None
        parts = line.split()
        if len(parts) < 5 or parts[0] != "cpu":
            return None
        try:
            values = [int(part) for part in parts[1:]]
        except ValueError:
            return None
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        return idle, sum(values)

    def _read_memory_percent(self) -> float | None:
        try:
            lines = (self._proc / "meminfo").read_text(encoding="ascii").splitlines()
        except (OSError, UnicodeDecodeError):
            return None
        info: dict[str, int] = {}
        for line in lines:
            name, _, rest = line.partition(":")
            parts = rest.split()
            if parts:
                try:
                    info[name.strip()] = int(parts[0])
                except ValueError:
                    continue
        total = info.get("MemTotal")
        available = info.get("MemAvailable")
        if not total or available is None:
            return None
        return max(0.0, min(100.0, (total - available) / total * 100.0))

    def _read_load_per_core(self) -> float | None:
        getloadavg = getattr(os, "getloadavg", None)
        if getloadavg is None:
            return None
        try:
            load1 = float(getloadavg()[0])
        except (OSError, TypeError, IndexError):
            return None
        cores = os.cpu_count() or 1
        return load1 / max(cores, 1)

    def sample(self) -> SystemLoad:
        cpu_percent: float | None = None
        times = self._read_cpu_times()
        if times is not None:
            idle, total = times
            if self._previous_cpu is not None:
                idle_delta = idle - self._previous_cpu[0]
                total_delta = total - self._previous_cpu[1]
                if total_delta > 0:
                    cpu_percent = max(
                        0.0,
                        min(100.0, (1.0 - idle_delta / total_delta) * 100.0),
                    )
            self._previous_cpu = times
        return SystemLoad(
            cpu_percent=cpu_percent,
            memory_percent=self._read_memory_percent(),
            load_per_core=self._read_load_per_core(),
        )


class AdaptiveConcurrencyLimiter:
    """Async semaphore whose permit count can be changed at runtime."""

    def __init__(self, limit: int, *, min_limit: int = 1, max_limit: int | None = None) -> None:
        self._max_limit = max(1, max_limit if max_limit is not None else limit)
        self._min_limit = max(1, min(min_limit, self._max_limit))
        self._limit = max(self._min_limit, min(limit, self._max_limit))
        self._active = 0
        self._waiters: list[asyncio.Future[None]] = []

    @property
    def limit(self) -> int:
        return self._limit

    @property
    def active(self) -> int:
        return self._active

    def set_limit(self, limit: int) -> None:
        new_limit = max(self._min_limit, min(int(limit), self._max_limit))
        if new_limit == self._limit:
            return
        self._limit = new_limit
        self._wake_waiters()

    async def acquire(self) -> None:
        while self._active >= self._limit:
            waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            self._waiters.append(waiter)
            try:
                await waiter
            finally:
                if waiter in self._waiters:
                    self._waiters.remove(waiter)
        self._active += 1

    def release(self) -> None:
        self._active = max(0, self._active - 1)
        self._wake_waiters()

    def _wake_waiters(self) -> None:
        if self._active >= self._limit or not self._waiters:
            return
        free = self._limit - self._active
        for waiter in self._waiters[:free]:
            if not waiter.done():
                waiter.set_result(None)

    async def __aenter__(self) -> AdaptiveConcurrencyLimiter:
        await self.acquire()
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.release()


class PerformanceGovernor:
    """Decide validation concurrency and throttle delay from host load."""

    def __init__(
        self,
        max_concurrency: int,
        *,
        min_concurrency: int = 8,
        enabled: bool = True,
        thresholds: PerformanceThresholds | None = None,
        sample_interval_seconds: float = 1.0,
        max_throttle_seconds: float = 30.0,
        sampler: SystemLoadSampler | None = None,
    ) -> None:
        self._max = max(1, max_concurrency)
        self._min = max(1, min(min_concurrency, self._max))
        self.enabled = enabled
        self._thresholds = thresholds or PerformanceThresholds()
        self._sample_interval = max(0.1, sample_interval_seconds)
        self._max_throttle = max(0.0, max_throttle_seconds)
        self._sampler = sampler or SystemLoadSampler()
        self._limit = self._max
        self._throttle_level = 0
        self._consecutive_overload = 0
        self._last_decision: GovernorDecision | None = None

        # Start conservative if the host is already busy when validation begins.
        initial = self._sampler.sample()
        if enabled and self._overloaded(initial):
            self._limit = self._min

    @classmethod
    def from_settings(cls, settings: Settings) -> PerformanceGovernor:
        return cls(
            max_concurrency=settings.validate_concurrency,
            min_concurrency=settings.performance_min_concurrency,
            enabled=settings.performance_governor_enabled,
            thresholds=PerformanceThresholds(
                cpu_high=settings.performance_cpu_high_percent,
                cpu_low=settings.performance_cpu_low_percent,
                memory_high=settings.performance_memory_high_percent,
                memory_low=settings.performance_memory_low_percent,
                load_high=settings.performance_load_high_per_core,
                load_low=settings.performance_load_low_per_core,
            ),
            sample_interval_seconds=settings.performance_sample_interval_seconds,
            max_throttle_seconds=settings.performance_max_throttle_seconds,
        )

    @property
    def min_concurrency(self) -> int:
        return self._min

    @property
    def max_concurrency(self) -> int:
        return self._max

    @property
    def current_limit(self) -> int:
        return self._limit

    @property
    def sample_interval_seconds(self) -> float:
        return self._sample_interval

    @property
    def last_decision(self) -> GovernorDecision | None:
        return self._last_decision

    def set_max_concurrency(self, max_concurrency: int) -> None:
        self._max = max(1, max_concurrency)
        self._min = max(1, min(self._min, self._max))
        self._limit = max(self._min, min(self._limit, self._max))

    def is_overloaded(self) -> bool:
        return self._last_decision is not None and self._last_decision.status == "overloaded"

    def create_limiter(self) -> AdaptiveConcurrencyLimiter:
        return AdaptiveConcurrencyLimiter(
            self._limit,
            min_limit=self._min,
            max_limit=self._max,
        )

    def _overloaded(self, sample: SystemLoad) -> bool:
        checks = (
            (sample.cpu_percent, self._thresholds.cpu_high),
            (sample.memory_percent, self._thresholds.memory_high),
            (sample.load_per_core, self._thresholds.load_high),
        )
        return any(value is not None and value >= threshold for value, threshold in checks)

    def _low(self, sample: SystemLoad) -> bool:
        checks: list[bool] = []
        if sample.cpu_percent is not None:
            checks.append(sample.cpu_percent <= self._thresholds.cpu_low)
        if sample.memory_percent is not None:
            checks.append(sample.memory_percent <= self._thresholds.memory_low)
        if sample.load_per_core is not None:
            checks.append(sample.load_per_core <= self._thresholds.load_low)
        # Without any metrics (unsupported platform) behave as low load so the
        # configured concurrency is still used.
        return all(checks) if checks else True

    def sample_and_adjust(self) -> GovernorDecision:
        sample = self._sampler.sample()
        if not self.enabled:
            self._limit = self._max
            decision = GovernorDecision(sample, "disabled", self._limit, 0.0)
            self._last_decision = decision
            return decision

        if self._overloaded(sample):
            self._consecutive_overload += 1
            if self._consecutive_overload == 1:
                target = int(self._limit * 0.65)
            else:
                target = self._limit // 2
            if self._limit > self._min:
                self._limit = max(self._min, min(target, self._limit - 1))
            self._throttle_level = min(self._throttle_level + 1, 5)
            throttle = 0.0
            if self._max_throttle > 0:
                throttle = min(self._max_throttle, 2.0**self._throttle_level)
            decision = GovernorDecision(sample, "overloaded", self._limit, throttle)
        elif self._low(sample):
            self._consecutive_overload = 0
            self._throttle_level = 0
            step = max(4, self._max // 5)
            self._limit = min(self._max, self._limit + step)
            decision = GovernorDecision(sample, "low", self._limit, 0.0)
        else:
            self._consecutive_overload = 0
            self._throttle_level = max(self._throttle_level - 1, 0)
            decision = GovernorDecision(sample, "moderate", self._limit, 0.0)

        self._last_decision = decision
        return decision
