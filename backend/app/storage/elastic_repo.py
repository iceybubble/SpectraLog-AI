import time
from typing import Any

from elasticsearch import Elasticsearch, helpers

from .base import TEXT_FIELDS, Filters, Repository

KEYWORD = {"type": "keyword"}
DATE = {"type": "date"}
DISABLED = {"type": "object", "enabled": False}

# Index mappings (Phase 2). Logs land in logs-* so Kibana index patterns work out of the box.
MAPPINGS: dict[str, dict[str, Any]] = {
    "logs": {
        "dynamic": False,
        "properties": {
            "id": KEYWORD,
            "timestamp": DATE,
            "source": KEYWORD,
            "severity": KEYWORD,
            "event_type": KEYWORD,
            "message": {"type": "text", "fields": {"raw": {"type": "keyword", "ignore_above": 1024}}},
            "device_id": KEYWORD,
            "user": KEYWORD,
            "ip_address": KEYWORD,
            "metadata": {"type": "flattened"},
            "batch_id": KEYWORD,
            "sha256": KEYWORD,
            "geo": {"properties": {"country": KEYWORD, "iso2": KEYWORD, "location": {"type": "geo_point"}}},
        },
    },
    "alerts": {
        "dynamic": False,
        "properties": {
            "id": KEYWORD,
            "timestamp": DATE,
            "title": {"type": "text", "fields": {"raw": KEYWORD}},
            "description": {"type": "text"},
            "severity": KEYWORD,
            "status": KEYWORD,
            "source": KEYWORD,
            "category": KEYWORD,
            "related_logs": KEYWORD,
            "mitre_tactics": KEYWORD,
            "confidence": {"type": "float"},
            "anomaly_score": {"type": "float"},
            "device_id": KEYWORD,
            "user": KEYWORD,
            "ip_address": KEYWORD,
            "explanation": DISABLED,
        },
    },
}

MAX_RESULT_WINDOW = 10_000  # Elasticsearch index.max_result_window default
ES_COLLECTIONS = ("logs", "alerts")
INDEX_NAMES = {"logs": "logs-spectralog", "alerts": "alerts-spectralog"}
CASES_INDEX = "cases-spectralog"  # read-only projection of MongoDB cases for Kibana


