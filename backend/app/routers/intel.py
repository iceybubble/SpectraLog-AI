"""Enrichment, threat map, affected assets and live attack feed."""

import ipaddress
from collections import defaultdict
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from ..deps import repo
from ..services import geoip
from ..services.auth import require
from ..services.utils import ALERT_SEVERITY_LEVEL, is_public_ip
from .dashboard import ACTIVE, risk_scores

router = APIRouter(tags=["intel"])
KNOWN_BAD = {net for net, _ in geoip._NETWORKS if not str(net).startswith(("8.8.", "52.", "13.32."))}
ASSET_TYPES = {"windows": "Endpoint", "server": "Server", "android": "Mobile", "iot": "IoT", "cloud": "Cloud"}


def _activity(r, field: str, value: str) -> dict[str, Any]:
    logs, total = r.search("logs", filters={field: [value]}, limit=1)
    first, _n = r.search("logs", filters={field: [value]}, limit=1, sort_desc=False)
    alerts, alert_total = r.search("alerts", filters={field: [value]}, limit=50)
    return {"log_count": total, "first_seen": first[0]["timestamp"] if first else None,
            "last_seen": logs[0]["timestamp"] if logs else None, "alert_count": alert_total,
            "alerts": [{"id": a["id"], "title": a["title"], "severity": a["severity"]} for a in alerts[:10]],
            "devices_targeted": sorted(r.terms("logs", "device_id", {field: [value]}, size=20))}


def _reputation(ip: str, activity: dict[str, Any]) -> tuple[str, int]:
    score = 0
    try:
        addr = ipaddress.ip_address(ip)
        if any(addr in net for net in KNOWN_BAD):
            score += 50
    except ValueError:
        pass
    score += min(50, 10 * activity["alert_count"])
    return ("malicious" if score >= 60 else "suspicious" if score >= 20 else "clean" if activity["log_count"]
            else "unknown"), min(score, 100)


@router.get("/enrichment/ip/{ip}")
def ip_info(ip: str, r=Depends(repo), _=Depends(require("logs:read"))) -> dict[str, Any]:
    geo = geoip.lookup(ip)
    if geo is None:
        raise HTTPException(400, "Invalid IP address")
    activity = _activity(r, "ip_address", ip)
    reputation, score = _reputation(ip, activity)
    return {**geo, "reputation": reputation, "risk_score": score, **activity}


@router.get("/enrichment/threat-intel/{indicator}")
def threat_intel(indicator: str, r=Depends(repo), _=Depends(require("logs:read"))) -> dict[str, Any]:
    out: dict[str, Any] = {"indicator": indicator, "sources": ["spectralog-local"]}
    try:
        ipaddress.ip_address(indicator)
        activity = _activity(r, "ip_address", indicator)
        out["type"] = "ip"
        out["reputation"], out["risk_score"] = _reputation(indicator, activity)
    except ValueError:
        field = "device_id" if r.count("logs", {"device_id": [indicator]}) else "user"
        activity = _activity(r, field, indicator)
        if not activity["log_count"]:
            hits, total = r.search("logs", text=indicator, limit=10)
            activity = {"log_count": total, "alert_count": 0, "alerts": [], "samples": hits}
        out["type"] = "text" if field == "user" and not activity.get("first_seen") else field
        out["reputation"] = "suspicious" if activity["alert_count"] else "unknown"
        out["risk_score"] = min(100, 15 * activity["alert_count"])
    out.update(activity)
    out["hits"] = activity["alert_count"] + (1 if out["reputation"] == "malicious" else 0)
    return out


@router.get("/threat-map/origins")
def origins(r=Depends(repo), _=Depends(require("alerts:read"))) -> list[dict[str, Any]]:
    alerts, _n = r.search("alerts", limit=2000)
    agg: dict[str, dict[str, Any]] = {}
    for a in alerts:
        ip = a.get("ip_address")
        if not ip or not is_public_ip(ip):
            continue
        g = geoip.lookup(ip)
        if not g or g.get("lat") is None:
            continue
        cur = agg.setdefault(g["iso2"], {"country": g["country"], "iso2": g["iso2"], "lng": g["lng"],
                                         "lat": g["lat"], "count": 0, "sample_ip": ip, "source": a["source"],
                                         "severity": a["severity"], "last_seen": a["timestamp"]})
        cur["count"] += len(a.get("related_logs", [])) or 1
        if ALERT_SEVERITY_LEVEL[a["severity"]] > ALERT_SEVERITY_LEVEL[cur["severity"]]:
            cur.update(severity=a["severity"], sample_ip=ip, source=a["source"])
        cur["last_seen"] = max(cur["last_seen"], a["timestamp"])
    return sorted(agg.values(), key=lambda o: -o["count"])


@router.get("/assets/affected")
def affected_assets(r=Depends(repo), _=Depends(require("alerts:read"))) -> list[dict[str, Any]]:
    device_risk, _u = risk_scores(r)
    alerts, _n = r.search("alerts", limit=2000)
    per_device: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for a in alerts:
        if a.get("device_id"):
            per_device[a["device_id"]].append(a)
    out = []
    for device, items in per_device.items():
        last, _n = r.search("logs", filters={"device_id": [device]}, limit=1)
        src = last[0]["source"] if last else items[0]["source"]
        open_items = [a for a in items if a["status"] in ACTIVE]
        risk = int(device_risk.get(device, 0))
        compromised = any(a["severity"] == "critical" for a in open_items) or risk >= 70
        ip = next((x.get("ip_address") for x in last if x.get("ip_address")), None)
        region = (geoip.lookup(ip) or {}).get("region") if ip and is_public_ip(ip) else "Internal"
        out.append({"id": device, "hostname": device, "type": ASSET_TYPES.get(src, "Network"),
                    "region": region or "Internal", "risk": risk,
                    "status": "Compromised" if compromised else "Investigating" if open_items else "Healthy",
                    "last_seen": last[0]["timestamp"] if last else items[0]["timestamp"],
                    "open_alerts": len(open_items), "source": src})
    return sorted(out, key=lambda a: -a["risk"])


@router.get("/live-attacks")
def live_attacks(limit: int = Query(50, ge=1, le=500), r=Depends(repo), _=Depends(require("alerts:read"))
                 ) -> list[dict[str, Any]]:
    alerts, _n = r.search("alerts", limit=limit)
    out = []
    for a in alerts:
        g = geoip.lookup(a["ip_address"]) if a.get("ip_address") else None
        out.append({"id": a["id"], "timestamp": a["timestamp"], "title": a["title"], "severity": a["severity"],
                    "category": a.get("category"), "source": a["source"], "target": a.get("device_id"),
                    "attacker_ip": a.get("ip_address"), "country": (g or {}).get("country"),
                    "iso2": (g or {}).get("iso2"), "lat": (g or {}).get("lat"), "lng": (g or {}).get("lng"),
                    "status": a["status"]})
    return out
