from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from ..deps import build_filters, repo
from ..schemas import CaseCreate, CaseNoteCreate, paginate
from ..config import get_settings
from ..services.auth import audit, require
from ..services.utils import new_id, now_iso

router = APIRouter(prefix="/cases", tags=["cases"])


class CaseUpdate(BaseModel):
    status: str | None = None
    title: str | None = None
    description: str | None = None
    alert_ids: list[str] | None = None
    assignee: str | None = None


def _author(user: dict[str, Any], claimed: str | None) -> str:
    """With auth on, the author is the authenticated user; otherwise trust the UI-supplied name."""
    return user["username"] if get_settings().auth_enabled else (claimed or user["username"])


@router.post("/")
def create_case(body: CaseCreate, r=Depends(repo), user=Depends(require("cases:write"))) -> dict[str, Any]:
    case_id = new_id("CASE").upper()
    alerts = r.mget("alerts", body.alert_ids) if body.alert_ids else []
    case = {
        "id": case_id, "case_id": case_id, "timestamp": now_iso(), "updated_at": now_iso(),
        "title": body.title, "description": body.description, "status": "open",
        "severity": body.severity or (max((a["severity"] for a in alerts),
                                          key=["low", "medium", "high", "critical"].index, default="medium")),
        "created_by": _author(user, body.created_by), "alert_ids": [a["id"] for a in alerts], "notes": [],
    }
    r.index("cases", case)
    for a in alerts:
        r.update("alerts", a["id"], {"case_id": case_id, "status": "investigating"})
    audit(user, "case.create", case_id, {"alert_ids": case["alert_ids"]})
    return {"status": "created", "case": case}


@router.get("/")
def list_cases(status: str | None = None, q: str | None = None, limit: int = Query(20, ge=1, le=500),
               offset: int = Query(0, ge=0), r=Depends(repo), _=Depends(require("cases:read"))) -> dict[str, Any]:
    items, total = r.search("cases", filters=build_filters(status=status), text=q, limit=limit, offset=offset)
    return paginate(items, total, limit, offset)


def _case(r, case_id: str) -> dict[str, Any]:
    case = r.get("cases", case_id)
    if not case:
        raise HTTPException(404, "Case not found")
    return case


@router.get("/{case_id}")
def get_case(case_id: str, r=Depends(repo), user=Depends(require("cases:read"))) -> dict[str, Any]:
    case = _case(r, case_id)
    audit(user, "case.view", case_id)
    return {**case, "alerts": [{k: v for k, v in a.items() if k != "explanation"}
                               for a in r.mget("alerts", case.get("alert_ids", []))]}


@router.patch("/{case_id}")
def update_case(case_id: str, body: CaseUpdate, r=Depends(repo), user=Depends(require("cases:write"))
                ) -> dict[str, Any]:
    _case(r, case_id)
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    doc = r.update("cases", case_id, {**patch, "updated_at": now_iso()})
    audit(user, "case.update", case_id, patch)
    return doc


@router.post("/{case_id}/notes")
def add_note(case_id: str, body: CaseNoteCreate, r=Depends(repo), user=Depends(require("cases:write"))
             ) -> dict[str, Any]:
    _case(r, case_id)
    note = {"id": new_id("note"), "content": body.content, "created_by": _author(user, body.created_by),
            "timestamp": now_iso()}
    r.push("cases", case_id, "notes", note, {"updated_at": now_iso()})
    audit(user, "case.note", case_id)
    return {"status": "added", "case_id": case_id, "note": note}
