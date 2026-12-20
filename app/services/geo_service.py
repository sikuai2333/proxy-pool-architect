import bisect
import csv
from array import array
from dataclasses import dataclass
from functools import lru_cache
from ipaddress import IPv4Network, IPv6Network, ip_address, ip_network
from pathlib import Path
from sys import intern

from app.core.config import Settings
from app.models.proxy import ProxyEndpoint

GeoAttributes = tuple[str | None, str | None]
_UINT64_MASK = (1 << 64) - 1


@dataclass(frozen=True)
class GeoRecord:
    network: IPv4Network | IPv6Network
    country: str | None
    asn: str | None


class _IPv4Index:
    """Sorted disjoint IPv4 intervals stored in compact 64-bit arrays."""

    __slots__ = ("last_end", "last_start", "ordered", "starts", "ends", "countries", "asns")

    def __init__(self) -> None:
        self.starts: array = array("Q")
        self.ends: array = array("Q")
        self.countries: list[str | None] = []
        self.asns: list[str | None] = []
        self.last_start = -1
        self.last_end = -1
        self.ordered = True

    def append(self, start: int, end: int, country: str | None, asn: str | None) -> None:
        if start < self.last_start or start <= self.last_end:
            self.ordered = False
        self.last_start = start
        self.last_end = end
        self.starts.append(start)
        self.ends.append(end)
        self.countries.append(country)
        self.asns.append(asn)

    def lookup(self, candidate: int) -> GeoAttributes | None:
        index = bisect.bisect_right(self.starts, candidate) - 1
        if index >= 0 and candidate <= self.ends[index]:
            return self.countries[index], self.asns[index]
        return None


class _IPv6Index:
    """Sorted disjoint IPv6 intervals stored as two 64-bit halves."""

    __slots__ = (
        "last_end",
        "last_start",
        "ordered",
        "start_hi",
        "start_lo",
        "end_hi",
        "end_lo",
        "countries",
        "asns",
    )

    def __init__(self) -> None:
        self.start_hi: array = array("Q")
        self.start_lo: array = array("Q")
        self.end_hi: array = array("Q")
        self.end_lo: array = array("Q")
        self.countries: list[str | None] = []
        self.asns: list[str | None] = []
        self.last_start = -1
        self.last_end = -1
        self.ordered = True

    def append(self, start: int, end: int, country: str | None, asn: str | None) -> None:
        if start < self.last_start or start <= self.last_end:
            self.ordered = False
        self.last_start = start
        self.last_end = end
        self.start_hi.append(start >> 64)
        self.start_lo.append(start & _UINT64_MASK)
        self.end_hi.append(end >> 64)
        self.end_lo.append(end & _UINT64_MASK)
        self.countries.append(country)
        self.asns.append(asn)

    def lookup(self, candidate: int) -> GeoAttributes | None:
        hi = candidate >> 64
        lo = candidate & _UINT64_MASK
        start_hi = self.start_hi
        start_lo = self.start_lo
        left = 0
        right = len(start_hi)
        while left < right:
            mid = (left + right) // 2
            mid_hi = start_hi[mid]
            mid_lo = start_lo[mid]
            if mid_hi < hi or (mid_hi == hi and mid_lo <= lo):
                left = mid + 1
            else:
                right = mid
        index = left - 1
        if index < 0:
            return None
        end_hi = self.end_hi[index]
        end_lo = self.end_lo[index]
        if hi < end_hi or (hi == end_hi and lo <= end_lo):
            return self.countries[index], self.asns[index]
        return None


