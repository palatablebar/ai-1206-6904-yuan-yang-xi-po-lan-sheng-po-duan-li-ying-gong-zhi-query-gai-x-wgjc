"""Default policy loading for the edition review subsystem.

Kept separate from :mod:`marine_rope_query.engine` to avoid an import cycle
(engine wires the review service, while the review service needs policy defaults).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict


def default_project_root() -> Path:
    """Locate the repository root from this file's location."""
    return Path(__file__).resolve().parents[3]


def load_default_policy() -> Dict[str, Any]:
    """Load the shipped mooring policy JSON (honoring ``ROPE_POLICY_PATH``)."""
    policy_path = os.environ.get("ROPE_POLICY_PATH") or (
        default_project_root() / "configs" / "mooring_policy.json"
    )
    return json.loads(Path(policy_path).read_text(encoding="utf-8"))
