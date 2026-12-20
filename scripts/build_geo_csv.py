#!/usr/bin/env python3
"""Build the local GeoIP table (`config/geo.csv`) from DB-IP Lite CSV dumps.

DB-IP publishes free monthly country and ASN databases under CC BY 4.0:
https://db-ip.com/db/download/ip-to-country-lite
https://db-ip.com/db/download/ip-to-asn-lite

Download the two CSV archives, then run:

    python scripts/build_geo_csv.py \
        --country dbip-country-lite-2026-12.csv.gz \
        --asn dbip-asn-lite-2026-12.csv.gz \
        --output config/geo.csv

The merged intervals are converted to minimal CIDR prefixes with the
`cidr,country,asn` header expected by `GeoResolver`.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import time
from collections.abc import Callable, Iterable, Iterator
from ipaddress import IPv4Address, IPv6Address, summarize_address_range
from pathlib import Path

Interval = tuple[int, int, str]


def _open_text(path: Path) -> Iterator[str]:
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
            yield from handle
    else:
        with path.open("r", encoding="utf-8", newline="") as handle:
            yield from handle


def _parse_ip(text: str, version: int) -> int:
    return int(IPv4Address(text) if version == 4 else IPv6Address(text))


def _load_intervals(path: Path, kind: str) -> dict[int, list[Interval]]:
    """Read a DB-IP CSV into sorted, disjoint per-version interval lists."""
    intervals: dict[int, list[Interval]] = {4: [], 6: []}
    reader = csv.reader(_open_text(path))
    skipped = 0
    for row in reader:
        if len(row) < 3:
            skipped += 1
            continue
        start_text = row[0].strip()
        end_text = row[1].strip()
        try:
            version = 6 if ":" in start_text else 4
            start = _parse_ip(start_text, version)
            end = _parse_ip(end_text, version)
        except ValueError:
            skipped += 1  # Header or malformed line
            continue
        if end < start:
            raise ValueError(f"{path}: interval ends before it starts: {row}")
        value = row[2].strip()
        if kind == "country":
            value = value.upper()
        elif value:
            value = value.upper() if value.upper().startswith("AS") else f"AS{value}"
        intervals[version].append((start, end, value))

    for version in (4, 6):
        items = intervals[version]
        items.sort(key=lambda item: item[0])
        for previous, current in zip(items, items[1:], strict=False):
            if current[0] <= previous[1]:
                raise ValueError(
                    f"{path}: overlapping IPv{version} intervals "
                    f"{previous[0]}..{previous[1]} and {current[0]}..{current[1]}"
                )
    print(
        f"{path.name}: IPv4={len(intervals[4])} IPv6={len(intervals[6])} skipped={skipped}",
        flush=True,
    )
    return intervals


def _merge_version(
    countries: list[Interval],
    asns: list[Interval],
    version: int,
    emit: Callable[[Iterable[object], str, str], int],
) -> int:
    """Sweep both disjoint interval lists and emit intersected CIDRs."""
    i = j = 0
    cur: int | None = None
    rows = 0
    while i < len(countries) or j < len(asns):
        if cur is None:
            starts = []
            if i < len(countries):
                starts.append(countries[i][0])
            if j < len(asns):
                starts.append(asns[j][0])
            cur = min(starts)

        while i < len(countries) and countries[i][1] < cur:
            i += 1
        while j < len(asns) and asns[j][1] < cur:
            j += 1

        country = countries[i][2] if i < len(countries) and countries[i][0] <= cur else ""
        asn = asns[j][2] if j < len(asns) and asns[j][0] <= cur else ""
        if country == "ZZ":
            country = ""

        candidates = []
        if i < len(countries):
            start, end, _ = countries[i]
            candidates.append(end + 1 if start <= cur else start)
        if j < len(asns):
            start, end, _ = asns[j]
            candidates.append(end + 1 if start <= cur else start)
        if not candidates:
            break
        next_pos = min(candidates)
        if next_pos <= cur:
            raise ValueError(f"non-advancing sweep at IPv{version} position {cur}")

        if country or asn:
            rows += emit(
                summarize_address_range(
                    IPv4Address(cur) if version == 4 else IPv6Address(cur),
                    IPv4Address(next_pos - 1) if version == 4 else IPv6Address(next_pos - 1),
                ),
                country,
                asn,
            )
        cur = next_pos
    return rows


def build(country_path: Path, asn_path: Path, output_path: Path) -> None:
    started = time.monotonic()
    countries = _load_intervals(country_path, "country")
    asns = _load_intervals(asn_path, "asn")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(output_path.suffix + ".tmp")
    total = 0
    with tmp_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["cidr", "country", "asn"])

        def emit(networks: Iterator[object], country: str, asn: str) -> int:
            count = 0
            for network in networks:
                writer.writerow([str(network), country, asn])
                count += 1
            return count

        for version in (4, 6):
            rows = _merge_version(countries[version], asns[version], version, emit)
            print(f"IPv{version}: wrote {rows} CIDR rows", flush=True)
            total += rows
    tmp_path.replace(output_path)
    size_mb = output_path.stat().st_size / (1024 * 1024)
    print(
        f"Wrote {total} rows to {output_path} ({size_mb:.1f} MiB) "
        f"in {time.monotonic() - started:.1f}s"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--country", required=True, type=Path, help="DB-IP country lite CSV(.gz)")
    parser.add_argument("--asn", required=True, type=Path, help="DB-IP ASN lite CSV(.gz)")
    parser.add_argument("--output", default=Path("config/geo.csv"), type=Path)
    args = parser.parse_args()
    build(args.country, args.asn, args.output)


if __name__ == "__main__":
    main()
