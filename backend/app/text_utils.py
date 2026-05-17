from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any


def truncate(value: str | None, limit: int = 100_000) -> str | None:
    if value is None or len(value) <= limit:
        return value
    return value[:limit] + "\n...[truncated]"


def slugify(value: str, *, limit: int = 48, fallback: str = "ticket") -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip().lower()).strip("-")
    return slug[:limit] or fallback


def as_string_list(
    value: Any,
    *,
    cleaner: Callable[[Any], str] | None = None,
    accept_scalar: bool = False,
) -> list[str]:
    if isinstance(value, list):
        items = value
    elif accept_scalar and isinstance(value, str) and value.strip():
        items = [value]
    else:
        return []

    clean = cleaner or (lambda item: str(item).strip())
    return [
        cleaned
        for item in items
        if item is not None and (cleaned := clean(item))
    ]
