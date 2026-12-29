"""Multi-format log parsing & normalization (Windows, Android, Linux/server, IoT, cloud).

Every parser returns the normalized log schema used by the frontend (`Log` in types/index.ts).
"""

import json
import re
from datetime import datetime, timezone
from typing import Any, Callable

from .utils import is_valid_ip, new_id, normalize_iso, now_iso

SOURCES = {"windows", "android", "server", "iot", "cloud"}
SOURCE_ALIASES = {
    "win": "windows", "winlog": "windows", "winlogbeat": "windows", "windows": "windows", "wineventlog": "windows",
    "android": "android", "mobile": "android", "ios": "android", "logcat": "android",
    "linux": "server", "syslog": "server", "server": "server", "apache": "server", "nginx": "server",
    "filebeat": "server", "unix": "server",
    "iot": "iot", "mqtt": "iot", "sensor": "iot", "camera": "iot", "embedded": "iot",
    "cloud": "cloud", "aws": "cloud", "azure": "cloud", "gcp": "cloud", "cloudtrail": "cloud", "k8s": "cloud",
}

SEVERITY_ALIASES = {
    "debug": "info", "trace": "info", "verbose": "info", "info": "info", "information": "info",
    "informational": "info", "notice": "info", "low": "info", "v": "info", "d": "info", "i": "info",
    "warn": "warning", "warning": "warning", "medium": "warning", "w": "warning",
    "err": "error", "error": "error", "high": "error", "e": "error", "failure": "error",
    "crit": "critical", "critical": "critical", "alert": "critical", "emerg": "critical", "emergency": "critical",
    "fatal": "critical", "f": "critical", "a": "critical", "severe": "critical",
}
# Syslog numeric severity (RFC 5424)
SYSLOG_SEVERITY = {0: "critical", 1: "critical", 2: "critical", 3: "error", 4: "warning", 5: "info", 6: "info", 7: "info"}

WINDOWS_EVENTS: dict[int, tuple[str, str, str]] = {
    4624: ("auth_success", "info", "An account was successfully logged on"),
    4625: ("auth_failure", "warning", "An account failed to log on"),
    4634: ("logoff", "info", "An account was logged off"),
    4648: ("explicit_credentials", "warning", "A logon was attempted using explicit credentials"),
    4672: ("privilege_escalation", "warning", "Special privileges assigned to new logon"),
    4688: ("process_creation", "info", "A new process has been created"),
    4697: ("service_installed", "error", "A service was installed in the system"),
    4698: ("scheduled_task_created", "error", "A scheduled task was created"),
    4720: ("user_created", "warning", "A user account was created"),
    4732: ("group_membership_change", "warning", "A member was added to a security-enabled local group"),
    4740: ("account_lockout", "error", "A user account was locked out"),
    1102: ("log_cleared", "critical", "The audit log was cleared"),
    7045: ("service_installed", "error", "A new service was installed in the system"),
    5156: ("network_connection", "info", "The Windows Filtering Platform has permitted a connection"),
}

# (regex, event_type, minimum severity)
KEYWORD_RULES: list[tuple[re.Pattern[str], str, str]] = [
    (re.compile(r"failed password|authentication fail|login fail|failed login|invalid user|logon fail|bad password", re.I),
     "auth_failure", "warning"),
    (re.compile(r"accepted (password|publickey)|login success|logged on|session opened", re.I), "auth_success", "info"),
    (re.compile(r"mimikatz|lsass|sekurlsa|procdump.*lsass", re.I), "credential_dumping", "critical"),
    (re.compile(r"powershell.*(-enc|-encodedcommand|iex|downloadstring)|cmd\.exe /c|certutil.*-urlcache", re.I),
     "suspicious_process", "error"),
    (re.compile(r"\bsudo\b|privilege|setuid|became root|su: ", re.I), "privilege_escalation", "warning"),
    (re.compile(r"wget |curl .*http|chmod \+x|/tmp/\S+|base64 -d|nc -e|bash -i", re.I), "suspicious_process", "error"),
    (re.compile(r"crontab|systemctl enable|new service|scheduled task|run key", re.I), "persistence", "warning"),
    (re.compile(r"audit log (was )?cleared|wevtutil cl|history -c|log cleared", re.I), "log_cleared", "critical"),
    (re.compile(r"port scan|nmap|masscan|syn scan", re.I), "port_scan", "warning"),
    (re.compile(r"ransom|encrypt(ed|ing) files|\.locked\b", re.I), "ransomware", "critical"),
    (re.compile(r"malware|trojan|virus detected|quarantine", re.I), "malware_detected", "critical"),
    (re.compile(r"send_sms|sms sent|premium sms|read_sms|receive_sms", re.I), "sms_activity", "warning"),
    (re.compile(r"permission (granted|requested)|requested permission", re.I), "permission_change", "info"),
    (re.compile(r"telnet|default credential", re.I), "iot_remote_access", "warning"),
    (re.compile(r"firmware", re.I), "firmware_change", "warning"),
    (re.compile(r"assumerole|putbucketpolicy|attachuserpolicy|createaccesskey|(create|delete|update|attach|detach|put)\w*(user|role|policy|group|loginprofile)", re.I), "iam_change", "warning"),
    (re.compile(r"getobject|download|exfil|upload", re.I), "data_transfer", "info"),
    (re.compile(r"connect(ion|ed)? to|outbound|dns query|tcp|udp", re.I), "network", "info"),
    (re.compile(r"process|exec|spawn|started", re.I), "process", "info"),
]

