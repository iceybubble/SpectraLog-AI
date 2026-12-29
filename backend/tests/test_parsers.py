from app.services.custody import batch_hash, canonical, log_hash
from app.services.parsers import detect_line_format, parse_record


def test_winlogbeat_failed_logon():
    log = parse_record({"winlog": {"event_id": 4625, "computer_name": "WIN-DC-01",
                                   "event_data": {"TargetUserName": "administrator", "IpAddress": "185.220.101.47"}},
                        "@timestamp": "2026-12-28T10:00:00Z", "message": "An account failed to log on."})
    assert log["source"] == "windows"
    assert log["event_type"] == "auth_failure"
    assert log["device_id"] == "WIN-DC-01"
    assert log["user"] == "administrator"
    assert log["ip_address"] == "185.220.101.47"


def test_syslog_ssh_failure():
    log = parse_record("<34>Oct 11 22:14:15 srv1 sshd[123]: Failed password for root from 222.186.1.9 port 22 ssh2")
    assert log["source"] == "server"
    assert log["event_type"] == "auth_failure"
    assert log["ip_address"] == "222.186.1.9"
    assert log["device_id"] == "srv1"


def test_line_format_detection():
    assert detect_line_format('10.0.0.1 - - [28/Dec/2026:10:00:00 +0000] "GET / HTTP/1.1" 200 12') == "apache"
    assert detect_line_format("CEF:0|Vendor|FW|1.0|100|Port scan|7|src=1.2.3.4") == "cef"
    assert detect_line_format("12-29 10:00:00.000  1234  1234 W SmsManager: sent") == "logcat"


def test_suspicious_process_is_upgraded():
    log = parse_record({"source": "windows", "event_type": "process_creation",
                        "message": "powershell.exe -nop -w hidden -enc SQBFAFgA"})
    assert log["event_type"] == "suspicious_process"
    assert log["severity"] in ("error", "critical")


def test_log_hash_is_stable_and_tamper_evident():
    log = parse_record({"source": "iot", "message": "MQTT publish ok", "device_id": "CAM-01"})
    h = log_hash(log)
    assert h == log_hash(dict(log)) and len(h) == 64
    assert log_hash({**log, "message": "tampered"}) != h
    assert canonical(log) == canonical(dict(reversed(list(log.items()))))
    assert batch_hash([h, h]) != batch_hash([h])
