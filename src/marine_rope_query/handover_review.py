"""Compatibility alias module for the shift-handover edition review subsystem.

The canonical implementation lives in :mod:`marine_rope_query.edition_review`.
This module re-exports the same public API under the ``handover_review`` name.
"""

from marine_rope_query.edition_review import (  # noqa: F401
    DECISION_BASELINE_DEGRADATION_ALERT,
    DECISION_BASELINE_TIME_BUDGET,
    DECISION_CANDIDATE_FULL_RERUN,
    DECISION_CANDIDATE_REGRESSION,
    EditionReviewReport,
    EditionReviewService,
    HandoverReviewRequest,
    ImpactAssessment,
    ReviewSample,
    decide_delivery,
    generate_handover_report,
)

__all__ = [
    "EditionReviewService",
    "HandoverReviewRequest",
    "EditionReviewReport",
    "ReviewSample",
    "ImpactAssessment",
    "decide_delivery",
    "generate_handover_report",
    "DECISION_CANDIDATE_FULL_RERUN",
    "DECISION_CANDIDATE_REGRESSION",
    "DECISION_BASELINE_TIME_BUDGET",
    "DECISION_BASELINE_DEGRADATION_ALERT",
]