FIELD_ALIASES = {
    "timestamp": ["timestamp", "@timestamp", "time", "ts", "datetime", "date", "eventTime", "event_time", "TimeCreated"],
    "message": ["message", "msg", "log", "text", "description", "Message"],
    "severity": ["severity", "level", "log_level", "loglevel", "priority", "Level", "status_level"],
    "event_type": ["event_type", "event", "action", "eventName", "event_name", "type", "category"],
    "device_id": ["device_id", "device", "host", "hostname", "computer", "Computer", "device_name", "deviceId",
                  "agent_name"],
    "user": ["user", "username", "user_name", "account", "userIdentity", "TargetUserName", "SubjectUserName", "uid"],
    "ip_address": ["ip_address", "ip", "src_ip", "source_ip", "client_ip", "remote_addr", "sourceIPAddress",
                   "IpAddress", "clientip", "src"],
}


def _pick(record: dict[str, Any], key: str) -> Any:
    for alias in FIELD_ALIASES[key]:
        if alias in record and record[alias] not in (None, ""):
            return record[alias]
    return None


def _flat(value: Any) -> Any:
    if isinstance(value, dict):
        for k in ("name", "userName", "arn", "type", "id", "address", "ip", "original"):
            if k in value:
                return value[k]
        return json.dumps(value)
    return value


def normalize_severity(value: Any, default: str = "info") -> str:
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return SYSLOG_SEVERITY.get(int(value), default)
    text = str(value).strip().lower()
    if text.isdigit():
        return SYSLOG_SEVERITY.get(int(text), default)
    return SEVERITY_ALIASES.get(text, default)


def normalize_source(value: Any, default: str = "server") -> str:
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in SOURCES:
        return text
    for key, src in SOURCE_ALIASES.items():
        if key in text:
            return src
    return default


def _max_sev(a: str, b: str) -> str:
    order = ["info", "warning", "error", "critical"]
    return a if order.index(a) >= order.index(b) else b


GENERIC_EVENTS = {"generic", "log", "event", "process", "network"}
# Specific-but-benign types that a suspicious keyword match may upgrade (e.g. 4688 with an encoded PowerShell)
UPGRADABLE_EVENTS = {"process_creation", "windows_event", "app_start", "telemetry", "http_request", "api_call"}


def classify(message: str, event_type: str | None, severity: str) -> tuple[str, str]:
    """Derive an event_type (if missing/generic) and raise severity based on message keywords."""
    for pattern, etype, min_sev in KEYWORD_RULES:
        if pattern.search(message or ""):
            if not event_type or event_type in GENERIC_EVENTS or (
                    event_type in UPGRADABLE_EVENTS and etype not in GENERIC_EVENTS):
                event_type = etype
            if etype == event_type:
                severity = _max_sev(severity, min_sev)
            break
    return (event_type or "generic"), severity


def build_log(
    *,
    message: str,
    source: str,
    severity: str = "info",
    event_type: str | None = None,
    timestamp: Any = None,
    device_id: str | None = None,
    user: str | None = None,
    ip_address: str | None = None,
    metadata: dict[str, Any] | None = None,
    log_id: str | None = None,
) -> dict[str, Any]:
    event_type, severity = classify(message, event_type, severity)
    ip = str(ip_address) if ip_address else None
    meta = dict(metadata or {})
    if ip and not is_valid_ip(ip):
        meta["raw_ip"] = ip
        ip = None
    return {
        "id": log_id or new_id("log"),
        "timestamp": normalize_iso(timestamp) or now_iso(),
        "source": source,
        "severity": severity,
        "event_type": str(event_type),
        "message": message.strip()[:4000],
        "device_id": str(device_id) if device_id else None,
        "user": str(user) if user else None,
        "ip_address": ip,
        "metadata": meta,
    }


