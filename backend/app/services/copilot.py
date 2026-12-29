"""LLM SOC Copilot: natural language -> log queries, alert explanations, incident summaries.

Uses any OpenAI-compatible chat endpoint when SPECTRALOG_LLM_API_KEY is set (OpenAI, Azure OpenAI, Ollama,
LM Studio...). Without a key it uses a deterministic template engine built on the XAI output.
"""

import json
import logging
import re
from datetime import timedelta
from typing import Any

import httpx

from ..config import get_settings
from .utils import iso, now_iso, utcnow

log = logging.getLogger(__name__)

SOURCE_WORDS = {"windows": "windows", "android": "android", "mobile": "android", "phone": "android",
                "iot": "iot", "camera": "iot", "linux": "server", "server": "server", "cloud": "cloud",
                "aws": "cloud", "azure": "cloud"}
SEVERITY_WORDS = {"critical": "critical", "error": "error", "errors": "error", "warning": "warning",
                  "warnings": "warning", "info": "info"}
ALERT_SEVERITY_WORDS = {"critical": "critical", "high": "high", "medium": "medium", "low": "low"}
EVENT_WORDS = [
    (r"failed (login|logon|auth\w*)|brute.?force|login fail", "auth_failure"),
    (r"successful (login|logon)|logged on", "auth_success"),
    (r"ransom", "ransomware"), (r"malware|trojan", "malware_detected"), (r"\bsms\b", "sms_activity"),
    (r"port ?scan|recon", "port_scan"), (r"privilege|sudo|escalat", "privilege_escalation"),
    (r"exfil|download|transfer", "data_transfer"), (r"powershell|suspicious (process|command)", "suspicious_process"),
    (r"credential dump|mimikatz|lsass", "credential_dumping"), (r"log(s)? clear", "log_cleared"),
    (r"persist|scheduled task|cron", "persistence"), (r"iam|access key", "iam_change"),
    (r"telnet|default cred", "iot_remote_access"), (r"firmware", "firmware_change"),
]
IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
DEVICE_RE = re.compile(r"\b[A-Z][A-Z0-9]+(?:-[A-Z0-9]+)+\b")
USER_RE = re.compile(r"\b(?:user|account|by)\s+([\w.$-]+)", re.I)
TIME_RE = re.compile(r"(?:last|past)\s+(\d+)?\s*(minute|hour|day|week)s?", re.I)
STATUS_WORDS = {"open": "open", "acknowledged": "acknowledged", "investigating": "investigating",
                "resolved": "resolved"}

RECOMMENDATIONS = {
    "credential_access": ["Reset credentials for targeted accounts and enforce MFA",
                          "Block the offending source IPs at the perimeter firewall",
                          "Review successful logons from the same source after the failures"],
    "execution": ["Isolate the host from the network", "Collect a memory image before rebooting",
                  "Hunt for the same command line across all endpoints"],
    "persistence": ["Remove the persistence mechanism and verify autoruns",
                    "Check other hosts for the same service/task/cron artefacts"],
    "privilege_escalation": ["Review privileged group membership and recent grants",
                             "Validate the change against an approved change ticket"],
    "defense_evasion": ["Preserve remaining logs and forward them off-host immediately",
                        "Treat the host as compromised and start a full forensic acquisition"],
    "impact": ["Disconnect affected hosts and shares immediately", "Restore from offline backups after scoping",
               "Notify incident response leadership and legal"],
    "exfiltration": ["Revoke the access keys / sessions involved", "Quantify the data accessed for breach assessment",
                     "Block the destination IP and review egress rules"],
    "mobile_fraud": ["Quarantine the device via MDM and uninstall the offending app",
                     "Check carrier billing for premium SMS charges"],
    "initial_access": ["Change default credentials and disable telnet on IoT devices",
                       "Segment IoT devices into an isolated VLAN"],
    "discovery": ["Block the scanning source", "Verify exposed services against the asset inventory"],
    "anomaly": ["Validate the anomalous behaviour with the device owner",
                "Correlate with adjacent events in the timeline view"],
}


