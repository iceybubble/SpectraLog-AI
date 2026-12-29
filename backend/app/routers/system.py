"""Health, chain of custody / evidence, audit trail, ML engine and benchmarking."""

import time
from typing import Any

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from ..deps import repo
from ..schemas import paginate
from ..services import custody, demo
from ..services.auth import audit, require
from ..services.custody import log_hash
from ..services.features import featurize
from ..services.ml import AnomalyEngine, get_engine
from ..services.parsers import parse_record
from ..services.seeding import seed

router = APIRouter(tags=["system"])


@router.get("/health")
def health(r=Depends(repo)) -> dict[str, Any]:
    return {**r.health(), "model": get_engine().status()}


@router.get("/evidence/custody")
def custody_records(limit: int = Query(50, ge=1, le=1000), offset: int = Query(0, ge=0), r=Depends(repo),
                    user=Depends(require("evidence:read"))) -> dict[str, Any]:
    items, total = r.search("custody", limit=limit, offset=offset)
    audit(user, "evidence.custody.list", "custody")
    return paginate(items, total, limit, offset)


@router.get("/evidence/custody/verify")
def verify_all(r=Depends(repo), user=Depends(require("evidence:read"))) -> dict[str, Any]:
    result = custody.verify_chain(r)
    audit(user, "evidence.verify_chain", "custody", {"valid": result["valid"]})
    return result


@router.get("/evidence/custody/{batch_id}/verify")
def verify_one(batch_id: str, r=Depends(repo), user=Depends(require("evidence:read"))) -> dict[str, Any]:
    record = r.get("custody", batch_id)
    if not record:
        raise HTTPException(404, "Batch not found")
    audit(user, "evidence.verify_batch", batch_id)
    return {**custody.verify_batch(r, record), "record": record}


@router.get("/evidence/logs/{log_id}/verify")
def verify_log(log_id: str, r=Depends(repo), user=Depends(require("evidence:read"))) -> dict[str, Any]:
    log = r.get("logs", log_id)
    if not log:
        raise HTTPException(404, "Log not found")
    audit(user, "evidence.verify_log", log_id)
    current = log_hash(log)
    return {"log_id": log_id, "stored_sha256": log.get("sha256"), "computed_sha256": current,
            "valid": current == log.get("sha256"), "batch_id": log.get("batch_id")}


@router.get("/audit")
def audit_trail(actor: str | None = None, action: str | None = None, limit: int = Query(50, ge=1, le=1000),
                offset: int = Query(0, ge=0), r=Depends(repo), _=Depends(require("audit:read"))) -> dict[str, Any]:
    filters = {k: [v] for k, v in (("actor", actor), ("action", action)) if v}
    items, total = r.search("audit", filters=filters, limit=limit, offset=offset)
    return paginate(items, total, limit, offset)


@router.get("/ml/status")
def ml_status(_=Depends(require("alerts:read"))) -> dict[str, Any]:
    return get_engine().status()


@router.post("/ml/train")
def ml_train(sample: int = Query(10_000, ge=50, le=10_000), r=Depends(repo), user=Depends(require("ml:train"))
             ) -> dict[str, Any]:
    logs, _n = r.search("logs", limit=sample)
    try:
        status = get_engine().train(logs)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    audit(user, "ml.train", "anomaly_engine", {"samples": len(logs)})
    return status


class ScoreBody(BaseModel):
    records: list[Any]
    format: str | None = None


@router.post("/ml/score")
def ml_score(body: ScoreBody, _=Depends(require("logs:read"))) -> list[dict[str, Any]]:
    """Score records without storing them (what-if analysis)."""
    logs = [parse_record(x, body.format) for x in body.records[:5000]]
    return [{"log": log, **s} for log, s in zip(logs, get_engine().score(logs))]


@router.post("/admin/seed")
def reseed(force: bool = False, r=Depends(repo), user=Depends(require("users:manage"))) -> dict[str, Any]:
    audit(user, "admin.seed", "demo", {"force": force})
    return seed(r, force=force)


@router.post("/benchmark/run")
def benchmark(n: int = Query(3000, ge=200, le=50_000), r=Depends(repo), user=Depends(require("ml:train"))
              ) -> dict[str, Any]:
    """Parsing/featurisation/scoring throughput, ML accuracy on labelled synthetic data, query latency."""
    from sklearn.metrics import f1_score, precision_score, recall_score, roc_auc_score

    data = demo.generate(n, 7, seed=int(time.time()) % 10_000)
    t0 = time.perf_counter()
    logs = [parse_record(rec) for rec, _ in data]
    t_parse = time.perf_counter() - t0
    t0 = time.perf_counter()
    X = np.asarray(featurize(logs), dtype=float)
    t_feat = time.perf_counter() - t0
    engine = get_engine()
    if not engine.is_trained:
        raise HTTPException(400, "Train the anomaly engine first")
    t0 = time.perf_counter()
    scores = engine.score_matrix(X)
    t_score = time.perf_counter() - t0
    y = np.array([1 if s else 0 for _, s in data])
    pred = (scores >= engine.threshold).astype(int)
    fresh = AnomalyEngine("/nonexistent", engine.contamination, engine.threshold)
    latencies = []
    for q in ({"severity": ["critical"]}, {"source": ["windows"]}, {"event_type": ["auth_failure"]}):
        t0 = time.perf_counter()
        r.search("logs", filters=q, limit=50)
        latencies.append((time.perf_counter() - t0) * 1000)
    t0 = time.perf_counter()
    r.search("logs", text="powershell", limit=50)
    latencies.append((time.perf_counter() - t0) * 1000)
    del fresh
    result = {
        "samples": len(logs), "attack_samples": int(y.sum()),
        "throughput_logs_per_sec": {"parse": round(len(logs) / t_parse), "featurize": round(len(logs) / t_feat),
                                    "score": round(len(logs) / max(t_score, 1e-9)),
                                    "end_to_end": round(len(logs) / (t_parse + t_feat + t_score))},
        "model_accuracy": {"precision": round(float(precision_score(y, pred, zero_division=0)), 3),
                           "recall": round(float(recall_score(y, pred, zero_division=0)), 3),
                           "f1": round(float(f1_score(y, pred, zero_division=0)), 3),
                           "roc_auc": round(float(roc_auc_score(y, scores)), 3) if 0 < y.sum() < len(y) else None,
                           "threshold": engine.threshold},
        "query_latency_ms": {"p50": round(float(np.percentile(latencies, 50)), 1),
                             "max": round(max(latencies), 1)},
    }
    audit(user, "benchmark.run", "system", {"samples": len(logs)})
    return result
