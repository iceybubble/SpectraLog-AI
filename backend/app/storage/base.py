from abc import ABC, abstractmethod
from typing import Any

COLLECTIONS = ("logs", "alerts", "cases", "custody", "audit", "users")

# Fields searched by free-text queries, per collection.
TEXT_FIELDS: dict[str, list[str]] = {
    "logs": ["message", "event_type", "user", "device_id", "ip_address"],
    "alerts": ["title", "description", "category", "user", "device_id", "ip_address"],
    "cases": ["title", "description"],
    "custody": ["batch_id", "collector"],
    "audit": ["action", "actor", "resource"],
    "users": ["username", "role"],
}

Filters = dict[str, Any]


class Repository(ABC):
    """Document store used by every service. Values in `filters` may be scalars or lists (IN)."""

    @abstractmethod
    def index(self, collection: str, doc: dict[str, Any]) -> None: ...

    @abstractmethod
    def bulk_index(self, collection: str, docs: list[dict[str, Any]]) -> None: ...

    @abstractmethod
    def get(self, collection: str, doc_id: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def mget(self, collection: str, ids: list[str]) -> list[dict[str, Any]]: ...

    @abstractmethod
    def update(self, collection: str, doc_id: str, patch: dict[str, Any]) -> dict[str, Any] | None: ...

    @abstractmethod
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
    ) -> tuple[list[dict[str, Any]], int]: ...

    @abstractmethod
    def count(self, collection: str, filters: Filters | None = None) -> int: ...

    @abstractmethod
    def terms(
        self, collection: str, field: str, filters: Filters | None = None, size: int = 50
    ) -> dict[str, int]: ...

    @abstractmethod
    def clear(self, collection: str) -> None: ...

    def close(self) -> None:  # pragma: no cover - optional
        pass

    def health(self) -> dict[str, Any]:
        return {"backend": type(self).__name__, "status": "ok"}