def parse_json_record(record: dict[str, Any], source_hint: str | None = None) -> dict[str, Any]:
    """Generic structured record (already-normalized logs, cloud JSON, Logstash/Filebeat output)."""
    known = {a for aliases in FIELD_ALIASES.values() for a in aliases} | {"source", "metadata", "id", "format", "raw"}
    message = _pick(record, "message") or record.get("raw")
    if not message and record.get("eventName"):
        actor = _flat(_pick(record, "user")) or "unknown principal"
        message = f"{record['eventName']} on {record.get('eventSource', 'cloud API')} by {actor}"
    message = message or json.dumps(record, default=str)[:500]
    meta = dict(record.get("metadata") or {})
    meta.update({k: v for k, v in record.items() if k not in known and not k.startswith("_")})
    if record.get("id"):
        meta["original_id"] = record["id"]  # never let collectors choose (and overwrite) evidence ids
    if record.get("eventName"):
        meta["event_name"] = record["eventName"]
    source = normalize_source(record.get("source") or source_hint, default="cloud" if "eventName" in record else "server")
    return build_log(
        message=str(message),
        source=source,
        severity=normalize_severity(_pick(record, "severity")),
        # CloudTrail eventName (e.g. CreateAccessKey) is classified from the message, not used verbatim
        event_type="api_call" if "eventName" in record and "event_type" not in record
        else _flat(_pick(record, "event_type")),
        timestamp=_pick(record, "timestamp"),
        device_id=_flat(_pick(record, "device_id")),
        user=_flat(_pick(record, "user")),
        ip_address=_flat(_pick(record, "ip_address")),
        metadata=meta,
    )


def parse_winevent(record: dict[str, Any], source_hint: str | None = None) -> dict[str, Any]:
    """Winlogbeat / Windows Event Log JSON (winlog.event_id, event_data...)."""
    winlog = record.get("winlog") or {}
    data = winlog.get("event_data") or record.get("event_data") or {}
    event_id = winlog.get("event_id") or record.get("event_id") or record.get("EventID")
    if event_id is None and isinstance(record.get("event"), dict):
        event_id = record["event"].get("code")
    event_id = int(event_id) if event_id not in (None, "") else None
    etype, sev, default_msg = WINDOWS_EVENTS.get(event_id or -1, ("windows_event", "info", "Windows event"))
    host = record.get("host")
    host = host.get("name") if isinstance(host, dict) else host
    _level = record.get("log", {}).get("level") if isinstance(record.get("log"), dict) else record.get("level")
    message = record.get("message") or f"{default_msg} (EventID {event_id})"
    meta = {"event_id": event_id, "channel": winlog.get("channel"), "provider": winlog.get("provider_name")}
    for key in ("NewProcessName", "CommandLine", "ParentProcessName", "LogonType", "ServiceName", "TaskName"):
        if data.get(key):
            meta[key] = data[key]
    if data.get("NewProcessName"):
        meta["process"] = str(data["NewProcessName"]).split("\\")[-1]
    return build_log(
        message=str(message) + (f" | {data['CommandLine']}" if data.get("CommandLine") else ""),
        source="windows",
        severity=_max_sev(sev, normalize_severity(_level)),
        event_type=etype,
        timestamp=record.get("@timestamp") or record.get("timestamp") or winlog.get("time_created"),
        device_id=winlog.get("computer_name") or host or record.get("device_id"),
        user=data.get("TargetUserName") or data.get("SubjectUserName") or record.get("user"),
        ip_address=data.get("IpAddress") if data.get("IpAddress") not in (None, "-") else record.get("ip_address"),
        metadata={k: v for k, v in meta.items() if v is not None},
        log_id=record.get("id"),
    )


