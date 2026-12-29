import re
import re
import time
from typing import Any

from pymongo import ASCENDING, DESCENDING, MongoClient, ReplaceOne

from .base import TEXT_FIELDS, Filters, Repository

MONGO_COLLECTIONS = ("cases", "custody", "audit", "users")


class MongoRepository(Repository):
    """MongoDB store for application data: cases, chain-of-custody records, audit trail, users."""

    def __init__(self, uri: str, database: str):
        self.client: MongoClient = MongoClient(uri, serverSelectionTimeoutMS=5000, tz_aware=False)
        self.db = self.client[database]
        self.uri = uri

    def wait_until_ready(self, timeout: int = 60) -> None:
        deadline = time.monotonic() + timeout
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            try:
                self.client.admin.command("ping")
                return
            except Exception as exc:
                last_error = exc
                time.sleep(2)
        safe_uri = re.sub(r"//[^@/]*@", "//***@", self.uri)
        raise ConnectionError(f"MongoDB at {safe_uri} is not reachable: {last_error}")

    def ensure_indices(self) -> None:
        for name in MONGO_COLLECTIONS:
            self.db[name].create_index([("timestamp", DESCENDING)])
        self.db["custody"].create_index([("sequence", ASCENDING)], unique=True)
        self.db["cases"].create_index([("status", ASCENDING)])
        self.db["audit"].create_index([("actor", ASCENDING), ("action", ASCENDING)])
        self.db["users"].create_index([("username", ASCENDING)], unique=True)

    def _col(self, collection: str):
        if collection not in MONGO_COLLECTIONS:
            raise ValueError(f"Unknown collection: {collection}")
        return self.db[collection]

    @staticmethod
    def _out(doc: dict[str, Any] | None) -> dict[str, Any] | None:
        if doc is None:
            return None
        doc = dict(doc)
        doc.pop("_id", None)
        return doc

    def index(self, collection: str, doc: dict[str, Any]) -> None:
        self._col(collection).replace_one({"_id": str(doc["id"])}, {**doc, "_id": str(doc["id"])}, upsert=True)

    def bulk_index(self, collection: str, docs: list[dict[str, Any]]) -> None:
        if docs:
            self._col(collection).bulk_write(
                [ReplaceOne({"_id": str(d["id"])}, {**d, "_id": str(d["id"])}, upsert=True) for d in docs]
            )

    def get(self, collection: str, doc_id: str) -> dict[str, Any] | None:
        return self._out(self._col(collection).find_one({"_id": doc_id}))

    def mget(self, collection: str, ids: list[str]) -> list[dict[str, Any]]:
        found = {d["_id"]: self._out(d) for d in self._col(collection).find({"_id": {"$in": ids}})}
        return [found[i] for i in ids if i in found]

    def update(self, collection: str, doc_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        from pymongo import ReturnDocument

        doc = self._col(collection).find_one_and_update(
            {"_id": doc_id}, {"$set": patch}, return_document=ReturnDocument.AFTER
        )
        return self._out(doc)

    def push(self, collection: str, doc_id: str, field: str, value: Any, patch: dict[str, Any] | None = None):
        """Atomic append (used for case notes)."""
        from pymongo import ReturnDocument

        update: dict[str, Any] = {"$push": {field: value}}
        if patch:
            update["$set"] = patch
        doc = self._col(collection).find_one_and_update({"_id": doc_id}, update, return_document=ReturnDocument.AFTER)
        return self._out(doc)

    def _query(self, collection: str, filters: Filters | None, text: str | None, start: str | None,
               end: str | None) -> dict[str, Any]:
        q: dict[str, Any] = {}
        for field, value in (filters or {}).items():
            if value is None or value == "" or value == []:
                continue
            q[field] = {"$in": list(value)} if isinstance(value, (list, tuple, set)) else value
        if text:
            fields = TEXT_FIELDS.get(collection, [])
            q["$and"] = [
                {"$or": [{f: {"$regex": re.escape(term), "$options": "i"}} for f in fields]}
                for term in text.split()
            ]
        if start or end:
            rng: dict[str, str] = {}
            if start:
                rng["$gte"] = start
            if end:
                rng["$lte"] = end
            q["timestamp"] = rng
        return q

    def search(self, collection: str, *, filters: Filters | None = None, text: str | None = None,
               start: str | None = None, end: str | None = None, sort_desc: bool = True, limit: int = 20,
               offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        col = self._col(collection)
        q = self._query(collection, filters, text, start, end)
        order = DESCENDING if sort_desc else ASCENDING
        sort_key = "sequence" if collection == "custody" else "timestamp"
        cursor = col.find(q).sort([(sort_key, order), ("_id", order)]).skip(offset).limit(limit)
        return [self._out(d) for d in cursor], col.count_documents(q)

    def count(self, collection: str, filters: Filters | None = None) -> int:
        return self._col(collection).count_documents(self._query(collection, filters, None, None, None))

    def terms(self, collection: str, field: str, filters: Filters | None = None, size: int = 50) -> dict[str, int]:
        pipeline = [
            {"$match": self._query(collection, filters, None, None, None)},
            {"$group": {"_id": f"${field}", "c": {"$sum": 1}}},
            {"$match": {"_id": {"$ne": None}}},
            {"$sort": {"c": -1}},
            {"$limit": size},
        ]
        return {str(r["_id"]): r["c"] for r in self._col(collection).aggregate(pipeline)}

    def clear(self, collection: str) -> None:
        self._col(collection).delete_many({})

    def drop_indices(self) -> None:
        self.client.drop_database(self.db.name)

    def close(self) -> None:
        self.client.close()

    def health(self) -> dict[str, Any]:
        self.client.admin.command("ping")
        return {"backend": "mongodb", "status": "ok", "database": self.db.name}
