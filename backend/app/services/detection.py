"""Alert generation: correlation rules + ML anomaly ensemble -> alerts-* index."""

import hashlib
from collections import defaultdict
from typing import Any

from ..storage.base import Repository
from . import sequence
from .ml import AnomalyEngine
from .utils import ALERT_SEVERITY_LEVEL, SOURCE_LABELS, parse_ts, to_float

# event_type -> (title, severity, category, mitre, min_count)
RULES: dict[str, tuple[str, str, str, list[str], int]] = {
    "auth_failure": ("Brute-force authentication attempts", "high", "credential_access",
                     ["TA0006 Credential Access", "T1110 Brute Force"], 5),
    "account_lockout": ("Account lockout after repeated failures", "medium", "credential_access",
                        ["TA0006 Credential Access", "T1110 Brute Force"], 1),
    "credential_dumping": ("Credential dumping tool detected", "critical", "credential_access",
                           ["TA0006 Credential Access", "T1003 OS Credential Dumping"], 1),
    "suspicious_process": ("Suspicious command execution", "high", "execution",
                           ["TA0002 Execution", "T1059 Command and Scripting Interpreter"], 1),
    "privilege_escalation": ("Privilege escalation activity", "medium", "privilege_escalation",
                             ["TA0004 Privilege Escalation", "T1078 Valid Accounts"], 3),
    "explicit_credentials": ("Logon with explicit credentials", "medium", "lateral_movement",
                             ["TA0008 Lateral Movement", "T1550 Use Alternate Authentication Material"], 3),
    "persistence": ("Persistence mechanism created", "high", "persistence",
                    ["TA0003 Persistence", "T1053 Scheduled Task/Job"], 1),
    "service_installed": ("New service installed", "high", "persistence",
                          ["TA0003 Persistence", "T1543 Create or Modify System Process"], 1),
    "scheduled_task_created": ("Scheduled task created", "high", "persistence",
                               ["TA0003 Persistence", "T1053.005 Scheduled Task"], 1),
    "user_created": ("New local account created", "medium", "persistence",
                     ["TA0003 Persistence", "T1136 Create Account"], 1),
    "group_membership_change": ("Privileged group membership changed", "high", "privilege_escalation",
                                ["TA0004 Privilege Escalation", "T1098 Account Manipulation"], 1),
    "log_cleared": ("Audit log cleared (anti-forensics)", "critical", "defense_evasion",
                    ["TA0005 Defense Evasion", "T1070.001 Clear Windows Event Logs"], 1),
    "port_scan": ("Network reconnaissance / port scan", "medium", "discovery",
                  ["TA0007 Discovery", "T1046 Network Service Discovery"], 1),
    "ransomware": ("Ransomware file encryption activity", "critical", "impact",
                   ["TA0040 Impact", "T1486 Data Encrypted for Impact"], 1),
    "malware_detected": ("Malware detected on device", "high", "execution",
                         ["TA0002 Execution", "T1204 User Execution"], 1),
    "sms_activity": ("Suspicious SMS activity on mobile device", "medium", "mobile_fraud",
                     ["TA0040 Impact", "T1582 SMS Control"], 2),
    "iot_remote_access": ("IoT remote access with default credentials", "high", "initial_access",
                          ["TA0001 Initial Access", "T1078.001 Default Accounts"], 1),
    "firmware_change": ("Unexpected IoT firmware change", "medium", "persistence",
                        ["TA0003 Persistence", "T1542 Pre-OS Boot"], 1),
    "iam_change": ("Cloud IAM privilege change", "high", "persistence",
                   ["TA0003 Persistence", "T1098 Account Manipulation"], 1),
}
EXFIL_BYTES = 50 * 1024 * 1024
LEVEL_TO_SEV = {1: "low", 2: "medium", 3: "high", 4: "critical"}


def _key(log: dict[str, Any], prefer_ip: bool) -> str:
    if prefer_ip and log.get("ip_address"):
        return f"ip:{log['ip_address']}"
    return f"dev:{log.get('device_id') or log.get('ip_address') or log.get('user') or 'unknown'}"


def _alert_id(rule: str, key: str, ts: str | None) -> str:
    dt = parse_ts(ts)
    bucket = dt.strftime("%Y%m%d") if dt else "na"
    return "alert-" + hashlib.sha1(f"{rule}|{key}|{bucket}".encode()).hexdigest()[:12]


def _severity_from_score(score: float) -> str:
    return "critical" if score >= 0.85 else "high" if score >= 0.7 else "medium"


def _describe(rule: str, logs: list[dict[str, Any]], title: str) -> str:
    first = logs[0]
    who = ", ".join(sorted({x for log in logs for x in (log.get("user"),) if x})[:3]) or "unknown account"
    where = first.get("device_id") or "unknown device"
    ips = sorted({log["ip_address"] for log in logs if log.get("ip_address")})
    src = SOURCE_LABELS.get(first.get("source", ""), first.get("source", ""))
    ip_text = f" from {', '.join(ips[:3])}" if ips else ""
    return (f"{title}: {len(logs)} correlated {src} event(s) on {where}{ip_text} involving {who}. "
            f"Latest: {logs[-1].get('message', '')[:200]}")


