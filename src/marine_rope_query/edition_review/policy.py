"""Pure delivery decision policy: new-rule impact crossed with remaining deadline time.

The policy is intentionally side-effect free and clock-injectable so it can be
unit-tested with deterministic numbers and reused by the HTTP/CLI surfaces.

Decision matrix
---------------
``remaining >= estimated_full_rerun + safety_margin``:
    The full candidate-edition rerun can finish before the handover deadline, so the
    report formally delivers the **candidate (new) edition** pinned to one dictionary
    snapshot. A measured recall regression flips the verdict to
    ``NEW_EDITION_RECALL_REGRESSION`` with a hold/rollback recommendation.

``remaining < required``:
    The full new-edition rerun cannot be completed in time, so formal metrics are
    delivered from the **baseline (old) edition** snapshot. A degradation signal from
    the impact screen/hint escalates the report with
    ``BASELINE_REPORT_WITH_DEGRADATION_ALERT`` so the new-rule regression is never
    silently missed by merely reusing the old dictionary.
"""

from __future__ import annotations

import math
from typing import Optional

from marine_rope_query.edition_review.contracts import (
    DECISION_BASELINE_DEGRADATION_ALERT,
    DECISION_BASELINE_TIME_BUDGET,
    DECISION_CANDIDATE_FULL_RERUN,
    DECISION_CANDIDATE_REGRESSION,
    IMPACT_MAJOR,
    IMPACT_MINOR,
    IMPACT_NONE,
    IMPACT_UNKNOWN,
    RECOMMEND_ALERT_ESCALATE,
    RECOMMEND_BASELINE_SCHEDULE_RERUN,
    RECOMMEND_HOLD_ROLLBACK,
    RECOMMEND_PROCEED,
    ROLE_BASELINE,
    ROLE_CANDIDATE,
    VERDICT_BASELINE_DEGRADATION_ALERT,
    VERDICT_BASELINE_TIME_FALLBACK,
    VERDICT_NEW_ACCEPTED,
    VERDICT_NEW_REGRESSION,
    DeliveryDecision,
    ImpactAssessment,
)

#: Chinese one-line conclusions keyed by decision code for the human-readable report.
DECISION_HEADLINE_ZH = {
    DECISION_CANDIDATE_FULL_RERUN: "时间充足且新规召回无显著退化：交付新版词典全量复核报告。",
    DECISION_CANDIDATE_REGRESSION: "时间充足且已完成新版全量复核：新规存在召回退化，交付新版报告并给出回滚/暂停建议。",
    DECISION_BASELINE_TIME_BUDGET: "剩余时间不足以完成新版全量重跑：正式指标沿用旧版固定快照，交班后补跑新版。",
    DECISION_BASELINE_DEGRADATION_ALERT: "时间不足但影响筛查发现新规退化风险：交付旧版正式指标并挂退化告警，建议线上回滚/暂缓。",
}

VERDICT_LABEL_ZH = {
    VERDICT_NEW_ACCEPTED: "新规复核通过（召回无显著退化）",
    VERDICT_NEW_REGRESSION: "新规召回退化（REGRESSION_DETECTED）",
    VERDICT_BASELINE_TIME_FALLBACK: "时限兜底：旧版结果交班，新版全量复核待补",
    VERDICT_BASELINE_DEGRADATION_ALERT: "时限兜底 + 新规退化告警（DEGRADATION_ALERT）",
}


def classify_impact_level(
    recall_delta: Optional[float],
    tolerance: float = 0.0,
    major_threshold: float = 0.10,
) -> str:
    """Classify a candidate-minus-baseline macro recall delta into an impact level."""
    if recall_delta is None or not math.isfinite(float(recall_delta)):
        return IMPACT_UNKNOWN
    delta = float(recall_delta)
    if delta < -float(tolerance) and delta <= -float(major_threshold):
        return IMPACT_MAJOR
    if delta < -float(tolerance):
        return IMPACT_MINOR
    return IMPACT_NONE


def _remaining_value(remaining_seconds: Optional[float]) -> float:
    if remaining_seconds is None:
        return math.inf
    value = float(remaining_seconds)
    if not math.isfinite(value):
        return math.inf
    return max(0.0, value)


