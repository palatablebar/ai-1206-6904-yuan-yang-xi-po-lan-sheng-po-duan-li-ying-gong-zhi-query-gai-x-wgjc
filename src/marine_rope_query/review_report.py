"""Compatibility alias module for the edition review report generation entry.

The canonical implementation lives in :mod:`marine_rope_query.edition_review`.
"""

from marine_rope_query.edition_review import (  # noqa: F401
    EditionReviewReport,
    EditionReviewService,
    HandoverReviewRequest,
    decide_delivery,
    generate_handover_report,
)

__all__ = [
    "EditionReviewService",
    "HandoverReviewRequest",
    "EditionReviewReport",
    "decide_delivery",
    "generate_handover_report",
]
