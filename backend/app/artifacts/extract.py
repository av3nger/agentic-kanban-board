"""JSON extraction from CLI output.

CLI agents return mixed text/JSON: sometimes inside ```json fences,
sometimes inline at the end of a transcript, sometimes malformed. This
module gives a single ``extract_json_object`` plus ``parse_artifact[T]``
that yields a typed Pydantic model.
"""

from __future__ import annotations

import json
import re

from pydantic import BaseModel, ValidationError

_FENCED_JSON_PATTERN = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


def extract_json_object(text: str | None) -> dict | None:
    """Return the first JSON object found in ``text``, or ``None``.

    Strategy:
      1. ```json ... ``` fenced blocks (preferred).
      2. ``` ... ``` fenced blocks containing a JSON object.
      3. Raw scan: the first ``{`` ... ``}`` parsed by ``raw_decode``.
    """
    if not text:
        return None
    candidates: list[str] = []

    for match in _FENCED_JSON_PATTERN.finditer(text):
        candidates.append(match.group(1))

    decoder = json.JSONDecoder()
    for candidate in candidates:
        try:
            value = decoder.decode(candidate)
            if isinstance(value, dict):
                return value
        except json.JSONDecodeError:
            continue

    # Raw scan from each '{' until raw_decode succeeds.
    cursor = 0
    while True:
        idx = text.find("{", cursor)
        if idx == -1:
            return None
        try:
            value, _ = decoder.raw_decode(text[idx:])
        except json.JSONDecodeError:
            cursor = idx + 1
            continue
        if isinstance(value, dict):
            return value
        cursor = idx + 1


def parse_artifact[T: BaseModel](model_cls: type[T], text: str | None) -> T | None:
    """Extract JSON and validate against ``model_cls``. Returns ``None`` on failure."""
    payload = extract_json_object(text)
    if payload is None:
        return None
    try:
        return model_cls.model_validate(payload)
    except ValidationError:
        return None
