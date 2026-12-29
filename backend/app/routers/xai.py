from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from ..deps import repo
from ..schemas import AIInvestigationRequest
from ..services import copilot
from ..services import xai as xai_service
from ..services.auth import audit, require

router = APIRouter(prefix="/xai", tags=["xai"])


def _alert(r, alert_id: str) -> dict[str, Any]:
    alert = r.get("alerts", alert_id)
    if not alert:
        raise HTTPException(404, "Alert not found")
    return alert


@router.get("/explain/{alert_id}")
def explain(alert_id: str, refresh: bool = False, r=Depends(repo), _=Depends(require("alerts:read"))
            ) -> dict[str, Any]:
    return xai_service.explain_alert(r, _alert(r, alert_id), refresh)


@router.post("/investigate/{alert_id}")
def investigate(alert_id: str, body: AIInvestigationRequest, r=Depends(repo), user=Depends(require("copilot:use"))
                ) -> dict[str, Any]:
    alert = _alert(r, alert_id)
    explanation = xai_service.explain_alert(r, alert)
    logs = sorted(r.mget("logs", alert.get("related_logs", [])[:200]), key=lambda x: x["timestamp"])
    audit(user, "copilot.investigate", alert_id, {"question": body.question})
    return copilot.investigate(alert, explanation, logs, body.question, body.analyst_notes,
                               body.include_recommendations)