class GeoResolver:
    """Longest-prefix CIDR lookups.

    Large GeoIP tables (hundreds of thousands of IPv4/IPv6 networks) are
    stored as sorted disjoint intervals so lookups are a binary search and
    memory stays compact. Small files with overlapping or unsorted CIDRs
    fall back to per-prefix-length hash tables, which preserve the same
    longest-prefix-match behaviour as the original linear scan.
    """

    __slots__ = ("_tables", "_indexes")

    def __init__(self, records: list[GeoRecord]) -> None:
        self._indexes: dict[int, _IPv4Index | _IPv6Index] | None = None
        buckets = _empty_buckets()
        for record in records:
            network = record.network
            buckets[network.version].setdefault(network.prefixlen, {})[
                int(network.network_address)
            ] = (_intern_or_none(record.country), _intern_or_none(record.asn))
        self._tables: dict[int, list[tuple[int, dict[int, GeoAttributes]]]] | None = (
            _build_tables(buckets)
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> "GeoResolver | None":
        if not settings.geo_enabled:
            return None
        return cls.from_csv(settings.geo_file)

    @classmethod
    def from_csv(cls, path: str) -> "GeoResolver":
        resolved = Path(path).resolve()
        try:
            stat = resolved.stat()
        except OSError:
            return cls([])
        # Cache on path + mtime + size so repeated fetches reuse the parsed
        # table, while replacing geo.csv on disk is picked up automatically.
        return _load_csv_cached(str(resolved), stat.st_mtime_ns, stat.st_size)

    @classmethod
    def _load_csv(cls, path: Path) -> "GeoResolver":
        indexes: dict[int, _IPv4Index | _IPv6Index] = {4: _IPv4Index(), 6: _IPv6Index()}
        prefix_lengths: dict[int, bytearray] = {4: bytearray(), 6: bytearray()}
        with path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.reader(handle)
            header = next(reader, None)
            if header is None:
                return cls([])
            columns = {name.strip().lower(): index for index, name in enumerate(header)}
            if "cidr" not in columns:
                return cls([])
            cidr_col = columns["cidr"]
            country_col = columns.get("country")
            asn_col = columns.get("asn")
            for row in reader:
                if cidr_col >= len(row):
                    continue
                cidr = row[cidr_col].strip()
                if not cidr:
                    continue
                try:
                    network = ip_network(cidr, strict=False)
                except ValueError:
                    continue
                country = (
                    _intern_or_none(row[country_col])
                    if country_col is not None and country_col < len(row)
                    else None
                )
                asn = (
                    _intern_or_none(row[asn_col])
                    if asn_col is not None and asn_col < len(row)
                    else None
                )
                version = network.version
                prefix_lengths[version].append(network.prefixlen)
                indexes[version].append(
                    int(network.network_address),
                    int(network.broadcast_address),
                    country,
                    asn,
                )

        if indexes[4].ordered and indexes[6].ordered:
            resolver = cls([])
            resolver._tables = None
            resolver._indexes = indexes
            return resolver

        # Unsorted or overlapping CIDRs: rebuild with hash tables so the most
        # specific prefix still wins regardless of file order.
        buckets = _empty_buckets()
        for version in (4, 6):
            index = indexes[version]
            for row_index, prefixlen in enumerate(prefix_lengths[version]):
                if version == 4:
                    start = int(index.starts[row_index])  # type: ignore[union-attr]
                else:
                    start = (int(index.start_hi[row_index]) << 64) | int(  # type: ignore[union-attr]
                        index.start_lo[row_index]  # type: ignore[union-attr]
                    )
                buckets[version].setdefault(prefixlen, {})[start] = (
                    index.countries[row_index],
                    index.asns[row_index],
                )
        resolver = cls([])
        resolver._indexes = None
        resolver._tables = _build_tables(buckets)
        return resolver

    def enrich(self, proxy: ProxyEndpoint) -> ProxyEndpoint:
        try:
            host_ip = ip_address(proxy.host)
        except ValueError:
            return proxy

        candidate = int(host_ip)
        if self._indexes is not None:
            attributes = self._indexes[host_ip.version].lookup(candidate)
            if attributes is None:
                return proxy
            country, asn = attributes
            return proxy.model_copy(update={"country": country, "asn": asn})

        tables = self._tables or {}
        for mask, table in tables.get(host_ip.version, []):
            attributes = table.get(candidate & mask)
            if attributes is not None:
                country, asn = attributes
                return proxy.model_copy(update={"country": country, "asn": asn})
        return proxy


def _empty_buckets() -> dict[int, dict[int, dict[int, GeoAttributes]]]:
    return {4: {}, 6: {}}


def _build_tables(
    buckets: dict[int, dict[int, dict[int, GeoAttributes]]],
) -> dict[int, list[tuple[int, dict[int, GeoAttributes]]]]:
    tables: dict[int, list[tuple[int, dict[int, GeoAttributes]]]] = {}
    for version, bits in ((4, 32), (6, 128)):
        full_mask = (1 << bits) - 1
        entries: list[tuple[int, dict[int, GeoAttributes]]] = []
        for prefixlen in sorted(buckets[version], reverse=True):
            mask = full_mask ^ ((1 << (bits - prefixlen)) - 1)
            entries.append((mask, buckets[version][prefixlen]))
        tables[version] = entries
    return tables


@lru_cache(maxsize=4)
def _load_csv_cached(path: str, mtime_ns: int, size: int) -> GeoResolver:
    del mtime_ns, size  # Part of the cache key so edits to geo.csv are reloaded.
    return GeoResolver._load_csv(Path(path))


def _intern_or_none(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return intern(stripped) if stripped else None