def parse_question(question: str) -> dict[str, Any]:
    """Rule-based natural-language -> structured query (always available, also used to validate LLM output)."""
    q = question.strip()
    low = q.lower()
    collection = "alerts" if re.search(r"\balerts?\b|incident", low) else "logs"
    filters: dict[str, Any] = {}
    sources = sorted({v for k, v in SOURCE_WORDS.items() if re.search(rf"\b{k}\b", low)})
    if sources:
        filters["source"] = sources
    sev_map = ALERT_SEVERITY_WORDS if collection == "alerts" else SEVERITY_WORDS
    sevs = sorted({v for k, v in sev_map.items() if re.search(rf"\b{k}\b", low)})
    if sevs:
        filters["severity"] = sevs
    if collection == "logs":
        events = sorted({e for pat, e in EVENT_WORDS if re.search(pat, low)})
        if events:
            filters["event_type"] = events
    else:
        statuses = sorted({v for k, v in STATUS_WORDS.items() if re.search(rf"\b{k}\b", low)})
        if statuses:
            filters["status"] = statuses
    ips = IP_RE.findall(q)
    if ips:
        filters["ip_address"] = ips
    devices = DEVICE_RE.findall(q)
    if devices:
        filters["device_id"] = devices
    users = [u for u in USER_RE.findall(q) if u.lower() not in ("the", "a", "an", "ip")]
    if users:
        filters["user"] = users
    if collection == "logs" and "severity" not in filters and re.search(r"suspicious|anomal|malicious|unusual", low):
        filters["severity"] = ["warning", "error", "critical"]
    start = end = None
    midnight = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    m = TIME_RE.search(low)
    if re.search(r"last night|overnight|tonight", low):
        start, end = iso(midnight - timedelta(hours=6)), iso(midnight + timedelta(hours=6))
    elif m:
        n = int(m.group(1) or 1)
        unit = {"minute": "minutes", "hour": "hours", "day": "days", "week": "weeks"}[m.group(2)]
        start = iso(utcnow() - timedelta(**{unit: n}))
    elif "today" in low:
        start = iso(midnight)
    elif "yesterday" in low:
        start, end = iso(midnight - timedelta(days=1)), iso(midnight)
    return {"collection": collection, "filters": filters, "start": start, "end": end, "text": None}


def llm_enabled() -> bool:
    return bool(get_settings().llm_api_key)