class ElasticsearchRepository(Repository):
    """Elasticsearch-backed store: logs -> logs-spectralog, alerts -> alerts-spectralog, etc."""

    def __init__(
        self,
        url: str,
        username: str | None = None,
        password: str | None = None,
        prefix: str = "",
        verify_certs: bool = True,
        ca_certs: str | None = None,
    ):
        auth = (username, password) if username and password else None
        kwargs: dict[str, Any] = {"basic_auth": auth, "request_timeout": 30}
        if url.startswith("https"):
            kwargs.update(verify_certs=verify_certs, ca_certs=ca_certs)
        self.es = Elasticsearch(url, **kwargs)
        self.prefix = prefix
        self.url = url

    def wait_until_ready(self, timeout: int = 60) -> None:
        deadline = time.monotonic() + timeout
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            try:
                self.es.cluster.health(wait_for_status="yellow", timeout="5s")
                return
            except Exception as exc:  # connection refused while the node boots
                last_error = exc
                time.sleep(2)
        raise ConnectionError(f"Elasticsearch at {self.url} is not reachable: {last_error}")

    def ensure_indices(self) -> None:
        for collection in ES_COLLECTIONS:
            name = self._index(collection)
            if not self.es.indices.exists(index=name):
                self.es.indices.create(index=name, mappings=MAPPINGS[collection])
        cases = self.prefix + CASES_INDEX
        if not self.es.indices.exists(index=cases):
            self.es.indices.create(index=cases, mappings={"properties": {
                "timestamp": {"type": "date"}, "updated_at": {"type": "date"},
                "status": {"type": "keyword"}, "priority": {"type": "keyword"}, "assigned_to": {"type": "keyword"},
                "alert_ids": {"type": "keyword"}, "title": {"type": "text"}, "notes": {"type": "object", "enabled": False}}})

    def mirror_case(self, doc: dict[str, Any] | None) -> None:
        if doc:
            body = {k: v for k, v in doc.items() if k != "_id"}
            self.es.index(index=self.prefix + CASES_INDEX, id=doc["id"], document=body)

    def _index(self, collection: str) -> str:
        if collection not in ES_COLLECTIONS:
            raise ValueError(f"Unknown collection: {collection}")
        return f"{self.prefix}{INDEX_NAMES[collection]}"

    def index(self, collection: str, doc: dict[str, Any]) -> None:
        self.es.index(index=self._index(collection), id=str(doc["id"]), document=doc, refresh=True)

    def bulk_index(self, collection: str, docs: list[dict[str, Any]]) -> None:
        if not docs:
            return
        index = self._index(collection)
        helpers.bulk(
            self.es,
            ({"_index": index, "_id": str(d["id"]), "_source": d} for d in docs),
            refresh=True,
        )

    def get(self, collection: str, doc_id: str) -> dict[str, Any] | None:
        res = self.es.options(ignore_status=404).get(index=self._index(collection), id=doc_id)
        return res.get("_source") if res.get("found") else None

    def mget(self, collection: str, ids: list[str]) -> list[dict[str, Any]]:
        if not ids:
            return []
        res = self.es.mget(index=self._index(collection), ids=ids)
        return [d["_source"] for d in res["docs"] if d.get("found")]

    def update(self, collection: str, doc_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        doc = self.get(collection, doc_id)
        if doc is None:
            return None
        doc.update(patch)
        self.index(collection, doc)
        return doc

    def _query(
        self, collection: str, filters: Filters | None, text: str | None, start: str | None, end: str | None
    ) -> dict[str, Any]:
        must: list[dict[str, Any]] = []
        for field, value in (filters or {}).items():
            if value is None or value == "" or value == []:
                continue
            if isinstance(value, (list, tuple, set)):
                must.append({"terms": {field: list(value)}})
            else:
                must.append({"term": {field: value}})
        if text:
            fields = TEXT_FIELDS.get(collection, [])
            for term in text.lower().split():
                should = []
                for f in fields:
                    target = f"{f}.raw" if f in ("message", "title") else f
                    should.append({"wildcard": {target: {"value": f"*{term}*", "case_insensitive": True}}})
                must.append({"bool": {"should": should, "minimum_should_match": 1}})
        if start or end:
            rng: dict[str, str] = {}
            if start:
                rng["gte"] = start
            if end:
                rng["lte"] = end
            must.append({"range": {"timestamp": rng}})
        return {"bool": {"filter": must}} if must else {"match_all": {}}

    def search(
        self,
        collection: str,
        *,
        filters: Filters | None = None,
        text: str | None = None,
        start: str | None = None,
        end: str | None = None,
        sort_desc: bool = True,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        limit = min(limit, MAX_RESULT_WINDOW - offset)
        if limit <= 0:  # past the window: report the total without fetching hits
            res = self.es.search(index=self._index(collection), query=self._query(collection, filters, text, start, end),
                                 size=0, track_total_hits=True)
            return [], min(res["hits"]["total"]["value"], MAX_RESULT_WINDOW)
        res = self.es.search(
            index=self._index(collection),
            query=self._query(collection, filters, text, start, end),
            sort=[{"timestamp": {"order": "desc" if sort_desc else "asc", "unmapped_type": "date"}}, {"id": "asc"}],
            from_=offset,
            size=limit,
            track_total_hits=True,
        )
        hits = res["hits"]
        return [h["_source"] for h in hits["hits"]], min(hits["total"]["value"], MAX_RESULT_WINDOW)

    def count(self, collection: str, filters: Filters | None = None) -> int:
        query = self._query(collection, filters, None, None, None)
        return self.es.count(index=self._index(collection), query=query)["count"]

    def terms(self, collection: str, field: str, filters: Filters | None = None, size: int = 50) -> dict[str, int]:
        res = self.es.search(
            index=self._index(collection),
            query=self._query(collection, filters, None, None, None),
            size=0,
            aggs={"t": {"terms": {"field": field, "size": size}}},
        )
        return {str(b["key"]): b["doc_count"] for b in res["aggregations"]["t"]["buckets"]}

    def clear(self, collection: str) -> None:
        self.es.delete_by_query(index=self._index(collection), query={"match_all": {}}, refresh=True)

    def drop_indices(self) -> None:
        for collection in ES_COLLECTIONS:
            self.es.options(ignore_status=404).indices.delete(index=self._index(collection))
        self.es.options(ignore_status=404).indices.delete(index=self.prefix + CASES_INDEX)

    def close(self) -> None:
        self.es.close()

    def health(self) -> dict[str, Any]:
        info = self.es.cluster.health()
        return {"backend": "elasticsearch", "status": info.get("status"), "url": self.url}
