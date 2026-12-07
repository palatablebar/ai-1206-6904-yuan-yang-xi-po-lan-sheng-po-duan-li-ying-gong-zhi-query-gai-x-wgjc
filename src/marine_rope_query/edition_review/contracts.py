"""Data contracts for the shift-handover edition review report.

The review layer decides which lexicon edition may be handed over inside a fixed
shift deadline, pins one immutable dictionary snapshot per evaluation, audits
per-inquiry label consistency, and marks editions that are already deactivated
at report time as historical results.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Sequence, Tuple

from marine_rope_query.rope_recall_probe.contracts import ProbeBenchmarkReport

REPORT_SCHEMA = "marine_rope_query.edition_review_report/v1"

#: Label audit reason: multiple sample rows share one inquiry order but disagree on labels.
ORDER_LABEL_CONFLICT = "INCONSISTENT_LABELS"

#: Delivery roles.
ROLE_BASELINE = "BASELINE"
ROLE_CANDIDATE = "CANDIDATE"

#: Stable decision codes returned by :func:`decide_delivery`.
DECISION_CANDIDATE_FULL_RERUN = "DELIVER_CANDIDATE_FULL_RERUN"
DECISION_CANDIDATE_REGRESSION = "DELIVER_CANDIDATE_WITH_REGRESSION"
DECISION_BASELINE_TIME_BUDGET = "DELIVER_BASELINE_TIME_BUDGET"
DECISION_BASELINE_DEGRADATION_ALERT = "DELIVER_BASELINE_WITH_DEGRADATION_ALERT"

#: Impact levels.
IMPACT_NONE = "NONE"
IMPACT_MINOR = "MINOR_DEGRADATION"
IMPACT_MAJOR = "MAJOR_DEGRADATION"
IMPACT_UNKNOWN = "UNKNOWN"

#: Lifecycle marks applied to an edition result at report finalization time.
MARK_CURRENT = "CURRENT_RESULT"
MARK_HISTORICAL = "HISTORICAL_RESULT"
MARK_STAGED = "STAGED_RESULT"

#: Verdict / recommendation codes.
VERDICT_NEW_ACCEPTED = "NEW_EDITION_ACCEPTED"
VERDICT_NEW_REGRESSION = "NEW_EDITION_RECALL_REGRESSION"
VERDICT_BASELINE_TIME_FALLBACK = "BASELINE_REPORT_TIME_FALLBACK"
VERDICT_BASELINE_DEGRADATION_ALERT = "BASELINE_REPORT_WITH_DEGRADATION_ALERT"

RECOMMEND_PROCEED = "PROCEED_WITH_CANDIDATE_EDITION"
RECOMMEND_HOLD_ROLLBACK = "HOLD_OR_ROLLBACK_CANDIDATE"
RECOMMEND_BASELINE_SCHEDULE_RERUN = "DELIVER_BASELINE_AND_SCHEDULE_FULL_RERUN"
RECOMMEND_ALERT_ESCALATE = "DELIVER_BASELINE_WITH_REGRESSION_ALERT_AND_ESCALATE"

#: Accepted input keys for the inquiry-order identifier.
ORDER_ID_KEYS = ("order_id", "inquiry_id", "inquiry_order_id", "order_no", "ticket_id")


@dataclass(frozen=True)
class ReviewSample:
    """One labeled sample row belonging to a single inquiry order (询单).

    Rows carrying the same ``order_id`` are members of one inquiry ticket; their
    label signatures must agree or the whole order is excluded from formal metrics.
    """

    order_id: str
    query_id: str
    raw_query: str
    sea_area: str
    ambient_temp_c: float
    query_utc: str
    expected_relevants: Tuple[str, ...]
    expected_blocked_targets: Tuple[str, ...]
    expected_ood: bool = False
    source_row: int = 0

    @staticmethod
    def _clean_labels(values: Any) -> Tuple[str, ...]:
        if values is None:
            return ()
        return tuple(str(v).strip() for v in values if str(v).strip())

    @classmethod
    def from_dict(cls, row: Dict[str, Any], source_row: int = 0) -> "ReviewSample":
        """Build a sample from a JSON/dict row, accepting common order-id aliases."""
        order_id: Optional[str] = None
        for key in ORDER_ID_KEYS:
            if row.get(key) is not None and str(row[key]).strip():
                order_id = str(row[key]).strip()
                break
        query_id = str(row.get("query_id") or row.get("sample_id") or f"row-{source_row + 1}")
        if order_id is None:
            # Backward compatible with the single-case benchmark schema: each query is its own order.
            order_id = query_id
        return cls(
            order_id=order_id,
            query_id=query_id,
            raw_query=str(row.get("raw_query") or row.get("query") or ""),
            sea_area=str(row.get("sea_area", "NORTH_ATLANTIC")),
            ambient_temp_c=float(row.get("ambient_temp_c", 5.0)),
            query_utc=str(row.get("query_utc", "2026-06-01T12:00:00Z")),
            expected_relevants=cls._clean_labels(row.get("expected_relevants", [])),
            expected_blocked_targets=cls._clean_labels(row.get("expected_blocked_targets", [])),
            expected_ood=bool(row.get("expected_ood", False)),
            source_row=source_row,
        )

    def label_signature(self) -> Tuple[str, ...]:
        """Order-insensitive canonical signature of the sample labels."""
        relevants = tuple(sorted({r.upper() for r in self.expected_relevants}))
        blocked = tuple(sorted({b.upper() for b in self.expected_blocked_targets}))
        return ("L",) + relevants + ("B",) + blocked + ("OOD", str(bool(self.expected_ood)))


@dataclass(frozen=True)
class ExcludedOrder:
    """An inquiry order removed from formal metrics due to label disagreement."""

    order_id: str
    reason_code: str
    sample_count: int
    query_ids: Tuple[str, ...]
    distinct_signatures: Tuple[str, ...]
    detail: str


@dataclass(frozen=True)
class LabelAudit:
    """Result of grouping sample rows by inquiry order and checking label consistency."""

    total_rows: int
    total_orders: int
    included_order_count: int
    excluded_orders: Tuple[ExcludedOrder, ...]
    canonical_cases: Tuple[Any, ...]  # Tuple[ProbeQueryCase, ...], one per included order
    excluded_order_count: int = 0


@dataclass(frozen=True)
class PinnedEdition:
    """Immutable dictionary snapshot bound to exactly one edition version."""

    version: int
    edition_label: str
    config_hash: str
    rules_payload: Dict[str, Any]
    db_status_at_pin: str
    pinned_at_utc: str
    staged: bool = False

    @classmethod
    def from_record(cls, record: Any, pinned_at_utc: str) -> "PinnedEdition":
        """Pin an :class:`EditionRecord` with a deep-copied rules payload."""
        import copy

        return cls(
            version=int(record.version),
            edition_label=str(record.edition_label),
            config_hash=str(record.config_hash),
            rules_payload=copy.deepcopy(dict(record.rules_payload)),
            db_status_at_pin=str(record.status),
            pinned_at_utc=pinned_at_utc,
            staged=False,
        )


@dataclass(frozen=True)
class CaseRunRecord:
    """Per-order evidence that one evaluation case executed under one pinned hash."""

    order_id: str
    query_id: str
    edition_version: int
    config_hash: str
    predicted_terms: Tuple[str, ...]
    blocked_terms: Tuple[str, ...]
    predicted_ood: bool


@dataclass(frozen=True)
class EditionResultMark:
    """Version provenance plus the CURRENT/HISTORICAL classification at report time."""

    version: int
    edition_label: str
    config_hash: str
    db_status_at_pin: str
    db_status_at_report: Optional[str]
    result_mark: str
    historical: bool
    online_active_at_report: bool
    staged: bool = False


@dataclass(frozen=True)
class EditionEvaluationSummary:
    """One evaluation block that is guaranteed to use a single pinned dictionary."""

    role: str
    mark: EditionResultMark
    metrics: ProbeBenchmarkReport
    elapsed_seconds: float
    dictionary_consistent: bool
    mixed_edition_detected: bool
    observed_config_hashes: Tuple[str, ...]
    case_records: Tuple[CaseRunRecord, ...] = field(default_factory=tuple)
    screen_only: bool = False
    screen_coverage_orders: Optional[int] = None
    screen_total_orders: Optional[int] = None


@dataclass(frozen=True)
class RuleChangeDiff:
    """Structural comparison between two edition rule payloads."""

    baseline_version: int
    candidate_version: int
    alias_edges_added: Tuple[str, ...] = field(default_factory=tuple)
    alias_edges_removed: Tuple[str, ...] = field(default_factory=tuple)
    alias_edges_changed: Tuple[str, ...] = field(default_factory=tuple)
    sheath_codes_added: Tuple[str, ...] = field(default_factory=tuple)
    sheath_codes_removed: Tuple[str, ...] = field(default_factory=tuple)
    sheath_specs_changed: Tuple[str, ...] = field(default_factory=tuple)
    certificate_ids_added: Tuple[str, ...] = field(default_factory=tuple)
    certificate_ids_removed: Tuple[str, ...] = field(default_factory=tuple)
    certificates_changed: Tuple[str, ...] = field(default_factory=tuple)
    changed_dimensions: Tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ImpactAssessment:
    """Measured recall impact of the candidate edition relative to the baseline."""

    baseline_version: int
    candidate_version: int
    exact: bool
    coverage_orders: int
    total_orders: int
    recall_delta: float
    mrr_delta: float
    ndcg_delta: float
    block_precision_delta: float
    block_recall_delta: float
    ood_accuracy_delta: float
    zero_hit_delta: int
    degraded: bool
    impact_level: str
    tolerance: float
    affected_order_ids: Tuple[str, ...] = field(default_factory=tuple)
    per_order_recall_delta: Dict[str, float] = field(default_factory=dict)
    rule_diff: Optional[RuleChangeDiff] = None


@dataclass(frozen=True)
class DeliveryDecision:
    """Which edition the handover report should formally deliver and why."""

    chosen_role: str
    chosen_version: Optional[int]
    chosen_label: Optional[str]
    decision_code: str
    rationale: str
    verdict_code: str
    recommendation_code: str
    remaining_seconds: Optional[float]
    required_seconds: float
    feasible: bool
    impact_level: str
    recall_delta: Optional[float]
    impact_exact: bool
    alerts: Tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class TimeAccounting:
    """Deadline and cost accounting used by the delivery decision."""

    decision_time_utc: str
    handover_deadline_utc: Optional[str]
    remaining_seconds: Optional[float]
    estimated_candidate_rerun_seconds: float
    safety_margin_seconds: float
    candidate_rerun_feasible: bool


@dataclass(frozen=True)
class HandoverReviewRequest:
    """Input to :class:`EditionReviewService.run_review`."""

    samples: Sequence[Any]
    deadline_utc: Optional[str] = None
    time_budget_seconds: Optional[float] = None
    now_utc: Optional[str] = None
    baseline_version: Optional[int] = None
    candidate_version: Optional[int] = None
    candidate_rules: Optional[Dict[str, Any]] = None
    candidate_label: Optional[str] = None
    top_k: int = 5
    degradation_tolerance: float = 0.0
    major_degradation_threshold: float = 0.10
    estimated_candidate_rerun_seconds: Optional[float] = None
    seconds_per_order: float = 0.0
    safety_margin_seconds: float = 0.0
    impact_screen_max_orders: Optional[int] = 3
    report_id: Optional[str] = None
    output_path: Optional[str] = None


@dataclass(frozen=True)
class EditionReviewReport:
    """The complete shift-handover edition review report."""

    report_schema: str
    report_id: str
    title: str
    generated_at_utc: str
    time_accounting: TimeAccounting
    label_audit: LabelAudit
    decision: DeliveryDecision
    delivered_role: str
    delivered_mark: EditionResultMark
    formal_metrics: ProbeBenchmarkReport
    evaluations: Tuple[EditionEvaluationSummary, ...]
    impact: Optional[ImpactAssessment]
    online_active_at_report: Dict[str, Any]
    warnings: Tuple[str, ...]
    notes: Tuple[str, ...]

    def to_json_dict(self) -> Dict[str, Any]:
        """Return a JSON-serializable plain dict (tuples/lists and non-finite floats normalized)."""
        from marine_rope_query.edition_review.serialization import edition_report_to_dict

        return edition_report_to_dict(self)
