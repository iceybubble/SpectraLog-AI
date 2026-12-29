from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ..deps import repo
from ..services import copilot, reports
from ..services import xai as xai_service
from ..services.auth import audit, require

router = APIRouter(tags=["copilot"])


class CopilotQuery(BaseModel):
    question: str
    limit: int = Field(25, ge=1, le=500)


class CopilotChat(BaseModel):
    message: str
    alert_id: str | None = None
    case_id: str | None = None


class ReportRequest(BaseModel):
    alert_ids: list[str] = []
    case_id: str | None = None
    title: str | None = None
    format: str = "pdf"


def _run_query(r, question: str, limit: int) -> dict[str, Any]:
    q = copilot.nl_to_query(question)
    filters = {k: v if isinstance(v, list) else [v] for k, v in q["filters"].items()}
    items, total = r.search(q["collection"], filters=filters, text=q.get("text"), start=q.get("start"),
                            end=q.get("end"), limit=limit)
    items = [{k: v for k, v in i.items() if k != "explanation"} for i in items]
    return {"query": q, "total": total, "results": items}


@router.post("/copilot/query")
def nl_query(body: CopilotQuery, r=Depends(repo), user=Depends(require("copilot:use"))) -> dict[str, Any]:
    """Natural language -> Elasticsearch query (e.g. 'failed logins from 185.220.101.47 in the last 2 days')."""
    out = _run_query(r, body.question, body.limit)
    audit(user, "copilot.query", out["query"]["collection"], {"question": body.question})
    out["answer"] = f"Found {out['total']} {out['query']['collection']} matching {out['query']['filters'] or 'all'}."
    return out


@router.post("/copilot/chat")
def chat(body: CopilotChat, r=Depends(repo), user=Depends(require("copilot:use"))) -> dict[str, Any]:
    """Conversational entry point: explain / summarize / report / search."""
    msg = body.message.lower()
    audit(user, "copilot.chat", body.alert_id or body.case_id or "-", {"message": body.message})
    alert = r.get("alerts", body.alert_id) if body.alert_id else None
    if body.alert_id and not alert:
        raise HTTPException(404, "Alert not found")
    if alert and any(w in msg for w in ("explain", "why", "summar", "what happened", "recommend")):
        exp = xai_service.explain_alert(r, alert)
        logs = sorted(r.mget("logs", alert.get("related_logs", [])[:200]), key=lambda x: x["timestamp"])
        inv = copilot.investigate(alert, exp, logs, body.message)
        intent = "summarize_incident" if "summar" in msg else "explain_alert"
        return {"intent": intent, "answer": f"{inv['summary']}\n\n{inv['reasoning']}",
                "recommendations": inv["recommendations"], "xai": exp, "source": inv["source"]}
    if "report" in msg:
        ids = [body.alert_id] if body.alert_id else []
        try:
            rep = reports.build(r, alert_ids=ids, case_id=body.case_id, generated_by=user["username"])
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"intent": "generate_report", "answer": rep["executive_summary"], "report": rep,
                "download": {"method": "POST", "url": "/api/v1/reports",
                             "body": {"alert_ids": ids, "case_id": body.case_id, "format": "pdf"}}}
    out = _run_query(r, body.message, 25)
    lines = [f"- {x['timestamp']} {x.get('title') or x.get('message', '')[:140]}" for x in out["results"][:10]]
    return {"intent": "search", "answer": f"Found {out['total']} matching {out['query']['collection']}.\n"
            + "\n".join(lines), **out}


@router.post("/reports")
def generate_report(body: ReportRequest, r=Depends(repo), user=Depends(require("reports:export"))) -> Response:
    fmt = body.format.lower()
    if fmt not in reports.RENDERERS:
        raise HTTPException(400, f"format must be one of {list(reports.RENDERERS)}")
    try:
        rep = reports.build(r, alert_ids=body.alert_ids, case_id=body.case_id, title=body.title,
                            generated_by=user["username"])
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    render, media = reports.RENDERERS[fmt]
    audit(user, "report.export", rep["report_id"], {"format": fmt, "alerts": len(rep["findings"])})
    return Response(render(rep), media_type=media,
                    headers={"Content-Disposition": f'attachment; filename="{rep["report_id"]}.{fmt}"'})


@router.get("/reports/case/{case_id}")
def case_report(case_id: str, format: str = "pdf", r=Depends(repo), user=Depends(require("reports:export"))
                ) -> Response:
    if not r.get("cases", case_id):
        raise HTTPException(404, "Case not found")
    return generate_report(ReportRequest(case_id=case_id, format=format), r, user)
