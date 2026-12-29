"""1-click forensic report builder: JSON / CSV / PDF with evidence hashes and chain-of-custody verification."""

import csv
import io
import json
from typing import Any

from ..storage.base import Repository
from . import copilot, custody, xai
from .utils import now_iso

MAX_LOGS = 500


def build(repo: Repository, *, alert_ids: list[str] | None = None, case_id: str | None = None,
          title: str | None = None, generated_by: str = "system") -> dict[str, Any]:
    case = repo.get("cases", case_id) if case_id else None
    if case_id and not case:
        raise LookupError(f"Case {case_id} not found")
    ids = list(dict.fromkeys((alert_ids or []) + ((case or {}).get("alert_ids") or [])))
    if not ids and not case_id:
        ids = [a["id"] for a in repo.search("alerts", filters={"severity": ["critical", "high"]}, limit=20)[0]]
    alerts = repo.mget("alerts", ids)
    log_ids = list(dict.fromkeys(i for a in alerts for i in a.get("related_logs", [])))[:MAX_LOGS]
    logs = sorted(repo.mget("logs", log_ids), key=lambda x: x["timestamp"])

    findings = []
    for alert in alerts:
        exp = xai.explain_alert(repo, alert)
        related = [x for x in logs if x["id"] in set(alert.get("related_logs", []))]
        inv = copilot.investigate(alert, exp, related)
        findings.append({"alert": {k: v for k, v in alert.items() if k != "explanation"}, "xai": exp,
                         "summary": inv["summary"], "analysis": inv["reasoning"],
                         "recommendations": inv["recommendations"]})

    batch_ids = sorted({x.get("batch_id") for x in logs if x.get("batch_id")})
    batches = repo.mget("custody", batch_ids)
    verification = [custody.verify_batch(repo, b) for b in batches]
    sev_rank = {"critical": 4, "high": 3, "medium": 2, "low": 1}
    top = max((a["severity"] for a in alerts), key=lambda s: sev_rank[s], default="low")
    return {
        "report_id": f"RPT-{now_iso()[:19].replace(':', '').replace('-', '')}",
        "title": title or (case or {}).get("title") or "SpectraLog AI Forensic Investigation Report",
        "generated_at": now_iso(),
        "generated_by": generated_by,
        "case": case,
        "executive_summary": (
            f"{len(alerts)} alert(s) (highest severity: {top}) backed by {len(logs)} evidence log(s) from "
            f"{len({x['source'] for x in logs})} source type(s). "
            f"Evidence integrity: {sum(v['valid'] for v in verification)}/{len(verification)} sealed batches verified."),
        "findings": findings,
        "timeline": [{"timestamp": x["timestamp"], "source": x["source"], "device": x.get("device_id"),
                      "user": x.get("user"), "ip": x.get("ip_address"), "event": x["event_type"],
                      "severity": x["severity"], "message": x["message"], "sha256": x.get("sha256")} for x in logs],
        "chain_of_custody": {"batches": batches, "verification": verification,
                             "valid": all(v["valid"] for v in verification)},
    }


def to_json(report: dict[str, Any]) -> bytes:
    return json.dumps(report, indent=2, default=str).encode()


FORMULA_PREFIXES = ("=", "+", "-", "@", chr(9), chr(13))


def _cell(value: Any) -> Any:
    if isinstance(value, str) and value[:1] in FORMULA_PREFIXES:
        return "'" + value  # neutralise spreadsheet formulas from attacker-controlled log text
    return value


class _SafeWriter:
    def __init__(self, buf: io.StringIO):
        self._w = csv.writer(buf)

    def writerow(self, row: list[Any]) -> None:
        self._w.writerow([_cell(v) for v in row])


def to_csv(report: dict[str, Any]) -> bytes:
    buf = io.StringIO()
    w = _SafeWriter(buf)
    w.writerow(["section", "timestamp", "id", "severity", "source", "device", "user", "ip", "event", "detail",
                "sha256"])
    for f in report["findings"]:
        a = f["alert"]
        w.writerow(["alert", a["timestamp"], a["id"], a["severity"], a["source"], a.get("device_id"), a.get("user"),
                    a.get("ip_address"), a.get("category"), a["title"], ""])
    for e in report["timeline"]:
        w.writerow(["evidence", e["timestamp"], "", e["severity"], e["source"], e["device"], e["user"], e["ip"],
                    e["event"], e["message"], e["sha256"]])
    for b in report["chain_of_custody"]["batches"]:
        w.writerow(["custody", b["timestamp"], b["batch_id"], "", b.get("collector"), "", "", "", "batch",
                    f"{b['log_count']} logs; chain={b['chain_hash']}", b["batch_hash"]])
    return buf.getvalue().encode("utf-8-sig")


