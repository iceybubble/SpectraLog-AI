from collections import Counter, defaultdict
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query

from ..deps import repo
from ..services.auth import require
from ..services.utils import ALERT_SEVERITY_LEVEL, iso, parse_ts, utcnow

router = APIRouter(prefix="/dashboard", tags=["dashboard"])
ACTIVE = ["open", "acknowledged", "investigating"]
SEV_WEIGHT = {"low": 5, "medium": 15, "high": 30, "critical": 50}


@router.get("/metrics")
def metrics(r=Depends(repo), _=Depends(require("dashboard:read"))) -> dict[str, Any]:
    active, _n = r.search("alerts", filters={"status": ACTIVE}, limit=1000)
    weight = sum(ALERT_SEVERITY_LEVEL[a["severity"]] * (a.get("confidence") or 0.5) for a in active)
    return {
        "total_logs": r.count("logs"),
        "total_alerts": r.count("alerts"),
        "critical_alerts": r.count("alerts", {"severity": ["critical"], "status": ACTIVE}),
        "open_investigations": r.count("cases", {"status": ["open", "investigating"]})
        + r.count("alerts", {"status": ["investigating"]}),
        "devices_monitored": len(r.terms("logs", "device_id", size=10_000)),
        "threat_score": round(min(1.0, weight / (4.0 * max(len(active), 1))), 3),
    }


@router.get("/alerts-over-time")
def alerts_over_time(days: int = Query(7, ge=1, le=90), r=Depends(repo), _=Depends(require("dashboard:read"))
                     ) -> list[dict[str, Any]]:
    start = utcnow() - timedelta(days=days)
    alerts, _n = r.search("alerts", start=iso(start), limit=5000)
    buckets: dict[str, Counter] = defaultdict(Counter)
    for a in alerts:
        buckets[a["timestamp"][:10]][a["severity"]] += 1
    out = []
    for i in range(days + 1):
        day = (start + timedelta(days=i)).strftime("%Y-%m-%d")
        out.append({"date": day, **{s: buckets[day][s] for s in SEV_WEIGHT}, "total": sum(buckets[day].values())})
    return out


@router.get("/logs-over-time")
def logs_over_time(hours: int = Query(24, ge=1, le=24 * 30), r=Depends(repo), _=Depends(require("dashboard:read"))
                   ) -> list[dict[str, Any]]:
    start = utcnow() - timedelta(hours=hours)
    logs, _n = r.search("logs", start=iso(start), limit=10_000)
    buckets: dict[str, Counter] = defaultdict(Counter)
    for x in logs:
        buckets[x["timestamp"][:13]][x["source"]] += 1
    return [{"hour": k + ":00Z", **v, "total": sum(v.values())} for k, v in sorted(buckets.items())]


def risk_scores(r) -> tuple[dict[str, float], dict[str, float]]:
    alerts, _n = r.search("alerts", filters={"status": ACTIVE}, limit=2000)
    devices: dict[str, float] = defaultdict(float)
    users: dict[str, float] = defaultdict(float)
    for a in alerts:
        w = SEV_WEIGHT[a["severity"]] * (0.5 + (a.get("confidence") or 0.5) / 2)
        if a.get("device_id"):
            devices[a["device_id"]] += w
        if a.get("user"):
            users[a["user"]] += w
    return ({k: min(100.0, round(v, 1)) for k, v in devices.items()},
            {k: min(100.0, round(v, 1)) for k, v in users.items()})


@router.get("/risk-heatmap")
def risk_heatmap(r=Depends(repo), _=Depends(require("dashboard:read"))) -> dict[str, Any]:
    """Device x user risk matrix (Phase 3 heatmap)."""
    devices, users = risk_scores(r)
    alerts, _n = r.search("alerts", filters={"status": ACTIVE}, limit=2000)
    cells: Counter = Counter()
    for a in alerts:
        if a.get("device_id") and a.get("user"):
            cells[(a["device_id"], a["user"])] += SEV_WEIGHT[a["severity"]]
    return {
        "devices": sorted(devices, key=devices.get, reverse=True)[:20],
        "users": sorted(users, key=users.get, reverse=True)[:20],
        "device_risk": devices, "user_risk": users,
        "cells": [{"device": d, "user": u, "risk": min(100, v)} for (d, u), v in cells.items()],
    }


@router.get("/attack-paths")
def attack_paths(r=Depends(repo), _=Depends(require("dashboard:read"))) -> list[dict[str, Any]]:
    """Kill-chain style paths: source IP -> device -> alert stages ordered in time."""
    alerts, _n = r.search("alerts", filters={"status": ACTIVE}, limit=1000, sort_desc=False)
    paths: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for a in alerts:
        paths[a.get("device_id") or a.get("ip_address") or "unknown"].append(a)
    out = []
    for target, items in paths.items():
        items.sort(key=lambda a: parse_ts(a.get("first_seen") or a["timestamp"]))
        out.append({"target": target, "sources": sorted({a["ip_address"] for a in items if a.get("ip_address")}),
                    "stages": [{"alert_id": a["id"], "title": a["title"], "category": a.get("category"),
                                "tactics": a.get("mitre_tactics"), "severity": a["severity"],
                                "timestamp": a.get("first_seen") or a["timestamp"]} for a in items],
                    "max_severity": max((a["severity"] for a in items), key=ALERT_SEVERITY_LEVEL.get)})
    return sorted(out, key=lambda p: (-ALERT_SEVERITY_LEVEL[p["max_severity"]], -len(p["stages"])))
