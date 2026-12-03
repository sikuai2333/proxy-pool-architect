"""Sample proxies from the source catalog and run the real validators on them.

Usage (from the repository root):

    python scripts/sample_validate.py --count 300

Only the public test endpoints from the settings are contacted through the
sampled proxies; nothing is written to the database.
"""

from __future__ import annotations

import argparse
import asyncio
import random
from collections import Counter

from app.core.config import Settings
from app.models.proxy import ProxyEndpoint
from app.providers.manager import ProviderManager
from app.validators.anonymity import AnonymityValidator
from app.validators.connectivity import ConnectivityValidator
from app.validators.original_ip import OriginalIpResolver


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=300)
    parser.add_argument("--concurrency", type=int, default=50)
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args()

    settings = Settings(provider_source_catalog_enabled=True)
    proxies, results = await ProviderManager.from_settings(settings).fetch_all_with_metadata()
    unique = list({proxy.id: proxy for proxy in proxies}.values())
    failed = [result.name for result in results if result.error]
    print(f"sources={len(results)} failed={failed} fetched={len(proxies)} unique={len(unique)}")

    sample = random.sample(unique, min(args.count, len(unique)))
    original_ips = (
        {settings.validator_original_ip}
        if settings.validator_original_ip
        else await OriginalIpResolver(settings.validator_ip_echo_url).resolve()
    )
    print(f"egress ip detected: {'yes' if original_ips else 'no'}")
    connectivity = ConnectivityValidator(
        settings.test_url, timeout_seconds=args.timeout, expect_text=settings.test_expect_text
    )
    anonymity = AnonymityValidator(
        settings.anonymity_test_url, timeout_seconds=args.timeout, original_ips=original_ips
    )
    semaphore = asyncio.Semaphore(args.concurrency)

    async def check(proxy: ProxyEndpoint) -> tuple[ProxyEndpoint, str, str | None, int | None]:
        async with semaphore:
            reach = await connectivity.validate(proxy)
            if not reach.ok:
                return proxy, "fail", reach.error, None
            anon = await anonymity.validate(proxy)
            return proxy, "ok", anon.anonymity if anon.ok else f"anon_fail:{anon.error}", (
                reach.latency_ms
            )

    outcomes = await asyncio.gather(*(check(proxy) for proxy in sample))
    ok = [outcome for outcome in outcomes if outcome[1] == "ok"]
    print(f"sampled={len(sample)} usable={len(ok)} rate={len(ok) / max(len(sample), 1):.1%}")
    print("by scheme (usable/sampled):")
    sampled_by_scheme = Counter(outcome[0].scheme for outcome in outcomes)
    usable_by_scheme = Counter(outcome[0].scheme for outcome in ok)
    for scheme, total in sorted(sampled_by_scheme.items()):
        print(f"  {scheme}: {usable_by_scheme[scheme]}/{total}")
    print("anonymity of usable:", dict(Counter(outcome[2] for outcome in ok)))
    print("failure reasons:", Counter(o[2] for o in outcomes if o[1] == "fail").most_common(8))
    latencies = sorted(outcome[3] for outcome in ok if outcome[3] is not None)
    if latencies:
        print(f"median latency ms: {latencies[len(latencies) // 2]}")


if __name__ == "__main__":
    asyncio.run(main())
