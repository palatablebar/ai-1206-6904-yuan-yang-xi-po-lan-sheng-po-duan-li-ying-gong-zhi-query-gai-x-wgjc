"""JSON-safe serialization for edition review reports."""

from __future__ import annotations

import math
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any


def _json_safe(value: Any) -> Any:
    """Recursively normalize dataclasses, tuples, Paths, and non-finite floats."""
    if is_dataclass(value) and not isinstance(value, type):
        return {key: _json_safe(item) for key, item in asdict(value).items()}
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, float):
        # Infinite remaining-time accounting is represented as null in JSON.
        return value if math.isfinite(value) else None
    return value


def edition_report_to_dict(report: Any) -> dict[str, Any]:
    """Convert an :class:`EditionReviewReport` to a plain JSON-serializable dict."""
    return _json_safe(report)
