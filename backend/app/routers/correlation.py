from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from ..deps import build_filters, repo, time_range
from ..services.auth import require
from ..services.utils import LOG_SEVERITY_LEVEL

router = APIRouter(prefix="/correlation", tags=["correlation"])


@router.get("/timeline")
def timeline(start_time: str | None = None, end_time: str | None = None, source: str | None = None,
             device_id: str | None = None, alert_id: str | None = None, limit: int = Query(2000, ge=1, le=10_000),
             r=Depends(repo), _=Depends(require("logs:read"))) -> list[dict[str, Any]]:
    if alert_id:
        alert = r.get("alerts", alert_id)
        if not alert:
            raise HTTPException(404, "Alert not found")
        logs = sorted(r.mget("logs", alert.get("related_logs", [])[:limit]), key=lambda x: x["timestamp"])
    else:
        start, end = time_range(start_time, end_time)
        logs, _n = r.search("logs", filters=build_filters(source=source, device_id=device_id), start=start, end=end,
                            limit=limit, sort_desc=False)
    return [{"timestamp": x["timestamp"], "device": x.get("device_id") or x.get("ip_address") or "unknown",
             "event": x["event_type"], "severity": LOG_SEVERITY_LEVEL.get(x["severity"], 1), "source": x["source"],
             "details": x["message"], "log_id": x["id"], "user": x.get("user"), "ip_address": x.get("ip_address")}
            for x in logs]


def build_graph(alert: dict[str, Any], logs: list[dict[str, Any]]) -> dict[str, Any]:
    nodes: dict[str, dict[str, Any]] = {}
    edges: dict[tuple[str, str, str], float] = {}
    base_risk = {"critical": 0.95, "high": 0.8, "medium": 0.6, "low": 0.4}[alert["severity"]]

    def node(kind: str, label: Any, risk: float) -> str | None:
        if not label:
            return None
        nid = f"{kind}:{label}"
        cur = nodes.get(nid)
        nodes[nid] = {"id": nid, "type": kind, "label": str(label),
                      "risk_score": round(max(risk, cur["risk_score"] if cur else 0), 2)}
        return nid

    def edge(a: str | None, b: str | None, rel: str) -> None:
        if a and b and a != b:
            edges[(a, b, rel)] = edges.get((a, b, rel), 0) + 1

    for x in logs:
        risk = base_risk * (0.6 + 0.1 * LOG_SEVERITY_LEVEL.get(x["severity"], 1))
        meta = x.get("metadata") or {}
        ip = node("ip", x.get("ip_address"), risk)
        dev = node("device", x.get("device_id"), risk)
        usr = node("user", x.get("user"), risk)
        proc = node("process", meta.get("process") or meta.get("app"), risk)
        file_ = node("file", meta.get("file") or meta.get("TaskName") or meta.get("ServiceName"), risk)
        edge(ip, dev, "connected_to" if x["event_type"] not in ("auth_failure", "auth_success") else "authenticated_to")
        edge(usr, dev, "logged_into" if x["event_type"] != "auth_failure" else "failed_login")
        edge(usr, proc, "executed")
        edge(proc, dev, "ran_on")
        edge(proc or usr or dev, file_, "created")
    return {"nodes": list(nodes.values()),
            "edges": [{"source": a, "target": b, "relationship": rel, "weight": w} for (a, b, rel), w in edges.items()]}


@router.get("/graph/{alert_id}")
def graph(alert_id: str, r=Depends(repo), _=Depends(require("alerts:read"))) -> dict[str, Any]:
    alert = r.get("alerts", alert_id)
    if not alert:
        raise HTTPException(404, "Alert not found")
    logs = r.mget("logs", alert.get("related_logs", [])[:500])
    # pull in other activity of the same entities for wider context
    entity_filters = [("ip_address", alert.get("ip_address")), ("device_id", alert.get("device_id"))]
    seen = {x["id"] for x in logs}
    for field, value in entity_filters:
        if value:
            extra, _n = r.search("logs", filters={field: [value]}, limit=100)
            logs += [x for x in extra if x["id"] not in seen and x["severity"] != "info"]
            seen.update(x["id"] for x in extra)
    return build_graph(alert, logs)