def _make_alert(rule: str, key: str, logs: list[dict[str, Any]], title: str, severity: str, category: str,
                mitre: list[str], scores: dict[str, float]) -> dict[str, Any]:
    logs = sorted(logs, key=lambda log: log["timestamp"])
    last = logs[-1]
    anomaly = max((scores.get(log["id"], 0.0) for log in logs), default=0.0)
    rule_conf = min(0.95, 0.6 + 0.04 * len(logs) + 0.05 * ALERT_SEVERITY_LEVEL.get(severity, 1))
    pick = lambda f: next((log[f] for log in reversed(logs) if log.get(f)), None)  # noqa: E731
    return {
        "id": _alert_id(rule, key, logs[0]["timestamp"]),
        "timestamp": last["timestamp"],
        "first_seen": logs[0]["timestamp"],
        "title": f"{title} on {last.get('device_id') or pick('ip_address') or 'unknown'}",
        "description": _describe(rule, logs, title),
        "severity": severity,
        "status": "open",
        "source": last.get("source", "server"),
        "category": category,
        "rule": rule,
        "related_logs": [log["id"] for log in logs],
        "mitre_tactics": mitre,
        "confidence": round(max(rule_conf, anomaly) if rule != "ml_anomaly" else anomaly, 3),
        "anomaly_score": round(anomaly, 4),
        "device_id": pick("device_id"),
        "user": pick("user"),
        "ip_address": pick("ip_address"),
    }


def detect(logs: list[dict[str, Any]], engine: AnomalyEngine, context: list[dict[str, Any]] | None = None
           ) -> list[dict[str, Any]]:
    """Return alert documents (not yet persisted) for a batch of normalized logs."""
    if not logs:
        return []
    scored = engine.score(logs, context) if engine.is_trained else [{"score": 0.0, "anomalous": False}] * len(logs)
    scores = {log["id"]: s["score"] for log, s in zip(logs, scored)}
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    covered: set[str] = set()

    pool = {log["id"]: log for log in (context or [])}
    pool.update({log["id"]: log for log in logs})
    for log in logs:
        rule = log.get("event_type")
        meta = log.get("metadata") or {}
        if rule == "data_transfer" and to_float(meta.get("bytes_out") or meta.get("bytes")) >= EXFIL_BYTES:
            groups[("exfiltration", _key(log, False))].append(log)
        elif rule in RULES:
            groups[(rule, _key(log, rule in ("auth_failure", "port_scan")))].append(log)

    alerts = []
    for (rule, key), members in groups.items():
        if rule == "exfiltration":
            alerts.append(_make_alert(rule, key, members, "Possible data exfiltration", "high", "exfiltration",
                                      ["TA0010 Exfiltration", "T1567 Exfiltration Over Web Service"], scores))
            covered.update(log["id"] for log in members)
            continue
        title, severity, category, mitre, min_count = RULES[rule]
        if min_count > 1:
            # count the whole window (batch + recent context) so slow attacks still trigger
            prefer_ip = rule in ("auth_failure", "port_scan")
            window = [p for p in pool.values() if p.get("event_type") == rule and _key(p, prefer_ip) == key]
            if len(window) < min_count:
                continue
            members = window
        alerts.append(_make_alert(rule, key, members, title, severity, category, mitre, scores))
        covered.update(log["id"] for log in members)

    batch_devices = {log.get("device_id") for log in logs}
    categories = {rule: spec[2] for rule, spec in RULES.items()}
    for chain in sequence.find_chains(list(pool.values()), categories):
        if chain["device"] not in batch_devices:
            continue
        alert = _make_alert("attack_sequence", chain["device"], chain["logs"], "Multi-stage attack sequence",
                            "critical", "attack_chain", ["Kill chain: " + " -> ".join(chain["stages"])], scores)
        alert["sequence_rarity"] = chain["rarity"]
        alert["kill_chain"] = chain["stages"]
        alert["description"] += f" Kill-chain progression: {' -> '.join(chain['stages'])} (Markov rarity {chain['rarity']})."
        alerts.append(alert)

    anomalies: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for log, s in zip(logs, scored):
        if s["anomalous"] and log["id"] not in covered and log.get("severity") != "info":
            anomalies[_key(log, False)].append(log)
    for key, members in anomalies.items():
        top = max(scores[log["id"]] for log in members)
        src = SOURCE_LABELS.get(members[0].get("source", ""), "")
        alerts.append(_make_alert("ml_anomaly", key, members, f"Anomalous {src} behaviour",
                                  _severity_from_score(top), "anomaly", ["ML Anomaly"], scores))
    return alerts


def persist(repo: Repository, alerts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Upsert alerts, merging related logs into an existing alert for the same rule/entity/day."""
    if not alerts:
        return []
    existing = {a["id"]: a for a in repo.mget("alerts", [a["id"] for a in alerts])}
    out = []
    for alert in alerts:
        prev = existing.get(alert["id"])
        if prev:
            keep = ("status", "first_seen", "explanation", "case_id")
            merged = list(dict.fromkeys(prev.get("related_logs", []) + alert["related_logs"]))
            alert = {**prev, **{k: v for k, v in alert.items() if k not in keep},
                     "related_logs": merged,
                     "confidence": max(prev.get("confidence") or 0, alert["confidence"]),
                     "anomaly_score": max(prev.get("anomaly_score") or 0, alert["anomaly_score"])}
            alert.pop("explanation", None)
            if ALERT_SEVERITY_LEVEL[prev["severity"]] > ALERT_SEVERITY_LEVEL[alert["severity"]]:
                alert["severity"] = prev["severity"]
        out.append(alert)
    repo.bulk_index("alerts", out)
    return out
