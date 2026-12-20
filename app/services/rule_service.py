"""Evaluation of dashboard-managed proxy selection rules and source weights."""

from __future__ import annotations

import random
import re
from collections.abc import Iterable
from datetime import UTC, datetime

from app.models.proxy import ProxyEndpoint, ProxyFilters
from app.models.rule import (
    ProxyRule,
    RuleTestRequest,
    RuleTestResponse,
    RuleTestRuleHit,
    RuleTestSample,
    SelectionPolicy,
)
from app.services.scoring_service import clamp_score
from app.storage.sqlite_store import SQLiteStore

SELECTION_POLICY_KV_KEY = "runtime:source_weights"
_POOL_RANK = {"elite": 2, "checked": 1}


def _minutes(value: str) -> int:
    hours, minutes = value.split(":", 1)
    return int(hours) * 60 + int(minutes)


def rule_active_at(rule: ProxyRule, now: datetime | None = None) -> bool:
    """True when the rule's weekday/time-of-day schedule includes ``now`` (UTC)."""
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    current = current.astimezone(UTC)
    if rule.weekdays and current.weekday() not in rule.weekdays:
        return False
    if rule.active_from is not None and rule.active_to is not None:
        minute_of_day = current.hour * 60 + current.minute
        start = _minutes(rule.active_from)
        end = _minutes(rule.active_to)
        if start <= end:
            if not start <= minute_of_day < end:
                return False
        elif not (minute_of_day >= start or minute_of_day < end):
            return False
    return True


def rule_matches(rule: ProxyRule, proxy: ProxyEndpoint, now: datetime | None = None) -> bool:
    """True when every condition configured on ``rule`` matches ``proxy``."""
    if not rule_active_at(rule, now):
        return False
    if rule.schemes and proxy.scheme not in rule.schemes:
        return False
    if rule.countries:
        country = (proxy.country or "").upper()
        if not country or country not in rule.countries:
            return False
    if rule.asns:
        asn = (proxy.asn or "").upper()
        if not asn or asn not in rule.asns:
            return False
    if rule.anonymity and proxy.anonymity not in rule.anonymity:
        return False
    if rule.sources and proxy.source not in rule.sources:
        return False
    if rule.host_pattern and re.search(rule.host_pattern, proxy.host, re.IGNORECASE) is None:
        return False
    if rule.min_score is not None and proxy.score < rule.min_score:
        return False
    return not (
        rule.max_latency_ms is not None
        and (proxy.latency_ms is None or proxy.latency_ms > rule.max_latency_ms)
    )


class ProxyRuleSet:
    """Ordered allow/deny rules; the first matching rule decides.

    Proxies that match no rule are allowed. An ``allow`` rule placed above a
    broader catch-all ``deny`` rule implements an allow-list.
    """

    def __init__(self, rules: Iterable[ProxyRule]) -> None:
        self._rules = sorted(
            (rule for rule in rules if rule.enabled),
            key=lambda rule: (-rule.priority, rule.created_at, rule.name),
        )

    @property
    def active(self) -> bool:
        return bool(self._rules)

    @property
    def rules(self) -> list[ProxyRule]:
        return list(self._rules)

    def decide(
        self, proxy: ProxyEndpoint, now: datetime | None = None
    ) -> tuple[bool, ProxyRule | None]:
        current = now or datetime.now(UTC)
        for rule in self._rules:
            if rule_matches(rule, proxy, current):
                return rule.action == "allow", rule
        return True, None

    def allows(self, proxy: ProxyEndpoint, now: datetime | None = None) -> bool:
        allowed, _ = self.decide(proxy, now)
        return allowed

    @classmethod
    async def load(cls, store: SQLiteStore) -> ProxyRuleSet:
        return cls(await store.list_proxy_rules())


def effective_score(proxy: ProxyEndpoint, weights: dict[str, int] | None) -> int:
    """Validator score shifted by the configured per-source weight."""
    if not weights:
        return proxy.score
    return clamp_score(proxy.score + weights.get(proxy.source, 0))


