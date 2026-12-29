from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from ..deps import build_filters, repo, time_range
from ..schemas import LogSearchBody, paginate
from ..services.auth import audit, require

router = APIRouter(prefix="/logs", tags=["logs"])
LOG_FIELDS = ("source", "severity", "event_type", "device_id", "user", "ip_address", "batch_id")


@router.get("")
def list_logs(
    source: str | None = None, severity: str | None = None, event_type: str | None = None,
    device_id: str | None = None, user: str | None = None, ip_address: str | None = None,
    q: str | None = Query(None, alias="q"), search: str | None = None,
    start_time: str | None = None, end_time: str | None = None,
    limit: int = Query(20, ge=1, le=1000), offset: int = Query(0, ge=0),
    r=Depends(repo), _=Depends(require("logs:read")),
) -> dict[str, Any]:
    filters = build_filters(source=source, severity=severity, event_type=event_type, device_id=device_id,
                            user=user, ip_address=ip_address)
    start, end = time_range(start_time, end_time)
    items, total = r.search("logs", filters=filters, text=q or search, start=start, end=end, limit=limit,
                            offset=offset)
    return paginate(items, total, limit, offset)


@router.post("/search")
def search_logs(body: LogSearchBody, r=Depends(repo), _=Depends(require("logs:read"))) -> dict[str, Any]:
    raw = dict(body.filters or {})
    start, end = time_range(raw.pop("start_time", None) or raw.pop("start", None),
                            raw.pop("end_time", None) or raw.pop("end", None))
    text = body.query or raw.pop("query", None) or raw.pop("q", None)
    filters = build_filters(**{k: v for k, v in raw.items() if k in LOG_FIELDS})
    items, total = r.search("logs", filters=filters, text=text, start=start, end=end, limit=body.limit,
                            offset=body.offset)
    return paginate(items, total, body.limit, body.offset)


@router.get("/stats")
def log_stats(r=Depends(repo), _=Depends(require("logs:read"))) -> dict[str, Any]:
    return {"total": r.count("logs"), "by_source": r.terms("logs", "source"),
            "by_severity": r.terms("logs", "severity"), "by_event_type": r.terms("logs", "event_type", size=30),
            "top_devices": r.terms("logs", "device_id", size=15), "top_ips": r.terms("logs", "ip_address", size=15)}


@router.get("/{log_id}")
def get_log(log_id: str, r=Depends(repo), user=Depends(require("logs:read"))) -> dict[str, Any]:
    doc = r.get("logs", log_id)
    if not doc:
        raise HTTPException(404, "Log not found")
    audit(user, "log.view", log_id)
    return doc
