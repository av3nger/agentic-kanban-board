"""Jinja2-backed prompt rendering.

Templates live in ``app/prompts/templates/*.md``. ``render_prompt(name, **ctx)``
renders one and returns the trimmed string.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

_TEMPLATE_DIR = Path(__file__).parent / "templates"


def _to_json(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, sort_keys=False)


_env = Environment(
    loader=FileSystemLoader(str(_TEMPLATE_DIR)),
    autoescape=select_autoescape(disabled_extensions=("md",)),
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=False,
)
_env.filters["to_json"] = _to_json


def render_prompt(template: str, /, **context: Any) -> str:
    """Render ``app/prompts/templates/<template>`` with ``context`` and trim."""
    name = template if template.endswith(".md") else f"{template}.md"
    return _env.get_template(name).render(**context).strip()