def llm_chat(system: str, user: str, temperature: float = 0.2) -> str | None:
    s = get_settings()
    if not s.llm_api_key:
        return None
    try:
        r = httpx.post(
            f"{s.llm_base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {s.llm_api_key}"},
            json={"model": s.llm_model, "temperature": temperature,
                  "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]},
            timeout=s.llm_timeout_seconds,
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"].strip()
    except Exception as exc:
        log.warning("LLM call failed, using template engine: %s", exc)
        return None


QUERY_SYSTEM = (
    "Translate the analyst question into a JSON search for a SIEM. Reply with JSON only: "
    '{"collection": "logs"|"alerts", "filters": {field: [values]}, "start": ISO8601|null, "text": string|null}. '
    "Log fields: source(windows,android,server,iot,cloud), severity(info,warning,error,critical), event_type, "
    "device_id, user, ip_address. Alert fields: severity(low,medium,high,critical), status, category, device_id, "
    "user, ip_address. Current UTC time: {now}."
)


def nl_to_query(question: str) -> dict[str, Any]:
    query = parse_question(question)
    query["engine"] = "rules"
    raw = llm_chat(QUERY_SYSTEM.replace("{now}", now_iso()), question, 0)
    if raw:
        try:
            data = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
            if data.get("collection") in ("logs", "alerts") and isinstance(data.get("filters", {}), dict):
                query = {"collection": data["collection"], "end": None, "engine": "llm",
                         "filters": {k: v for k, v in data.get("filters", {}).items() if v},
                         "start": data.get("start"), "text": data.get("text")}
        except (ValueError, TypeError):
            pass
    return query


def _alert_context(alert: dict[str, Any], explanation: dict[str, Any], logs: list[dict[str, Any]]) -> str:
    lines = [f"Alert: {alert['title']} | severity={alert['severity']} | status={alert['status']} | "
             f"category={alert.get('category')} | MITRE={', '.join(alert.get('mitre_tactics') or [])}",
             f"Description: {alert['description']}",
             "Top XAI factors: " + "; ".join(f"{f['name']}={f['value']} (impact {f['impact']:+.2f})"
                                             for f in explanation.get("features", [])[:5]),
             "Evidence logs:"]
    lines += [f"- {x['timestamp']} [{x['source']}/{x['severity']}] {x.get('device_id')} {x.get('user')} "
              f"{x.get('ip_address')}: {x['message'][:180]}" for x in logs[:25]]
    return "\n".join(lines)


def recommendations(alert: dict[str, Any]) -> list[str]:
    recs = list(RECOMMENDATIONS.get(alert.get("category") or "anomaly", RECOMMENDATIONS["anomaly"]))
    if alert.get("severity") in ("high", "critical"):
        recs.append("Open a forensic case and preserve the sealed evidence batches (chain of custody)")
    return recs


def template_summary(alert: dict[str, Any], explanation: dict[str, Any], logs: list[dict[str, Any]]) -> str:
    first = logs[0]["timestamp"] if logs else alert.get("first_seen", alert["timestamp"])
    entities = ", ".join(x for x in (alert.get("device_id"), alert.get("user"), alert.get("ip_address")) if x)
    drivers = ", ".join(f["name"].replace("_", " ") for f in explanation.get("features", [])[:3] if f["impact"] > 0)
    return (f"{alert['severity'].upper()} {alert.get('category', 'security').replace('_', ' ')} incident: "
            f"{alert['title']}. Activity spans {first} to {alert['timestamp']} and involves {entities or 'n/a'}. "
            f"{len(alert.get('related_logs', []))} correlated events were sealed under SHA-256 chain of custody. "
            f"The ML ensemble scored it {alert.get('anomaly_score') or 0:.2f}; main drivers: {drivers or 'rule match'}. "
            f"Mapped techniques: {', '.join(alert.get('mitre_tactics') or ['n/a'])}.")


def investigate(alert: dict[str, Any], explanation: dict[str, Any], logs: list[dict[str, Any]],
                question: str | None = None, analyst_notes: str | None = None,
                include_recommendations: bool = True) -> dict[str, Any]:
    summary = template_summary(alert, explanation, logs)
    reasoning = explanation.get("reasoning") or ""
    source = "template-engine+xai"
    context = _alert_context(alert, explanation, logs)
    prompt = (f"{context}\n\nAnalyst notes: {analyst_notes or 'none'}\nQuestion: "
              f"{question or 'Explain this alert, the likely attack chain and its impact.'}")
    answer = llm_chat("You are a senior SOC / digital forensics analyst. Be precise, cite evidence timestamps, "
                      "and never invent facts not in the evidence.", prompt)
    if answer:
        reasoning, source = answer, f"llm:{get_settings().llm_model}+xai"
    elif question:
        reasoning = f"Q: {question}\n{reasoning}\nEvidence: " + "; ".join(
            f"{x['timestamp']} {x['message'][:120]}" for x in logs[:5])
    return {
        "alert_id": alert["id"],
        "phase": "phase_4_llm_copilot",
        "summary": summary,
        "reasoning": reasoning,
        "recommendations": recommendations(alert) if include_recommendations else [],
        "confidence": float(alert.get("confidence") or 0.0),
        "generated_at": now_iso(),
        "source": source,
    }
