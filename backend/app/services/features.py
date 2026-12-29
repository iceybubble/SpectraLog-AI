"""Feature engineering for the anomaly detection engine (per-log, with sliding-window context)."""

import math
import re
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from typing import Any

from .utils import LOG_SEVERITY_LEVEL, is_public_ip, parse_ts, to_float

FEATURES = [
    "off_hours",
    "severity_level",
    "event_rarity",
    "failed_auth_ip_1h",
    "failed_auth_user_1h",
    "external_ip",
    "bytes_out_log",
    "user_device_spread_24h",
    "suspicious_keywords",
    "privileged_account",
    "risky_port",
    "ip_event_burst_10m",
]

FEATURE_DESCRIPTIONS = {
    "off_hours": "Activity outside business hours (22:00-06:00 UTC)",
    "severity_level": "Severity reported by the source device",
    "event_rarity": "How rare this event type is across the observed baseline",
    "failed_auth_ip_1h": "Failed authentications from the same IP in the last hour",
    "failed_auth_user_1h": "Failed authentications for the same account in the last hour",
    "external_ip": "Connection involves a public / external IP address",
    "bytes_out_log": "Outbound data volume (log-scaled bytes)",
    "user_device_spread_24h": "Distinct devices used by this account in 24h",
    "suspicious_keywords": "Known attacker tooling / techniques in the event text",
    "privileged_account": "Event involves a privileged or service account",
    "risky_port": "Destination port commonly abused (telnet, RDP, C2, IRC)",
    "ip_event_burst_10m": "Events from the same IP within 10 minutes",
}

SUSPICIOUS = [
    (re.compile(r"mimikatz|sekurlsa|lsass", re.I), 3.0),
    (re.compile(r"-enc|encodedcommand|downloadstring|iex\b", re.I), 2.5),
    (re.compile(r"wget |curl |chmod \+x|/tmp/|base64 -d|nc -e|bash -i", re.I), 2.0),
    (re.compile(r"wevtutil cl|log cleared|audit log|history -c", re.I), 2.5),
    (re.compile(r"ransom|\.locked|encrypt", re.I), 3.0),
    (re.compile(r"premium|send_sms|read_sms|accessibility service|device admin", re.I), 1.5),
    (re.compile(r"telnet|default credential|busybox|mirai", re.I), 2.0),
    (re.compile(r"putbucketpolicy|attachuserpolicy|createaccesskey|disable.*logging|deletetrail", re.I), 2.0),
    (re.compile(r"port scan|nmap|masscan", re.I), 1.5),
    (re.compile(r"new service|scheduled task|crontab|run key|persistence", re.I), 1.0),
]
PRIVILEGED = re.compile(r"^(admin|administrator|root|system|svc_|sa$|domain admins)", re.I)
RISKY_PORTS = {23, 2323, 4444, 5555, 6667, 1337, 31337, 3389, 445, 8081, 7547}


def _ts(log: dict[str, Any]) -> float:
    dt = parse_ts(log.get("timestamp"))
    return dt.timestamp() if dt else 0.0


class _Window:
    """Sorted timestamps per key for O(log n) sliding-window counts."""

    def __init__(self) -> None:
        self.data: dict[str, list[float]] = defaultdict(list)

    def add(self, key: str | None, ts: float) -> None:
        if key:
            self.data[key].append(ts)

    def finalize(self) -> None:
        for v in self.data.values():
            v.sort()

    def count(self, key: str | None, ts: float, before: float, after: float = 0.0) -> int:
        if not key or key not in self.data:
            return 0
        arr = self.data[key]
        return bisect_right(arr, ts + after) - bisect_left(arr, ts - before)


def featurize(logs: list[dict[str, Any]], context: list[dict[str, Any]] | None = None) -> list[list[float]]:
    """Return one feature vector per log; `context` supplies historical logs for window features."""
    pool = {log["id"]: log for log in (context or [])}
    pool.update({log["id"]: log for log in logs})
    everything = list(pool.values())

    fail_ip, fail_user, ip_events = _Window(), _Window(), _Window()
    user_devices: dict[str, list[tuple[float, str]]] = defaultdict(list)
    etype_counts = Counter(log.get("event_type") for log in everything)
    total = max(1, len(everything))
    for log in everything:
        ts = _ts(log)
        ip_events.add(log.get("ip_address"), ts)
        if log.get("event_type") == "auth_failure":
            fail_ip.add(log.get("ip_address"), ts)
            fail_user.add(log.get("user"), ts)
        if log.get("user") and log.get("device_id"):
            user_devices[log["user"]].append((ts, log["device_id"]))
    for w in (fail_ip, fail_user, ip_events):
        w.finalize()

    vectors = []
    for log in logs:
        ts = _ts(log)
        hour = int((ts % 86400) // 3600)
        text = f"{log.get('message', '')} {log.get('event_type', '')}"
        meta = log.get("metadata") or {}
        bytes_out = to_float(meta.get("bytes_out") or meta.get("bytes"))
        port = meta.get("dest_port") or meta.get("port")
        user = log.get("user")
        devices = {d for t, d in user_devices.get(user or "", []) if ts - 86400 <= t <= ts} if user else set()
        vectors.append([
            1.0 if hour >= 22 or hour < 6 else 0.0,
            float(LOG_SEVERITY_LEVEL.get(log.get("severity", "info"), 1)),
            -math.log((etype_counts.get(log.get("event_type"), 0) + 1) / (total + 1)),
            float(min(fail_ip.count(log.get("ip_address"), ts, 3600), 100)),
            float(min(fail_user.count(user, ts, 3600), 100)),
            1.0 if is_public_ip(log.get("ip_address")) else 0.0,
            math.log1p(max(bytes_out, 0.0)),
            float(len(devices)),
            float(sum(w for p, w in SUSPICIOUS if p.search(text))),
            1.0 if user and PRIVILEGED.search(user) else 0.0,
            1.0 if port is not None and str(port).isdigit() and int(port) in RISKY_PORTS else 0.0,
            float(min(ip_events.count(log.get("ip_address"), ts, 600), 200)),
        ])
    return vectors
