"""GeoIP enrichment.

Uses a MaxMind GeoLite2-City database when SPECTRALOG_GEOIP_DB points at one (requires `geoip2`).
Otherwise falls back to a deterministic offline lookup (known prefixes + stable hashing onto
country centroids) so the threat map works without external services.
"""

import hashlib
import ipaddress
import os
from functools import lru_cache
from typing import Any

# iso2: (country, lat, lng, region)
COUNTRIES: dict[str, tuple[str, float, float, str]] = {
    "US": ("United States", 39.5, -98.35, "North America"),
    "NL": ("Netherlands", 52.13, 5.29, "Europe"),
    "SE": ("Sweden", 60.13, 18.64, "Europe"),
    "PH": ("Philippines", 11.78, 122.56, "Asia Pacific"),
    "RU": ("Russia", 61.52, 105.32, "Europe"),
    "CN": ("China", 35.86, 104.2, "Asia Pacific"),
    "DE": ("Germany", 51.17, 10.45, "Europe"),
    "BR": ("Brazil", -14.24, -51.93, "South America"),
    "IN": ("India", 20.59, 78.96, "Asia Pacific"),
    "KP": ("North Korea", 40.34, 127.51, "Asia Pacific"),
    "IR": ("Iran", 32.43, 53.69, "Middle East"),
    "UA": ("Ukraine", 48.38, 31.17, "Europe"),
    "RO": ("Romania", 45.94, 24.97, "Europe"),
    "VN": ("Vietnam", 14.06, 108.28, "Asia Pacific"),
    "NG": ("Nigeria", 9.08, 8.68, "Africa"),
    "GB": ("United Kingdom", 55.38, -3.44, "Europe"),
    "FR": ("France", 46.23, 2.21, "Europe"),
    "SG": ("Singapore", 1.35, 103.82, "Asia Pacific"),
    "JP": ("Japan", 36.2, 138.25, "Asia Pacific"),
    "ZA": ("South Africa", -30.56, 22.94, "Africa"),
    "CA": ("Canada", 56.13, -106.35, "North America"),
    "AU": ("Australia", -25.27, 133.78, "Asia Pacific"),
}

# Well-known prefixes (illustrative, used by the demo dataset and common scanners).
KNOWN_PREFIXES: dict[str, str] = {
    "45.142.212.0/24": "NL",
    "185.220.101.0/24": "DE",
    "185.156.174.0/24": "SE",
    "103.251.214.0/24": "PH",
    "91.240.118.0/24": "RU",
    "5.188.206.0/24": "RU",
    "222.186.0.0/16": "CN",
    "61.177.172.0/24": "CN",
    "177.54.144.0/24": "BR",
    "175.45.176.0/22": "KP",
    "5.160.0.0/16": "IR",
    "193.106.191.0/24": "UA",
    "89.248.165.0/24": "NL",
    "8.8.8.0/24": "US",
    "52.0.0.0/8": "US",
    "13.32.0.0/15": "US",
    "117.0.0.0/8": "VN",
    "102.0.0.0/8": "NG",
}
_NETWORKS = [(ipaddress.ip_network(net), iso2) for net, iso2 in KNOWN_PREFIXES.items()]


@lru_cache(maxsize=1)
def _maxmind_reader() -> Any | None:
    path = os.getenv("SPECTRALOG_GEOIP_DB")
    if not path or not os.path.exists(path):
        return None
    try:
        import geoip2.database  # type: ignore

        return geoip2.database.Reader(path)
    except Exception:  # pragma: no cover - optional dependency
        return None


def _country(iso2: str, ip: str, provider: str) -> dict[str, Any]:
    name, lat, lng, region = COUNTRIES[iso2]
    return {
        "ip": ip,
        "is_private": False,
        "country": name,
        "iso2": iso2,
        "lat": lat,
        "lng": lng,
        "region": region,
        "provider": provider,
    }


@lru_cache(maxsize=50_000)
def lookup(ip: str) -> dict[str, Any] | None:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return None
    if not addr.is_global:
        return {"ip": ip, "is_private": True, "country": "Internal", "iso2": "LAN", "lat": None, "lng": None,
                "region": "Internal", "provider": "rfc1918"}

    reader = _maxmind_reader()
    if reader is not None:
        try:
            r = reader.city(ip)
            return {
                "ip": ip,
                "is_private": False,
                "country": r.country.name,
                "iso2": r.country.iso_code,
                "lat": r.location.latitude,
                "lng": r.location.longitude,
                "region": r.continent.name,
                "city": r.city.name,
                "provider": "maxmind",
            }
        except Exception:
            pass

    for net, iso2 in _NETWORKS:
        if addr in net:
            return _country(iso2, ip, "offline-prefix")
    keys = sorted(COUNTRIES)
    digest = int(hashlib.sha256(ip.encode()).hexdigest(), 16)
    return _country(keys[digest % len(keys)], ip, "offline-approximate")