SYSLOG_3164 = re.compile(
    r"^(?:<(?P<pri>\d{1,3})>)?(?P<ts>[A-Z][a-z]{2}\s+\d{1,2}\s\d{2}:\d{2}:\d{2})\s+(?P<host>\S+)\s+"
    r"(?P<app>[\w\-./]+)(?:\[(?P<pid>\d+)\])?:\s*(?P<msg>.*)$"
)
SYSLOG_5424 = re.compile(
    r"^<(?P<pri>\d{1,3})>\d\s+(?P<ts>\S+)\s+(?P<host>\S+)\s+(?P<app>\S+)\s+(?P<pid>\S+)\s+\S+\s+(?:-|\[.*?\])\s*(?P<msg>.*)$"
)
IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
USER_RE = re.compile(r"(?:for (?:invalid user )?|user[= ]|by )(?P<user>[\w.\-$]+)", re.I)
LOGCAT = re.compile(
    r"^(?P<date>\d{2}-\d{2})\s+(?P<time>\d{2}:\d{2}:\d{2}\.\d{3})\s+(?P<pid>\d+)\s+(?P<tid>\d+)\s+"
    r"(?P<level>[VDIWEFA])\s+(?P<tag>[^:]+?)\s*:\s(?P<msg>.*)$"
)
ACCESS_LOG = re.compile(
    r'^(?P<ip>\S+) \S+ (?P<user>\S+) \[(?P<ts>[^\]]+)\] "(?P<method>\S+) (?P<path>\S+) [^"]*" '
    r"(?P<status>\d{3}) (?P<bytes>\d+|-)"
)
CEF = re.compile(r"^CEF:\d+\|(?P<vendor>[^|]*)\|(?P<product>[^|]*)\|[^|]*\|(?P<sig>[^|]*)\|(?P<name>[^|]*)\|(?P<sev>[^|]*)\|(?P<ext>.*)$")


def _extract_entities(msg: str) -> tuple[str | None, str | None]:
    ip = IP_RE.search(msg)
    user = USER_RE.search(msg)
    return (ip.group(0) if ip else None), (user.group("user") if user else None)


