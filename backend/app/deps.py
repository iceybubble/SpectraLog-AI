from typing import Any

from .storage import HybridRepository, get_repository
from .services.utils import normalize_iso

IGNORED = {None, "", "all", "any", "*"}


def repo() -> HybridRepository:
    return get_repository()


def as_list(value: Any) -> list[str] | None:
    """Accept 'a,b', ['a','b'] or 'a'; drop UI placeholders like 'all'."""
    if value in IGNORED:
        return None
    items = value if isinstance(value, (list, tuple, set)) else str(value).split(",")
    items = [str(v).strip() for v in items if str(v).strip() not in IGNORED]
    return items or None


def build_filters(**fields: Any) -> dict[str, list[str]]:
    return {k: v for k, v in ((k, as_list(v)) for k, v in fields.items()) if v}


def time_range(start: Any, end: Any) -> tuple[str | None, str | None]:
    return normalize_iso(start) if start else None, normalize_iso(end) if end else None
