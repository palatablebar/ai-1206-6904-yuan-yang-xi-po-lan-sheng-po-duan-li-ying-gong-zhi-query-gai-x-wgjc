"""Shift-handover edition review report subsystem.

Decision entry points
---------------------
* :class:`EditionReviewService` — pinned-snapshot, concurrency-safe report orchestrator.
* :func:`generate_handover_report` — flexible facade for CLI/HTTP/tests.
* :func:`decide_delivery` — pure deadline x impact delivery policy.
"""

from marine_rope_query.edition_review.audit import (
    audit_label_consistency,
    coerce_sample,
    load_samples_from_dicts,
)
from marine_rope_query.edition_review.contracts import (
    DECISION_BASELINE_DEGRADATION_ALERT,
    DECISION_BASELINE_TIME_BUDGET,
    DECISION_CANDIDATE_FULL_RERUN,
    DECISION_CANDIDATE_REGRESSION,
    EditionEvaluationSummary,
    EditionResultMark,
    EditionReviewReport,
    ExcludedOrder,
    HandoverReviewRequest,
    ImpactAssessment,
    LabelAudit,
    CaseRunRecord,
    PinnedEdition,
    REPORT_SCHEMA,
    ReviewSample,
    RuleChangeDiff,
    DeliveryDecision,
    TimeAccounting,
)
from marine_rope_query.edition_review.impact import assess_impact, diff_rules
from marine_rope_query.edition_review.pipeline_compat import load_default_policy
from marine_rope_query.edition_review.pinned_pipeline import PinnedQueryPipeline
from marine_rope_query.edition_review.policy import (
    DECISION_HEADLINE_ZH,
    VERDICT_LABEL_ZH,
    classify_impact_level,
    decide_delivery,
)
from marine_rope_query.edition_review.service import (
    EditionReviewService,
    generate_handover_report,
    parse_iso_utc,
)

__all__ = [
    "EditionReviewService",
    "HandoverReviewRequest",
    "EditionReviewReport",
    "ReviewSample",
    "LabelAudit",
    "ExcludedOrder",
    "PinnedEdition",
    "PinnedQueryPipeline",
    "EditionEvaluationSummary",
    "EditionResultMark",
    "CaseRunRecord",
    "ImpactAssessment",
    "RuleChangeDiff",
    "DeliveryDecision",
    "TimeAccounting",
    "decide_delivery",
    "classify_impact_level",
    "audit_label_consistency",
    "coerce_sample",
    "load_samples_from_dicts",
    "assess_impact",
    "diff_rules",
    "generate_handover_report",
    "load_default_policy",
    "parse_iso_utc",
    "DECISION_CANDIDATE_FULL_RERUN",
    "DECISION_CANDIDATE_REGRESSION",
    "DECISION_BASELINE_TIME_BUDGET",
    "DECISION_BASELINE_DEGRADATION_ALERT",
    "DECISION_HEADLINE_ZH",
    "VERDICT_LABEL_ZH",
    "REPORT_SCHEMA",
]