def decide_delivery(
    *,
    remaining_seconds: Optional[float],
    estimated_rerun_seconds: float,
    impact: Optional[ImpactAssessment] = None,
    recall_delta: Optional[float] = None,
    degradation_tolerance: float = 0.0,
    major_degradation_threshold: float = 0.10,
    safety_margin_seconds: float = 0.0,
    baseline_version: Optional[int] = None,
    candidate_version: Optional[int] = None,
    baseline_label: Optional[str] = None,
    candidate_label: Optional[str] = None,
) -> DeliveryDecision:
    """Decide the delivered edition from deadline slack and measured/estimated impact."""
    remaining = _remaining_value(remaining_seconds)
    required = max(0.0, float(estimated_rerun_seconds or 0.0)) + max(0.0, float(safety_margin_seconds or 0.0))
    feasible = remaining >= required - 1e-9

    if impact is not None:
        delta = float(impact.recall_delta)
        level = impact.impact_level
        impact_exact = bool(impact.exact)
    else:
        delta = recall_delta
        level = classify_impact_level(delta, degradation_tolerance, major_degradation_threshold)
        impact_exact = False

    degraded = level in {IMPACT_MINOR, IMPACT_MAJOR}
    alerts: list[str] = []
    if level == IMPACT_UNKNOWN:
        alerts.append("IMPACT_UNKNOWN_NO_SCREEN_OR_HINT")

    remaining_repr = None if math.isinf(remaining) else round(remaining, 6)

    if feasible:
        # Enough slack for the authoritative new-edition full rerun.
        if degraded:
            return DeliveryDecision(
                chosen_role=ROLE_CANDIDATE,
                chosen_version=candidate_version,
                chosen_label=candidate_label,
                decision_code=DECISION_CANDIDATE_REGRESSION,
                rationale=(
                    f"Remaining {remaining_repr}s >= required {required:.3f}s; full candidate rerun "
                    f"finished with recall delta {delta:+.6f} ({level}); deliver candidate snapshot and "
                    "report the regression explicitly."
                ),
                verdict_code=VERDICT_NEW_REGRESSION,
                recommendation_code=RECOMMEND_HOLD_ROLLBACK,
                remaining_seconds=remaining_repr,
                required_seconds=round(required, 6),
                feasible=True,
                impact_level=level,
                recall_delta=None if delta is None else round(delta, 6),
                impact_exact=impact_exact,
                alerts=tuple(alerts + ["CANDIDATE_RECALL_REGRESSION_DETECTED"]),
            )
        return DeliveryDecision(
            chosen_role=ROLE_CANDIDATE,
            chosen_version=candidate_version,
            chosen_label=candidate_label,
            decision_code=DECISION_CANDIDATE_FULL_RERUN,
            rationale=(
                f"Remaining {remaining_repr}s >= required {required:.3f}s; full candidate rerun is "
                f"feasible and recall delta is {('n/a' if delta is None else format(delta, '+.6f'))} "
                f"({level}); deliver the candidate edition report."
            ),
            verdict_code=VERDICT_NEW_ACCEPTED,
            recommendation_code=RECOMMEND_PROCEED,
            remaining_seconds=remaining_repr,
            required_seconds=round(required, 6),
            feasible=True,
            impact_level=level,
            recall_delta=None if delta is None else round(delta, 6),
            impact_exact=impact_exact,
            alerts=tuple(alerts),
        )

    # Deadline cannot accommodate the full candidate rerun: ship the pinned baseline report.
    if degraded:
        alerts.append("DEGRADATION_SCREEN_ONLY_FULL_RERUN_PENDING")
        return DeliveryDecision(
            chosen_role=ROLE_BASELINE,
            chosen_version=baseline_version,
            chosen_label=baseline_label,
            decision_code=DECISION_BASELINE_DEGRADATION_ALERT,
            rationale=(
                f"Remaining {remaining_repr}s < required {required:.3f}s; full candidate rerun skipped. "
                f"Impact signal recall delta {delta:+.6f} ({level}) shows new-rule degradation risk; "
                "deliver the consistent baseline snapshot with an explicit regression alert."
            ),
            verdict_code=VERDICT_BASELINE_DEGRADATION_ALERT,
            recommendation_code=RECOMMEND_ALERT_ESCALATE,
            remaining_seconds=remaining_repr,
            required_seconds=round(required, 6),
            feasible=False,
            impact_level=level,
            recall_delta=None if delta is None else round(delta, 6),
            impact_exact=impact_exact,
            alerts=tuple(alerts),
        )

    return DeliveryDecision(
        chosen_role=ROLE_BASELINE,
        chosen_version=baseline_version,
        chosen_label=baseline_label,
        decision_code=DECISION_BASELINE_TIME_BUDGET,
        rationale=(
            f"Remaining {remaining_repr}s < required {required:.3f}s; full candidate rerun cannot meet "
            "the handover deadline; deliver the baseline edition snapshot and schedule the new-edition "
            "full review after handover."
        ),
        verdict_code=VERDICT_BASELINE_TIME_FALLBACK,
        recommendation_code=RECOMMEND_BASELINE_SCHEDULE_RERUN,
        remaining_seconds=remaining_repr,
        required_seconds=round(required, 6),
        feasible=False,
        impact_level=level,
        recall_delta=None if delta is None else round(delta, 6),
        impact_exact=impact_exact,
        alerts=tuple(alerts),
    )