def to_pdf(report: dict[str, Any]) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    def esc(text: Any) -> str:
        return str(text if text is not None else "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    styles = getSampleStyleSheet()
    small = ParagraphStyle("small", parent=styles["BodyText"], fontSize=7, leading=8.5)
    body = styles["BodyText"]
    sev_color = {"critical": colors.HexColor("#c0392b"), "high": colors.HexColor("#e67e22"),
                 "medium": colors.HexColor("#f1c40f"), "low": colors.HexColor("#27ae60")}

    def table(rows: list[list[Any]], widths: list[float], header_bg: str = "#1f2a44") -> Table:
        t = Table([[Paragraph(esc(c), small) for c in r] for r in rows], colWidths=widths, repeatRows=1)
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(header_bg)),
                               ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                               ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                               ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        return t

    story: list[Any] = [Paragraph(esc(report["title"]), styles["Title"]),
                        Paragraph(f"Report ID: {esc(report['report_id'])} &nbsp; Generated: "
                                  f"{esc(report['generated_at'])} &nbsp; By: {esc(report['generated_by'])}", small),
                        Spacer(1, 4 * mm)]
    if report.get("case"):
        c = report["case"]
        story.append(Paragraph(f"<b>Case {esc(c.get('case_id'))}</b> - {esc(c.get('title'))} "
                               f"(status: {esc(c.get('status'))})", body))
    story += [Paragraph("Executive summary", styles["Heading2"]), Paragraph(esc(report["executive_summary"]), body)]

    for i, f in enumerate(report["findings"], 1):
        a = f["alert"]
        story += [Spacer(1, 3 * mm),
                  Paragraph(f"Finding {i}: <font color='{sev_color[a['severity']].hexval()}'>"
                            f"[{esc(a['severity'].upper())}]</font> {esc(a['title'])}", styles["Heading3"]),
                  Paragraph(esc(f["summary"]), body),
                  Paragraph("<b>Analysis:</b> " + esc(f["analysis"]).replace("\n", "<br/>"), body),
                  Paragraph("<b>XAI feature attribution</b> (" + esc(f["xai"].get("model")) + ")", body),
                  table([["Feature", "Value", "Impact", "Explanation"]] +
                        [[x["name"], x["value"], f"{x['impact']:+.3f}", x["explanation"]] for x in f["xai"]["features"]],
                        [38 * mm, 22 * mm, 16 * mm, 99 * mm]),
                  Paragraph("<b>Recommendations:</b><br/>" + "<br/>".join("- " + esc(r) for r in f["recommendations"]),
                            body)]

    story += [PageBreak(), Paragraph("Evidence timeline", styles["Heading2"]),
              table([["Timestamp", "Source", "Device", "User", "IP", "Event", "Message", "SHA-256"]] +
                    [[e["timestamp"], e["source"], e["device"], e["user"], e["ip"], e["event"], e["message"][:160],
                      (e["sha256"] or "")[:16] + "..."] for e in report["timeline"]],
                    [24 * mm, 13 * mm, 20 * mm, 16 * mm, 20 * mm, 20 * mm, 45 * mm, 22 * mm]),
              Paragraph("Chain of custody", styles["Heading2"]),
              Paragraph(f"Overall integrity: <b>{'VERIFIED' if report['chain_of_custody']['valid'] else 'FAILED'}</b>",
                        body),
              table([["Seq", "Batch", "Sealed at", "Logs", "Batch SHA-256", "Chain hash", "Valid"]] +
                    [[b.get("sequence"), b["batch_id"], b["timestamp"], b["log_count"], b["batch_hash"],
                      b["chain_hash"], v["valid"]] for b, v in zip(report["chain_of_custody"]["batches"],
                                                                     report["chain_of_custody"]["verification"])],
                    [9 * mm, 25 * mm, 25 * mm, 10 * mm, 45 * mm, 45 * mm, 11 * mm])]
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, leftMargin=12 * mm, rightMargin=12 * mm, topMargin=12 * mm,
                      bottomMargin=12 * mm, title=report["title"]).build(story)
    return buf.getvalue()


RENDERERS = {"json": (to_json, "application/json"), "csv": (to_csv, "text/csv"), "pdf": (to_pdf, "application/pdf")}
