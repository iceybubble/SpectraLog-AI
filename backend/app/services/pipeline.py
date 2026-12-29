"""Ingestion pipeline: parse -> enrich -> seal (SHA-256 chain of custody) -> Elasticsearch -> detect."""

import logging
from datetime import timedelta
from typing import Any

from ..config import get_settings
from ..storage.base import Repository
from . import custody, detection, geoip
from .ml import get_engine
from .parsers import parse_record
from .utils import is_public_ip, iso, parse_ts

log = logging.getLogger(__name__)
MIN_TRAINING_LOGS = 200


def enrich(entry: dict[str, Any]) -> None:
    ip = entry.get("ip_address")
    if ip and is_public_ip(ip):
        g = geoip.lookup(ip)
        if g and g.get("lat") is not None:
            entry["geo"] = {"country": g["country"], "iso2": g["iso2"],
                            "location": {"lat": g["lat"], "lon": g["lng"]}}


def recent_context(repo: Repository, logs: list[dict[str, Any]], window: timedelta = timedelta(hours=1),
                   limit: int = 5000) -> list[dict[str, Any]]:
    stamps = [s for s in (parse_ts(entry["timestamp"]) for entry in logs) if s]
    if not stamps:
        return []
    items, _ = repo.search("logs", start=iso(min(stamps) - window), end=iso(max(stamps)), limit=limit)
    return items


def ensure_model(repo: Repository) -> None:
    engine = get_engine()
    if engine.is_trained:
        return
    sample, total = repo.search("logs", limit=5000)
    if total >= MIN_TRAINING_LOGS:
        engine.train(sample)
        log.info("Anomaly engine trained on %d logs", len(sample))


def run_detection(repo: Repository, logs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ensure_model(repo)
    context = recent_context(repo, logs)
    return detection.persist(repo, detection.detect(logs, get_engine(), context))


def ingest(repo: Repository, records: list[Any], *, collector: str | None = None, fmt: str | None = None,
           source: str | None = None, detect: bool = True) -> dict[str, Any]:
    parsed, errors = [], []
    for i, record in enumerate(records):
        try:
            entry = parse_record(record, fmt, source)
            enrich(entry)
            parsed.append(entry)
        except Exception as exc:  # keep the rest of the batch
            errors.append(f"record {i}: {exc}")
    if not parsed:
        return {"batch_id": "", "accepted": 0, "rejected": len(errors), "batch_hash": "", "chain_hash": "",
                "alerts_created": 0, "alert_ids": [], "errors": errors[:50]}
    record = custody.seal_batch(repo, parsed, collector, store=lambda: repo.bulk_index("logs", parsed))
    alerts = run_detection(repo, parsed) if detect and get_settings().detection_enabled else []
    return {
        "batch_id": record["batch_id"],
        "accepted": len(parsed),
        "rejected": len(errors),
        "batch_hash": record["batch_hash"],
        "chain_hash": record["chain_hash"],
        "alerts_created": len(alerts),
        "alert_ids": [a["id"] for a in alerts],
        "errors": errors[:50],
    }