def select_best_from(
    candidates: Iterable[ProxyEndpoint],
    weights: dict[str, int] | None = None,
) -> ProxyEndpoint | None:
    """Pick the highest (weighted) score inside the best available pool.

    Ties are broken randomly so callers do not all share one endpoint.
    """
    items = list(candidates)
    if not items:
        return None
    best_pool = max(items, key=lambda proxy: _POOL_RANK.get(proxy.status, 0)).status
    in_pool = [proxy for proxy in items if proxy.status == best_pool]
    top_score = max(effective_score(proxy, weights) for proxy in in_pool)
    top = [proxy for proxy in in_pool if effective_score(proxy, weights) == top_score]
    return random.choice(top)


async def load_selection_policy(store: SQLiteStore) -> SelectionPolicy:
    raw = await store.get_kv(SELECTION_POLICY_KV_KEY)
    if not raw:
        return SelectionPolicy()
    try:
        return SelectionPolicy.model_validate_json(raw)
    except ValueError:
        return SelectionPolicy()


async def save_selection_policy(store: SQLiteStore, policy: SelectionPolicy) -> None:
    await store.set_kv(SELECTION_POLICY_KV_KEY, policy.model_dump_json())


async def run_rule_test(store: SQLiteStore, payload: RuleTestRequest) -> RuleTestResponse:
    """Evaluate the current rules against selectable proxies without serving one."""
    rules = await store.list_proxy_rules()
    now = datetime.now(UTC)
    ordered = sorted(rules, key=lambda rule: (-rule.priority, rule.created_at, rule.name))
    active = [rule for rule in ordered if rule.enabled and rule_active_at(rule, now)]
    filters = ProxyFilters(
        scheme=payload.scheme,
        country=payload.country.strip().upper() if payload.country else None,
    )
    candidates = await store.list_selectable_proxies(filters, limit=payload.limit)
    policy = await load_selection_policy(store)

    decisive_hits: dict[str, int] = {rule.id: 0 for rule in ordered}
    condition_matches: dict[str, int] = {rule.id: 0 for rule in ordered}
    allowed_proxies: list[ProxyEndpoint] = []
    samples: list[RuleTestSample] = []

    for proxy in candidates:
        for rule in ordered:
            if rule_matches(rule, proxy, now):
                condition_matches[rule.id] += 1
        decisive_rule: ProxyRule | None = None
        allowed = True
        for rule in active:
            if rule_matches(rule, proxy, now):
                decisive_rule = rule
                allowed = rule.action == "allow"
                break
        if decisive_rule is not None:
            decisive_hits[decisive_rule.id] += 1
        if allowed:
            allowed_proxies.append(proxy)
        if len(samples) < 20:
            samples.append(
                RuleTestSample(
                    proxy_id=proxy.id,
                    source=proxy.source,
                    scheme=proxy.scheme,
                    country=proxy.country,
                    asn=proxy.asn,
                    score=proxy.score,
                    allowed=allowed,
                    rule_id=decisive_rule.id if decisive_rule is not None else None,
                    rule_name=decisive_rule.name if decisive_rule is not None else None,
                )
            )

    selected = select_best_from(allowed_proxies, policy.source_weights)
    return RuleTestResponse(
        evaluated=len(candidates),
        allowed=len(allowed_proxies),
        denied=len(candidates) - len(allowed_proxies),
        active_rules=len(active),
        selected_proxy_id=selected.id if selected is not None else None,
        rule_hits=[
            RuleTestRuleHit(
                rule_id=rule.id,
                name=rule.name,
                priority=rule.priority,
                action=rule.action,
                active_now=rule.enabled and rule_active_at(rule, now),
                hits=decisive_hits[rule.id],
                condition_matches=condition_matches[rule.id],
            )
            for rule in ordered
        ],
        sample=samples,
    )
