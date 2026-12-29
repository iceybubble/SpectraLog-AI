"""Pydantic models mirroring frontend/src/types/index.ts."""

from datetime import datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, Field

LogSource = Literal["windows", "android", "server", "iot", "cloud"]
LogSeverity = Literal["info", "warning", "error", "critical"]
AlertSeverity = Literal["low", "medium", "high", "critical"]
AlertStatus = Literal["open", "acknowledged", "investigating", "resolved"]

T = TypeVar("T")


class Log(BaseModel):
    id: str
    timestamp: str
    source: LogSource
    severity: LogSeverity
    event_type: str
    message: str
    device_id: str | None = None
    user: str | None = None
    ip_address: str | None = None
    metadata: dict[str, Any] | None = None


class LogSearchBody(BaseModel):
    query: str | None = None
    filters: dict[str, Any] | None = None
    limit: int = Field(20, ge=1, le=1000)
    offset: int = Field(0, ge=0)


class Alert(BaseModel):
    id: str
    timestamp: str
    title: str
    description: str
    severity: AlertSeverity
    status: AlertStatus
    source: str
    related_logs: list[str]
    mitre_tactics: list[str] | None = None
    confidence: float | None = None
    category: str | None = None
    anomaly_score: float | None = None
    device_id: str | None = None
    user: str | None = None
    ip_address: str | None = None


class AlertUpdate(BaseModel):
    status: AlertStatus


class TimelineEvent(BaseModel):
    timestamp: str
    device: str
    event: str
    severity: int
    source: str
    details: str | None = None


class XAIFeature(BaseModel):
    name: str
    value: str | float | int
    impact: float
    explanation: str


class XAIExplanation(BaseModel):
    alert_id: str
    model: str
    features: list[XAIFeature]
    confidence: float
    reasoning: str
    method: str | None = None


class AIInvestigationRequest(BaseModel):
    question: str | None = None
    include_recommendations: bool = True
    analyst_notes: str | None = None


class AIInvestigationResponse(BaseModel):
    alert_id: str
    phase: str
    summary: str
    reasoning: str
    recommendations: list[str]
    confidence: float
    generated_at: str
    source: str


class CorrelationNode(BaseModel):
    id: str
    type: Literal["ip", "device", "user", "process", "file"]
    label: str
    risk_score: float | None = None


class CorrelationEdge(BaseModel):
    source: str
    target: str
    relationship: str
    weight: float | None = None


class CorrelationGraph(BaseModel):
    nodes: list[CorrelationNode]
    edges: list[CorrelationEdge]


class DashboardMetrics(BaseModel):
    total_logs: int
    total_alerts: int
    critical_alerts: int
    open_investigations: int
    devices_monitored: int
    threat_score: float


class PaginatedResponse(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int
    size: int
    pages: int


class CaseCreate(BaseModel):
    title: str
    description: str = ""
    created_by: str | None = None
    alert_ids: list[str] = []
    severity: AlertSeverity | None = None


class CaseNoteCreate(BaseModel):
    content: str
    created_by: str | None = None


class GeoOrigin(BaseModel):
    country: str
    iso2: str
    lng: float
    lat: float
    count: int
    sample_ip: str
    source: str
    severity: AlertSeverity
    last_seen: str


class AffectedAsset(BaseModel):
    id: str
    hostname: str
    type: Literal["Endpoint", "Server", "Network", "Cloud", "Mobile", "IoT"]
    region: str
    risk: int
    status: Literal["Healthy", "Investigating", "Compromised"]
    last_seen: str
    open_alerts: int = 0
    source: str | None = None


class IngestRecord(BaseModel):
    """A single raw or pre-structured record pushed by a collector."""

    model_config = {"extra": "allow"}

    message: str | None = None
    raw: str | None = None
    format: str | None = None
    source: str | None = None
    timestamp: str | datetime | None = None


class IngestRequest(BaseModel):
    records: list[Any] = Field(default_factory=list)  # dicts (JSON events) or raw log lines
    collector: str | None = None
    format: str | None = None
    source: str | None = None
    detect: bool = True


class IngestResponse(BaseModel):
    batch_id: str
    accepted: int
    rejected: int
    batch_hash: str
    alerts_created: int
    alert_ids: list[str]
    errors: list[str] = []


def paginate(items: list[Any], total: int, limit: int, offset: int) -> dict[str, Any]:
    limit = max(1, limit)
    return {
        "items": items,
        "total": total,
        "page": offset // limit + 1,
        "size": limit,
        "pages": max(1, -(-total // limit)),
    }