def parse_syslog(line: str, source_hint: str | None = None) -> dict[str, Any]:
    m = SYSLOG_5424.match(line) or SYSLOG_3164.match(line)
    if not m:
        return parse_plain(line, source_hint)
    pri = int(m.group("pri")) if m.group("pri") else None
    ts: Any = m.group("ts")
    if m.re is SYSLOG_3164:
        year = datetime.now(timezone.utc).year
        try:
            ts = datetime.strptime(f"{year} {' '.join(ts.split())}", "%Y %b %d %H:%M:%S").replace(tzinfo=timezone.utc)
        except ValueError:
            ts = None
    msg = m.group("msg")
    ip, user = _extract_entities(msg)
    app = m.group("app")
    return build_log(
        message=f"{app}: {msg}",
        source=normalize_source(source_hint, "server"),
        severity=SYSLOG_SEVERITY.get(pri % 8, "info") if pri is not None else "info",
        timestamp=ts,
        device_id=m.group("host"),
        user=user,
        ip_address=ip,
        metadata={"app": app, "pid": m.group("pid"), "facility": (pri // 8) if pri is not None else None,
                  "process": app},
    )


def parse_logcat(line: str, source_hint: str | None = None) -> dict[str, Any]:
    m = LOGCAT.match(line)
    if not m:
        return parse_plain(line, source_hint or "android")
    year = datetime.now(timezone.utc).year
    ts = datetime.strptime(f"{year}-{m.group('date')} {m.group('time')}", "%Y-%m-%d %H:%M:%S.%f").replace(
        tzinfo=timezone.utc
    )
    msg = m.group("msg")
    ip, user = _extract_entities(msg)
    return build_log(
        message=f"{m.group('tag').strip()}: {msg}",
        source="android",
        severity=normalize_severity(m.group("level")),
        timestamp=ts,
        user=user,
        ip_address=ip,
        metadata={"tag": m.group("tag").strip(), "pid": int(m.group("pid")), "tid": int(m.group("tid")),
                  "process": m.group("tag").strip()},
    )


def parse_access_log(line: str, source_hint: str | None = None) -> dict[str, Any]:
    m = ACCESS_LOG.match(line)
    if not m:
        return parse_plain(line, source_hint)
    status = int(m.group("status"))
    try:
        ts: Any = datetime.strptime(m.group("ts"), "%d/%b/%Y:%H:%M:%S %z")
    except ValueError:
        ts = None
    sev = "error" if status >= 500 else "warning" if status in (401, 403, 404) else "info"
    etype = "auth_failure" if status in (401, 403) else "web_request"
    return build_log(
        message=f"{m.group('method')} {m.group('path')} -> {status}",
        source=normalize_source(source_hint, "server"),
        severity=sev,
        event_type=etype,
        timestamp=ts,
        user=None if m.group("user") == "-" else m.group("user"),
        ip_address=m.group("ip"),
        metadata={"method": m.group("method"), "path": m.group("path"), "status": status,
                  "bytes_out": 0 if m.group("bytes") == "-" else int(m.group("bytes"))},
    )


def parse_cef(line: str, source_hint: str | None = None) -> dict[str, Any]:
    m = CEF.match(line.strip())
    if not m:
        return parse_plain(line, source_hint)
    ext = dict(re.findall(r"(\w+)=((?:[^=](?!\s\w+=))*[^=]?)", m.group("ext")))
    ext = {k: v.strip() for k, v in ext.items()}
    sev_raw = m.group("sev")
    sev = normalize_severity(sev_raw)
    if sev_raw.isdigit():
        n = int(sev_raw)
        sev = "critical" if n >= 9 else "error" if n >= 7 else "warning" if n >= 4 else "info"
    return build_log(
        message=f"{m.group('vendor')} {m.group('product')}: {m.group('name')}",
        source=normalize_source(source_hint or m.group("product"), "server"),
        severity=sev,
        event_type=None,
        timestamp=ext.get("rt") or ext.get("end"),
        device_id=ext.get("dhost") or ext.get("shost"),
        user=ext.get("suser") or ext.get("duser"),
        ip_address=ext.get("src"),
        metadata={"signature_id": m.group("sig"), **ext},
    )


def parse_iot(record: dict[str, Any], source_hint: str | None = None) -> dict[str, Any]:
    record = dict(record)
    record.setdefault("source", "iot")
    if "message" not in record and "msg" not in record:
        metric = record.get("metric") or record.get("topic") or "telemetry"
        record["message"] = f"{metric}={record.get('value', '')} {record.get('unit', '')}".strip()
        record.setdefault("event_type", "telemetry")
    return parse_json_record(record, "iot")


def parse_plain(line: str, source_hint: str | None = None) -> dict[str, Any]:
    ip, user = _extract_entities(line)
    sev = "info"
    m = re.search(r"\b(DEBUG|INFO|NOTICE|WARN(?:ING)?|ERROR|ERR|CRIT(?:ICAL)?|FATAL|ALERT|EMERG)\b", line, re.I)
    if m:
        sev = normalize_severity(m.group(1))
    return build_log(message=line, source=normalize_source(source_hint), severity=sev, user=user, ip_address=ip)


LINE_PARSERS: dict[str, Callable[[str, str | None], dict[str, Any]]] = {
    "syslog": parse_syslog,
    "logcat": parse_logcat,
    "android": parse_logcat,
    "apache": parse_access_log,
    "nginx": parse_access_log,
    "access": parse_access_log,
    "cef": parse_cef,
    "plain": parse_plain,
    "text": parse_plain,
}
DICT_PARSERS: dict[str, Callable[[dict[str, Any], str | None], dict[str, Any]]] = {
    "json": parse_json_record,
    "normalized": parse_json_record,
    "cloud": parse_json_record,
    "cloudtrail": parse_json_record,
    "winevent": parse_winevent,
    "winlogbeat": parse_winevent,
    "windows": parse_winevent,
    "iot": parse_iot,
    "mqtt": parse_iot,
}


def detect_line_format(line: str) -> str:
    s = line.lstrip()
    if s.startswith("CEF:"):
        return "cef"
    if LOGCAT.match(s):
        return "logcat"
    if ACCESS_LOG.match(s):
        return "apache"
    if SYSLOG_5424.match(s) or SYSLOG_3164.match(s):
        return "syslog"
    return "plain"


def detect_dict_format(record: dict[str, Any]) -> str:
    if "winlog" in record or "event_id" in record or "EventID" in record:
        return "winevent"
    src = str(record.get("source", "")).lower()
    if src in ("iot", "mqtt") or "topic" in record or "metric" in record:
        return "iot"
    return "json"


def parse_record(record: Any, fmt: str | None = None, source_hint: str | None = None) -> dict[str, Any]:
    """Parse one raw record (string line or dict) into the normalized log schema."""
    fmt = (fmt or "").lower() or None
    if isinstance(record, dict):
        raw = record.get("raw")
        rec_fmt = (record.get("format") or fmt or "").lower() or None
        hint = record.get("source") or source_hint
        if isinstance(raw, str) and (rec_fmt in LINE_PARSERS or not rec_fmt):
            parsed = LINE_PARSERS.get(rec_fmt or detect_line_format(raw), parse_plain)(raw, hint)
            for key in ("device_id", "user", "ip_address"):
                if record.get(key) and not parsed.get(key):
                    parsed[key] = record[key]
            if record.get("source"):
                parsed["source"] = normalize_source(record["source"], parsed["source"])
            return parsed
        parser = DICT_PARSERS.get(rec_fmt or detect_dict_format(record), parse_json_record)
        return parser(record, hint)
    line = str(record)
    if line.lstrip().startswith("{"):
        try:
            return parse_record(json.loads(line), fmt, source_hint)
        except json.JSONDecodeError:
            pass
    return LINE_PARSERS.get(fmt or detect_line_format(line), parse_plain)(line, source_hint)
