from __future__ import annotations

import re
from typing import Any

INTERNAL_REMINDER_PATTERN = re.compile(
    r"<system-reminder\b[^>]*>.*?</system-reminder>",
    re.IGNORECASE | re.DOTALL,
)


def strip_internal_reminders(value: Any) -> str:
    return INTERNAL_REMINDER_PATTERN.sub("", str(value)).strip()


def clean_visible_text(value: Any) -> str:
    return " ".join(strip_internal_reminders(value).split())


def clean_optional_visible_text(value: str | None) -> str | None:
    if value is None:
        return None
    return clean_visible_text(value)


def sanitize_visible_payload(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: sanitize_visible_payload(item) for key, item in value.items()}
    if isinstance(value, list):
        return [sanitize_visible_payload(item) for item in value]
    if isinstance(value, tuple):
        return [sanitize_visible_payload(item) for item in value]
    if isinstance(value, str):
        return strip_internal_reminders(value)
    return value
