"""Seed a fresh installation with the demo dataset (through the real ingestion pipeline)."""

import logging
from typing import Any

from ..storage.base import Repository
from . import demo, detection
from .ml import get_engine
from .pipeline import ingest
from .utils import new_id, now_iso

log = logging.getLogger(__name__)
COLLECTORS = {"windows": "winlogbeat", "server": "filebeat", "android": "python-agent-mobile",
              "iot": "python-agent-iot", "cloud": "cloudtrail-forwarder"}


def seed(repo: Repository, count: int = 1500, days: int = 7, force: bool = False) -> dict[str, Any]:
    existing = repo.count("logs")
    if existing and not force:
        return {"seeded": False, "reason": "logs index is not empty"}
    data = demo.generate(count, days)
    records = [r for r, _ in data]
    batches = 0
    for i in range(0, len(records), 250):
        chunk = records[i:i + 250]
        src = "winlogbeat" if "winlog" in chunk[0] else COLLECTORS.get(chunk[0].get("source", ""), "api")
        ingest(repo, chunk, collector=f"demo-{src}", detect=False)
        batches += 1
    logs, _ = repo.search("logs", limit=10_000, sort_desc=False)
    engine = get_engine()
    engine.train(logs)
    alerts: list[dict[str, Any]] = []
    for i in range(0, len(logs), 500):
        alerts += detection.persist(repo, detection.detect(logs[i:i + 500], engine, logs))
    alerts = repo.search("alerts", limit=1000)[0]
    if not existing:  # never touch triage state of real investigations
        _demo_workflow(repo, alerts)
    log.info("Seeded %d logs in %d sealed batches, %d alerts", len(logs), batches, len(alerts))
    return {"seeded": True, "logs": len(logs), "batches": batches, "alerts": len(alerts)}


def _demo_workflow(repo: Repository, alerts: list[dict[str, Any]]) -> None:
    """Give the demo realistic analyst state: a few triaged alerts and one open case."""
    by_rule = {a.get("rule"): a for a in alerts}
    for rule, status in (("port_scan", "resolved"), ("sms_activity", "acknowledged"),
                         ("credential_dumping", "investigating"), ("log_cleared", "investigating")):
        if rule in by_rule:
            repo.update("alerts", by_rule[rule]["id"], {"status": status})
    linked = [by_rule[r]["id"] for r in ("auth_failure", "credential_dumping", "log_cleared") if r in by_rule]
    if linked:
        case_id = new_id("CASE").upper()
        repo.index("cases", {
            "id": case_id, "case_id": case_id, "timestamp": now_iso(), "updated_at": now_iso(),
            "title": "Domain controller compromise via RDP brute force",
            "description": "Brute force from 185.220.101.47 followed by credential dumping and log clearing.",
            "status": "open", "severity": "critical", "created_by": "analyst", "alert_ids": linked,
            "notes": [{"id": new_id("note"), "content": "Isolated WIN-DC-01; memory image acquired.",
                       "created_by": "analyst", "timestamp": now_iso()}],
        })
