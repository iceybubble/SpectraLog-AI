from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from ..deps import build_filters, repo, time_range
from ..schemas import AlertUpdate, paginate
from ..services.auth import audit, require
from ..services.utils import now_iso

router = APIRouter(prefix="/alerts", tags=["alerts"])


def _public(alert: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in alert.items() if k != "explanation"}


@router.get("")
def list_alerts(
    status: str | None = None, severity: str | None = None, category: str | None = None, source: str | None = None,
    device_id: str | None = None, ip_address: str | None = None, q: str | None = None,
    start_time: str | None = None, end_time: str | None = None,
    limit: int = Query(20, ge=1, le=1000), offset: int = Query(0, ge=0),
    r=Depends(repo), _=Depends(require("alerts:read")),
) -> dict[str, Any]:
    filters = build_filters(status=status, severity=severity, category=category, source=source,
                            device_id=device_id, ip_address=ip_address)
    start, end = time_range(start_time, end_time)
    items, total = r.search("alerts", filters=filters, text=q, start=start, end=end, limit=limit, offset=offset)
    return paginate([_public(a) for a in items], total, limit, offset)


@router.get("/stats")
def alert_stats(r=Depends(repo), _=Depends(require("alerts:read"))) -> dict[str, Any]:
    return {"total": r.count("alerts"), "by_severity": r.terms("alerts", "severity"),
            "by_status": r.terms("alerts", "status"), "by_category": r.terms("alerts", "category"),
            "by_source": r.terms("alerts", "source")}


def _get(r, alert_id: str) -> dict[str, Any]:
    alert = r.get("alerts", alert_id)
    if not alert:
        raise HTTPException(404, "Alert not found")
    return alert


@router.get("/{alert_id}")
def get_alert(alert_id: str, r=Depends(repo), _=Depends(require("alerts:read"))) -> dict[str, Any]:
    return _public(_get(r, alert_id))


@router.get("/{alert_id}/logs")
def alert_logs(alert_id: str, r=Depends(repo), user=Depends(require("logs:read"))) -> list[dict[str, Any]]:
    alert = _get(r, alert_id)
    audit(user, "alert.evidence.view", alert_id)
    return sorted(r.mget("logs", alert.get("related_logs", [])[:500]), key=lambda x: x["timestamp"])


@router.post("/{alert_id}/acknowledge")
def acknowledge(alert_id: str, r=Depends(repo), user=Depends(require("alerts:write"))) -> dict[str, Any]:
    _get(r, alert_id)
    doc = r.update("alerts", alert_id, {"status": "acknowledged", "acknowledged_by": user["username"],
                                        "acknowledged_at": now_iso()})
    audit(user, "alert.acknowledge", alert_id)
    return {"status": "acknowledged", "alert": _public(doc)}


@router.patch("/{alert_id}")
def update_alert(alert_id: str, body: AlertUpdate, r=Depends(repo), user=Depends(require("alerts:write"))
                 ) -> dict[str, Any]:
    prev = _get(r, alert_id)
    doc = r.update("alerts", alert_id, {"status": body.status, "updated_by": user["username"],
                                        "updated_at": now_iso()})
    audit(user, "alert.status", alert_id, {"from": prev.get("status"), "to": body.status})
    return _public(doc)
