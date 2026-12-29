"""Chain of custody: SHA-256 per log, per batch, and a hash chain linking every batch."""

from collections.abc import Callable

import hashlib
import json
import threading
from typing import Any

from ..storage import Repository
from .utils import new_id, now_iso

HASH_FIELDS = ("id", "timestamp", "source", "severity", "event_type", "message", "device_id", "user", "ip_address",
               "metadata")
GENESIS = "0" * 64
_lock = threading.Lock()


def canonical(log: dict[str, Any]) -> str:
    return json.dumps({k: log.get(k) for k in HASH_FIELDS}, sort_keys=True, separators=(",", ":"), default=str)


def log_hash(log: dict[str, Any]) -> str:
    return hashlib.sha256(canonical(log).encode()).hexdigest()


def batch_hash(log_hashes: list[str]) -> str:
    return hashlib.sha256("".join(log_hashes).encode()).hexdigest()


def chain_hash(previous: str, current_batch_hash: str) -> str:
    return hashlib.sha256(f"{previous}{current_batch_hash}".encode()).hexdigest()


def _last_record(repo: Repository) -> dict[str, Any] | None:
    items, _ = repo.search("custody", limit=1, sort_desc=True)
    return items[0] if items else None


def seal_batch(repo: Repository, logs: list[dict[str, Any]], collector: str | None,
               store: Callable[[], None] | None = None) -> dict[str, Any]:
    """Hash logs in place (sha256, batch_id), run `store`, then append a custody record to the chain.

    The record is only written if `store` succeeds, so failed writes never leave dangling batches.
    """
    with _lock:
        hashes = []
        record_id = new_id("batch")
        for log in logs:
            log["sha256"] = log_hash(log)
            log["batch_id"] = record_id
            hashes.append(log["sha256"])
        last = _last_record(repo)
        previous = last["chain_hash"] if last else GENESIS
        sequence = (last.get("sequence", 0) + 1) if last else 1
        if store:
            store()
        bh = batch_hash(hashes)
        record = {
            "id": record_id,
            "batch_id": record_id,
            "sequence": sequence,
            "timestamp": now_iso(),
            "collector": collector or "api",
            "log_count": len(logs),
            "log_ids": [log["id"] for log in logs],
            "batch_hash": bh,
            "previous_hash": previous,
            "chain_hash": chain_hash(previous, bh),
            "algorithm": "SHA-256",
        }
        repo.index("custody", record)
        return record


def verify_batch(repo: Repository, record: dict[str, Any]) -> dict[str, Any]:
    logs = repo.mget("logs", record["log_ids"])
    found = {log["id"]: log for log in logs}
    tampered, missing, hashes = [], [], []
    for log_id in record["log_ids"]:
        log = found.get(log_id)
        if log is None:
            missing.append(log_id)
            continue
        h = log_hash(log)
        hashes.append(h)
        if h != log.get("sha256"):
            tampered.append(log_id)
    recomputed = batch_hash(hashes)
    ok = not tampered and not missing and recomputed == record["batch_hash"]
    return {
        "batch_id": record["batch_id"],
        "valid": ok,
        "recomputed_batch_hash": recomputed,
        "stored_batch_hash": record["batch_hash"],
        "tampered_logs": tampered,
        "missing_logs": missing,
    }


def verify_chain(repo: Repository, limit: int = 100_000) -> dict[str, Any]:
    records, total = repo.search("custody", limit=limit, sort_desc=False)
    records.sort(key=lambda r: r.get("sequence", 0))
    previous = GENESIS
    broken_links, invalid_batches = [], []
    for rec in records:
        if rec["previous_hash"] != previous or chain_hash(previous, rec["batch_hash"]) != rec["chain_hash"]:
            broken_links.append(rec["batch_id"])
        result = verify_batch(repo, rec)
        if not result["valid"]:
            invalid_batches.append(result)
        previous = rec["chain_hash"]
    return {
        "valid": not broken_links and not invalid_batches,
        "batches_checked": len(records),
        "total_batches": total,
        "broken_links": broken_links,
        "invalid_batches": invalid_batches,
        "head_hash": previous,
        "verified_at": now_iso(),
    }
