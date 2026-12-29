import json
from typing import Any

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Request, UploadFile

from fastapi.concurrency import run_in_threadpool

from ..deps import repo
from ..schemas import IngestRequest
from ..services.auth import audit, require
from ..services.pipeline import ingest

router = APIRouter(prefix="/ingest", tags=["ingest"])
MAX_RECORDS = 50_000


def _check(records: list[Any]) -> None:
    if len(records) > MAX_RECORDS:
        raise HTTPException(413, f"At most {MAX_RECORDS} records per request")


@router.post("")
def ingest_json(body: IngestRequest, r=Depends(repo), user=Depends(require("ingest:write"))) -> dict[str, Any]:
    """Structured ingestion: {"records": [...], "collector": "...", "format": "...", "source": "..."}."""
    _check(body.records)
    result = ingest(r, body.records, collector=body.collector or user["username"], fmt=body.format,
                    source=body.source, detect=body.detect)
    audit(user, "ingest", result["batch_id"], {"accepted": result["accepted"], "collector": body.collector})
    return result


@router.post("/raw")
async def ingest_raw(request: Request, format: str | None = None, source: str | None = None,
                     collector: str | None = None, r=Depends(repo), user=Depends(require("ingest:write"))
                     ) -> dict[str, Any]:
    """Plain-text lines (syslog, logcat, Apache/Nginx, CEF, JSON lines...). One record per line."""
    text = (await request.body()).decode("utf-8", errors="replace")
    lines = [line for line in text.splitlines() if line.strip()]
    _check(lines)
    result = await run_in_threadpool(ingest, r, lines, collector=collector or "raw-http", fmt=format, source=source)
    audit(user, "ingest.raw", result["batch_id"], {"accepted": result["accepted"]})
    return result


@router.post("/file")
async def ingest_file(file: UploadFile = File(...), format: str | None = Form(None), source: str | None = Form(None),
                      r=Depends(repo), user=Depends(require("ingest:write"))) -> dict[str, Any]:
    """Upload a log file (.log/.txt/.jsonl/.json/.evtx-exported JSON)."""
    text = (await file.read()).decode("utf-8", errors="replace")
    records: list[Any]
    stripped = text.lstrip()
    if stripped.startswith("["):
        records = json.loads(stripped)
    else:
        records = [line for line in text.splitlines() if line.strip()]
    _check(records)
    result = await run_in_threadpool(ingest, r, records, collector=f"upload:{file.filename}", fmt=format,
                                     source=source)
    audit(user, "ingest.file", result["batch_id"], {"file": file.filename, "accepted": result["accepted"]})
    return result


@router.post("/logstash")
def ingest_logstash(payload: Any = Body(...), r=Depends(repo), user=Depends(require("ingest:write"))
                    ) -> dict[str, Any]:
    """Target for Logstash `http` output / Filebeat-compatible forwarders (single event or JSON array)."""
    records = payload if isinstance(payload, list) else [payload]
    _check(records)
    collector = None
    if records and isinstance(records[0], dict):
        agent = records[0].get("agent")
        collector = agent.get("type") if isinstance(agent, dict) else None
    return ingest(r, records, collector=f"logstash:{collector or 'pipeline'}")
