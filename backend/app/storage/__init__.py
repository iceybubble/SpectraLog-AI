from functools import lru_cache
from typing import Any

from ..config import get_settings
from .base import COLLECTIONS, Filters, Repository
from .elastic_repo import ES_COLLECTIONS, ElasticsearchRepository
from .mongo_repo import MONGO_COLLECTIONS, MongoRepository

__all__ = ["COLLECTIONS", "Repository", "HybridRepository", "get_repository", "build_repository"]


class HybridRepository(Repository):
    """Routes logs/alerts to Elasticsearch and application data to MongoDB."""

    def __init__(self, es: ElasticsearchRepository, mongo: MongoRepository):
        self.es = es
        self.mongo = mongo

    def _r(self, collection: str) -> Repository:
        if collection in ES_COLLECTIONS:
            return self.es
        if collection in MONGO_COLLECTIONS:
            return self.mongo
        raise ValueError(f"Unknown collection: {collection}")

    def connect(self, timeout: int) -> None:
        self.es.wait_until_ready(timeout)
        self.mongo.wait_until_ready(timeout)
        self.es.ensure_indices()
        self.mongo.ensure_indices()

    def index(self, collection: str, doc: dict[str, Any]) -> None:
        self._r(collection).index(collection, doc)
        if collection == "cases":
            self.es.mirror_case(doc)

    def bulk_index(self, collection: str, docs: list[dict[str, Any]]) -> None:
        self._r(collection).bulk_index(collection, docs)

    def get(self, collection: str, doc_id: str) -> dict[str, Any] | None:
        return self._r(collection).get(collection, doc_id)

    def mget(self, collection: str, ids: list[str]) -> list[dict[str, Any]]:
        return self._r(collection).mget(collection, ids)

    def update(self, collection: str, doc_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        doc = self._r(collection).update(collection, doc_id, patch)
        if collection == "cases":
            self.es.mirror_case(doc)
        return doc

    def push(self, collection: str, doc_id: str, field: str, value: Any, patch: dict[str, Any] | None = None):
        doc = self.mongo.push(collection, doc_id, field, value, patch)
        if collection == "cases":
            self.es.mirror_case(self.mongo.get(collection, doc_id))
        return doc

    def search(self, collection: str, **kwargs: Any) -> tuple[list[dict[str, Any]], int]:
        return self._r(collection).search(collection, **kwargs)

    def count(self, collection: str, filters: Filters | None = None) -> int:
        return self._r(collection).count(collection, filters)

    def terms(self, collection: str, field: str, filters: Filters | None = None, size: int = 50) -> dict[str, int]:
        return self._r(collection).terms(collection, field, filters, size)

    def clear(self, collection: str) -> None:
        self._r(collection).clear(collection)

    def drop_all(self) -> None:
        self.es.drop_indices()
        self.mongo.drop_indices()

    def close(self) -> None:
        self.es.close()
        self.mongo.close()

    def health(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name, repo in (("elasticsearch", self.es), ("mongodb", self.mongo)):
            try:
                out[name] = repo.health()
            except Exception as exc:
                out[name] = {"status": "down", "error": str(exc)}
        out["status"] = "ok" if all(v.get("status") in ("ok", "green", "yellow") for v in out.values()) else "degraded"
        return out


def build_repository(index_prefix: str | None = None, mongodb_database: str | None = None) -> HybridRepository:
    s = get_settings()
    es = ElasticsearchRepository(
        s.elasticsearch_url,
        s.elasticsearch_username,
        s.elasticsearch_password,
        s.index_prefix if index_prefix is None else index_prefix,
        verify_certs=s.elasticsearch_verify_certs,
        ca_certs=s.elasticsearch_ca_certs,
    )
    mongo = MongoRepository(s.mongodb_uri, mongodb_database or s.mongodb_database)
    return HybridRepository(es, mongo)


@lru_cache
def get_repository() -> HybridRepository:
    return build_repository()
