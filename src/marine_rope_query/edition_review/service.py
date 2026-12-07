"""Edition review orchestration: deadline-aware delivery decision with pinned dictionaries.

The service ties together:

* inquiry-order label consistency auditing (:mod:`edition_review.audit`);
* immutable per-edition dictionary snapshots and isolated evaluations
  (:mod:`edition_review.pinned_pipeline`);
* rule diff / recall impact measurement (:mod:`edition_review.impact`);
* the pure deadline x impact delivery policy (:mod:`edition_review.policy`);
* finalization-time CURRENT/HISTORICAL lifecycle marking against SQLite state.

Online search keeps publishing/switching editions through ``RopeLexiconHubService``
independently; this service never mutates the live pipeline services and never
mixes two dictionary versions inside one metric block.
"""

from __future__ import annotations

import copy
import math
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence

from marine_rope_query.edition_review.audit import audit_label_consistency, coerce_sample
from marine_rope_query.edition_review.contracts import (
    MARK_CURRENT,
    MARK_HISTORICAL,
    MARK_STAGED,
    ORDER_LABEL_CONFLICT,
    REPORT_SCHEMA,
    ROLE_BASELINE,
    ROLE_CANDIDATE,
    CaseRunRecord,
    EditionEvaluationSummary,
    EditionResultMark,
    HandoverReviewRequest,
    EditionReviewReport,
    ImpactAssessment,
    PinnedEdition,
    TimeAccounting,
)
from marine_rope_query.edition_review.impact import assess_impact, diff_rules
from marine_rope_query.edition_review.pipeline_compat import load_default_policy
from marine_rope_query.edition_review.pinned_pipeline import PinnedQueryPipeline
from marine_rope_query.edition_review.policy import (
    DECISION_HEADLINE_ZH,
    VERDICT_LABEL_ZH,
    decide_delivery,
)
from marine_rope_query.rope_lexicon_hub.service import RopeLexiconHubService
from marine_rope_query.rope_recall_probe.service import RopeRecallProbeService
from marine_rope_query.sqlite_wal import compute_config_hash

ProgressCallback = Callable[[str, Dict[str, Any]], None]


def parse_iso_utc(value: str) -> datetime:
    """Parse an ISO-8601 timestamp (``Z`` or offset) into aware UTC datetime."""
    text = str(value).strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class EditionReviewService:
    """Produce a deadline-bounded, version-pinned shift-handover review report."""

    def __init__(
        self,
        hub: Optional[RopeLexiconHubService] = None,
        policy: Optional[Dict[str, Any]] = None,
        probe: Optional[RopeRecallProbeService] = None,
        progress_callback: Optional[ProgressCallback] = None,
    ) -> None:
        self.hub = hub
        self.policy = policy if policy is not None else load_default_policy()
        self.probe = probe or RopeRecallProbeService()
        self.progress_callback = progress_callback

    def _emit(self, stage: str, payload: Optional[Dict[str, Any]] = None) -> None:
        if self.progress_callback is not None:
            self.progress_callback(stage, payload or {})

    # ------------------------------------------------------------------ pins
    def _require_hub(self) -> RopeLexiconHubService:
        if self.hub is None:
            raise RuntimeError(
                "EditionReviewService requires a RopeLexiconHubService to pin persisted editions"
            )
        return self.hub

    def pin_active(self, pinned_at_utc: str) -> PinnedEdition:
        hub = self._require_hub()
        return PinnedEdition.from_record(hub.get_active_edition(), pinned_at_utc)

    def pin_version(self, version: int, pinned_at_utc: str) -> PinnedEdition:
        hub = self._require_hub()
        return PinnedEdition.from_record(hub.get_edition(int(version)), pinned_at_utc)

    def pin_candidate_rules(
        self,
        rules_payload: Dict[str, Any],
        baseline: PinnedEdition,
        pinned_at_utc: str,
        version: Optional[int] = None,
        label: Optional[str] = None,
    ) -> PinnedEdition:
        """Build an ephemeral pinned snapshot from staged new-rule payload.

        The three rule collections are merged onto the baseline snapshot using the
        same replace-semantics as ``MarineRopeQueryEngine.publish_lexicon``.
        """
        merged = copy.deepcopy(baseline.rules_payload)
        for key in ("alias_edges", "sheath_catalog", "class_certificates"):
            if key in rules_payload and rules_payload[key] is not None:
                merged[key] = copy.deepcopy(rules_payload[key])

        hub = self.hub
        if version is None and hub is not None:
            versions = [e.version for e in hub.list_editions()]
            version = (max(versions) + 1) if versions else 1
        if version is None:
            version = baseline.version + 1
        version = int(version)
        config_hash = compute_config_hash(merged, version)
        return PinnedEdition(
            version=version,
            edition_label=str(label or f"staged-candidate-v{version}"),
            config_hash=config_hash,
            rules_payload=merged,
            db_status_at_pin="STAGED",
            pinned_at_utc=pinned_at_utc,
            staged=True,
        )

    # ------------------------------------------------------------- evaluation
    def evaluate_pinned(
        self,
        edition: PinnedEdition,
        cases: Sequence[Any],
        top_k: int = 5,
        *,
        screen_only: bool = False,
        screen_coverage_orders: Optional[int] = None,
        screen_total_orders: Optional[int] = None,
        role: str = ROLE_BASELINE,
    ) -> EditionEvaluationSummary:
        """Run a benchmark over cases with a private pipeline bound to one snapshot."""
        pipeline = PinnedQueryPipeline(edition, self.policy)
        case_records: list[CaseRunRecord] = []
        observed_hashes: list[str] = []
        started = time.perf_counter()

        def runner(case: Any):
            prediction, used_hash = pipeline.run_case(case)
            observed_hashes.append(used_hash)
            case_records.append(
                CaseRunRecord(
                    order_id=case.query_id,
                    query_id=case.query_id,
                    edition_version=edition.version,
                    config_hash=used_hash,
                    predicted_terms=prediction.predicted_terms,
                    blocked_terms=prediction.blocked_terms,
                    predicted_ood=prediction.predicted_ood,
                )
            )
            return prediction

        metrics = self.probe.evaluate_benchmark(tuple(cases), runner, top_k=top_k)
        elapsed = time.perf_counter() - started

        distinct_hashes = tuple(dict.fromkeys(observed_hashes))
        dictionary_consistent = pipeline.config_hash == edition.config_hash and all(
            h == edition.config_hash for h in observed_hashes
        )
        mixed = not dictionary_consistent

        mark = self.build_result_mark(edition)
        return EditionEvaluationSummary(
            role=role,
            mark=mark,
            metrics=metrics,
            elapsed_seconds=round(elapsed, 6),
            dictionary_consistent=dictionary_consistent,
            mixed_edition_detected=mixed,
            observed_config_hashes=distinct_hashes,
            case_records=tuple(case_records),
            screen_only=screen_only,
            screen_coverage_orders=screen_coverage_orders,
            screen_total_orders=screen_total_orders,
        )

    def build_result_mark(self, edition: PinnedEdition) -> EditionResultMark:
        """Classify the pinned edition as CURRENT or HISTORICAL at report finalization."""
        hub = self.hub
        status_now: Optional[str] = edition.db_status_at_pin
        online_active = False
        if hub is not None and not edition.staged:
            try:
                record = hub.get_edition(edition.version)
                status_now = record.status
                active_state = hub.get_active_state()
                online_active = active_state.active_version == edition.version
            except KeyError:
                status_now = None
            except RuntimeError:
                status_now = edition.db_status_at_pin

        if edition.staged:
            result_mark = MARK_STAGED
            historical = False
        elif status_now == "ACTIVE":
            result_mark = MARK_CURRENT
            historical = False
        else:
            # SUPERSEDED / ROLLED_BACK / missing => the edition is deactivated at report time.
            result_mark = MARK_HISTORICAL
            historical = True

        return EditionResultMark(
            version=edition.version,
            edition_label=edition.edition_label,
            config_hash=edition.config_hash,
            db_status_at_pin=edition.db_status_at_pin,
            db_status_at_report=status_now,
            result_mark=result_mark,
            historical=historical,
            online_active_at_report=online_active,
            staged=edition.staged,
        )

    # -------------------------------------------------------------- orchestration
    def run_review(self, request: HandoverReviewRequest) -> EditionReviewReport:
        """Execute the full label audit -> pin -> impact -> decision -> report flow."""
        hub = self._require_hub()

        now_dt = parse_iso_utc(request.now_utc) if request.now_utc else datetime.now(timezone.utc)
        generated_at = format_iso_utc(now_dt)

        if request.deadline_utc:
            deadline_dt = parse_iso_utc(request.deadline_utc)
            deadline_iso = format_iso_utc(deadline_dt)
        elif request.time_budget_seconds is not None:
            deadline_dt = now_dt + timedelta(seconds=max(0.0, float(request.time_budget_seconds)))
            deadline_iso = format_iso_utc(deadline_dt)
        else:
            deadline_dt = None
            deadline_iso = None

        if deadline_dt is None:
            remaining_value: Optional[float] = math.inf
            remaining_repr: Optional[float] = None
        else:
            remaining_value = max(0.0, (deadline_dt - now_dt).total_seconds())
            remaining_repr = round(remaining_value, 6)

        samples = [coerce_sample(row, idx) for idx, row in enumerate(request.samples)]
        self._emit("label_audit_started", {"rows": len(samples)})
        audit = audit_label_consistency(samples)
        cases = audit.canonical_cases
        order_count = len(cases)
        self._emit(
            "label_audit_completed",
            {
                "total_rows": audit.total_rows,
                "total_orders": audit.total_orders,
                "included": audit.included_order_count,
                "excluded": audit.excluded_order_count,
            },
        )

        # ---- pin both editions BEFORE any evaluation (concurrency-safe snapshot) ----
        pin_baseline = (
            self.pin_version(request.baseline_version, generated_at)
            if request.baseline_version is not None
            else self.pin_active(generated_at)
        )
        if request.candidate_version is not None:
            pin_candidate = self.pin_version(request.candidate_version, generated_at)
        elif request.candidate_rules is not None:
            pin_candidate = self.pin_candidate_rules(
                request.candidate_rules,
                pin_baseline,
                generated_at,
                version=request.candidate_version,
                label=request.candidate_label,
            )
        else:
            pin_candidate = self.pin_active(generated_at)
            if request.candidate_label:
                # A label override on the active pin is only cosmetic; keep the snapshot hash.
                pin_candidate = PinnedEdition(
                    version=pin_candidate.version,
                    edition_label=request.candidate_label,
                    config_hash=pin_candidate.config_hash,
                    rules_payload=copy.deepcopy(pin_candidate.rules_payload),
                    db_status_at_pin=pin_candidate.db_status_at_pin,
                    pinned_at_utc=pin_candidate.pinned_at_utc,
                    staged=pin_candidate.staged,
                )
        self._emit(
            "editions_pinned",
            {
                "baseline": {"version": pin_baseline.version, "config_hash": pin_baseline.config_hash},
                "candidate": {"version": pin_candidate.version, "config_hash": pin_candidate.config_hash},
            },
        )

        cost = (
            max(0.0, float(request.estimated_candidate_rerun_seconds))
            if request.estimated_candidate_rerun_seconds is not None
            else max(0.0, float(request.seconds_per_order)) * order_count
        )
        margin = max(0.0, float(request.safety_margin_seconds))
        required = cost + margin
        feasible = remaining_value >= required - 1e-9

        time_accounting = TimeAccounting(
            decision_time_utc=generated_at,
            handover_deadline_utc=deadline_iso,
            remaining_seconds=remaining_repr,
            estimated_candidate_rerun_seconds=round(cost, 6),
            safety_margin_seconds=round(margin, 6),
            candidate_rerun_feasible=bool(feasible),
        )

        rule_diff = diff_rules(
            pin_baseline.rules_payload,
            pin_candidate.rules_payload,
            pin_baseline.version,
            pin_candidate.version,
        )

        # Baseline (old edition) full evaluation is always the fallback evidence block.
        self._emit("baseline_evaluation_started", {"version": pin_baseline.version})
        baseline_summary = self.evaluate_pinned(
            pin_baseline, cases, request.top_k, role=ROLE_BASELINE
        )
        self._emit("baseline_evaluation_completed", {"elapsed": baseline_summary.elapsed_seconds})

        candidate_summary: Optional[EditionEvaluationSummary] = None
        impact: Optional[ImpactAssessment] = None
        decision: Any = None

        if feasible:
            self._emit("candidate_evaluation_started", {"version": pin_candidate.version, "mode": "full"})
            candidate_summary = self.evaluate_pinned(
                pin_candidate, cases, request.top_k, role=ROLE_CANDIDATE
            )
            self._emit("candidate_evaluation_completed", {"elapsed": candidate_summary.elapsed_seconds})
            impact = assess_impact(
                baseline_summary,
                candidate_summary,
                exact=True,
                coverage_orders=order_count,
                total_orders=order_count,
                tolerance=request.degradation_tolerance,
                major_threshold=request.major_degradation_threshold,
                rule_diff=rule_diff,
            )
            decision = decide_delivery(
                remaining_seconds=remaining_repr if deadline_dt is not None else None,
                estimated_rerun_seconds=cost,
                safety_margin_seconds=margin,
                impact=impact,
                degradation_tolerance=request.degradation_tolerance,
                major_degradation_threshold=request.major_degradation_threshold,
                baseline_version=pin_baseline.version,
                candidate_version=pin_candidate.version,
                baseline_label=pin_baseline.edition_label,
                candidate_label=pin_candidate.edition_label,
            )
            chosen_role = decision.chosen_role
            chosen_summary = (
                candidate_summary if chosen_role == ROLE_CANDIDATE else baseline_summary
            )
        else:
            # Time budget cannot cover the full candidate rerun: bounded impact screen only.
            screen_limit = (
                order_count
                if request.impact_screen_max_orders is None
                else max(0, min(int(request.impact_screen_max_orders), order_count))
            )
            screen_cases = cases[:screen_limit]
            self._emit(
                "impact_screen_started",
                {"coverage": screen_limit, "total": order_count},
            )
            if screen_cases:
                baseline_screen = self.evaluate_pinned(
                    pin_baseline,
                    screen_cases,
                    request.top_k,
                    screen_only=True,
                    screen_coverage_orders=screen_limit,
                    screen_total_orders=order_count,
                    role=ROLE_BASELINE,
                )
                candidate_screen = self.evaluate_pinned(
                    pin_candidate,
                    screen_cases,
                    request.top_k,
                    screen_only=True,
                    screen_coverage_orders=screen_limit,
                    screen_total_orders=order_count,
                    role=ROLE_CANDIDATE,
                )
                impact = assess_impact(
                    baseline_screen,
                    candidate_screen,
                    exact=False,
                    coverage_orders=screen_limit,
                    total_orders=order_count,
                    tolerance=request.degradation_tolerance,
                    major_threshold=request.major_degradation_threshold,
                    rule_diff=rule_diff,
                )
                candidate_summary = candidate_screen
            else:
                candidate_summary = None
            self._emit("impact_screen_completed", {"impact_level": impact.impact_level if impact else None})
            decision = decide_delivery(
                remaining_seconds=remaining_repr if deadline_dt is not None else None,
                estimated_rerun_seconds=cost,
                safety_margin_seconds=margin,
                impact=impact,
                degradation_tolerance=request.degradation_tolerance,
                major_degradation_threshold=request.major_degradation_threshold,
                baseline_version=pin_baseline.version,
                candidate_version=pin_candidate.version,
                baseline_label=pin_baseline.edition_label,
                candidate_label=pin_candidate.edition_label,
            )
            # Policy always falls back to the fully evaluated baseline under time pressure.
            chosen_role = ROLE_BASELINE
            chosen_summary = baseline_summary

        self._emit("before_finalize", {"decision_code": decision.decision_code})

        # ---- finalization-time lifecycle marks against the live SQLite state ----
        baseline_mark = self.build_result_mark(pin_baseline)
        candidate_mark = self.build_result_mark(pin_candidate)
        marks_by_role = {ROLE_BASELINE: baseline_mark, ROLE_CANDIDATE: candidate_mark}
        delivered_mark = marks_by_role[chosen_role]

        try:
            active_state = hub.get_active_state()
            online_active = {
                "active_version": active_state.active_version,
                "active_config_hash": active_state.active_config_hash,
                "edition_label": active_state.edition_label,
                "updated_at_utc": active_state.updated_at,
            }
        except RuntimeError:
            online_active = {}

        warnings: list[str] = []
        if audit.excluded_orders:
            warnings.append(
                f"{ORDER_LABEL_CONFLICT}:{audit.excluded_order_count}_ORDER(S)_EXCLUDED_FROM_FORMAL_METRICS"
            )
        warnings.extend(decision.alerts)
        if not feasible:
            warnings.append("FULL_CANDIDATE_RERUN_SKIPPED_DUE_TO_HANDOVER_DEADLINE")
        if delivered_mark.historical:
            warnings.append("DELIVERED_EDITION_DEACTIVATED_AT_REPORT_TIME_MARKED_HISTORICAL")
        if pin_candidate.staged:
            warnings.append("CANDIDATE_RULES_STAGED_EPHEMERAL_SNAPSHOT_NOT_PUBLISHED")
        warnings = tuple(dict.fromkeys(warnings))

        notes = [
            "每份指标块均绑定评测开始时固定的单一词典版本快照（config_hash 校验一致）；"
            "评测与线上换版并发时，本报告不会混用两版词典。",
            (
                f"标签审计：{audit.total_rows} 条样本行、{audit.total_orders} 张询单；"
                f"{audit.included_order_count} 张单计入正式指标，"
                f"{audit.excluded_order_count} 张单因同单标签不一致整单剔除。"
            ),
            DECISION_HEADLINE_ZH.get(decision.decision_code, decision.rationale),
            VERDICT_LABEL_ZH.get(decision.verdict_code, decision.verdict_code),
        ]
        if delivered_mark.historical:
            notes.append(
                f"报告出具时所交版本 v{delivered_mark.version}（{delivered_mark.edition_label}）"
                f"已停用（库内状态 {delivered_mark.db_status_at_report}），该结果标注为历史结果 "
                f"{MARK_HISTORICAL}。"
            )
        else:
            notes.append(
                f"报告出具时所交版本 v{delivered_mark.version}（{delivered_mark.edition_label}）"
                f"仍为 ACTIVE，标注为当前结果 {MARK_CURRENT}。"
            )
        if online_active:
            notes.append(
                f"线上检索换版照常进行：出报告时线上活动版本为 v{online_active['active_version']}"
                f"（{online_active['edition_label']}），与本报告固定快照相互独立。"
            )

        evaluations = [baseline_summary]
        if candidate_summary is not None:
            evaluations.append(candidate_summary)

        report_id = request.report_id or f"REV-{now_dt.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
        report = EditionReviewReport(
            report_schema=REPORT_SCHEMA,
            report_id=report_id,
            title="缆绳召回换版复核报告",
            generated_at_utc=generated_at,
            time_accounting=time_accounting,
            label_audit=audit,
            decision=decision,
            delivered_role=chosen_role,
            delivered_mark=delivered_mark,
            formal_metrics=chosen_summary.metrics,
            evaluations=tuple(evaluations),
            impact=impact,
            online_active_at_report=online_active,
            warnings=warnings,
            notes=tuple(notes),
        )
        self._emit("report_completed", {"report_id": report_id, "decision_code": decision.decision_code})
        return report

    # Friendly alias for callers that prefer the verb phrase.
    def generate_review_report(self, request: HandoverReviewRequest) -> EditionReviewReport:
        return self.run_review(request)


def load_review_policy() -> Dict[str, Any]:
    """Load the shipped mooring policy parameters (thin wrapper for facade/CLI)."""
    return load_default_policy()


def generate_handover_report(
    cases: Optional[Sequence[Any]] = None,
    *,
    engine: Any = None,
    hub: Optional[RopeLexiconHubService] = None,
    db_path: str | Path | None = None,
    cases_file: str | Path | None = None,
    deadline_utc: Optional[str] = None,
    deadline: Optional[str] = None,
    time_budget_seconds: Optional[float] = None,
    remaining_seconds: Optional[float] = None,
    now_utc: Optional[str] = None,
    now: Optional[str] = None,
    baseline_version: Optional[int] = None,
    candidate_version: Optional[int] = None,
    candidate_rules: Optional[Dict[str, Any]] = None,
    candidate_rules_file: str | Path | None = None,
    candidate_label: Optional[str] = None,
    top_k: int = 5,
    degradation_tolerance: float = 0.0,
    major_degradation_threshold: float = 0.10,
    estimated_rerun_seconds: Optional[float] = None,
    rerun_seconds: Optional[float] = None,
    seconds_per_order: Optional[float] = None,
    seconds_per_case: Optional[float] = None,
    safety_margin_seconds: float = 0.0,
    impact_screen_max_orders: Optional[int] = 3,
    report_id: Optional[str] = None,
    output_path: str | Path | None = None,
    progress_callback: Optional[ProgressCallback] = None,
) -> EditionReviewReport:
    """Flexible facade building a review service and running one handover report.

    Accepts either an existing :class:`MarineRopeQueryEngine`, a raw hub, or a
    SQLite path (a default engine is bootstrapped from the shipped configs).
    ``cases`` may be dicts, :class:`ReviewSample`, or :class:`ProbeQueryCase`.
    """
    import json

    if cases is None and cases_file is not None:
        cases = json.loads(Path(cases_file).read_text(encoding="utf-8"))
    if cases is None:
        raise ValueError("generate_handover_report requires cases or cases_file")

    if candidate_rules is None and candidate_rules_file is not None:
        candidate_rules = json.loads(Path(candidate_rules_file).read_text(encoding="utf-8"))

    if engine is not None:
        active_hub = engine.hub
        policy = getattr(engine, "_policy", None)
        probe = getattr(engine, "probe", None)
    elif hub is not None:
        active_hub = hub
        policy = None
        probe = None
    else:
        from marine_rope_query.engine import MarineRopeQueryEngine

        engine = MarineRopeQueryEngine(db_path=db_path)
        active_hub = engine.hub
        policy = engine._policy
        probe = engine.probe

    effective_now = now_utc or now
    effective_deadline = deadline_utc or deadline
    effective_budget = time_budget_seconds
    if remaining_seconds is not None and effective_deadline is None and effective_budget is None:
        # Direct remaining-time injection: synthesize deadline relative to the decision clock.
        base_now = parse_iso_utc(effective_now) if effective_now else datetime.now(timezone.utc)
        effective_deadline = format_iso_utc(base_now + timedelta(seconds=float(remaining_seconds)))
        effective_now = format_iso_utc(base_now)

    effective_cost = (
        estimated_rerun_seconds
        if estimated_rerun_seconds is not None
        else rerun_seconds
    )
    per_order = seconds_per_order if seconds_per_order is not None else seconds_per_case
    effective_per_order = float(per_order) if per_order is not None else 0.0

    request = HandoverReviewRequest(
        samples=tuple(cases),
        deadline_utc=effective_deadline,
        time_budget_seconds=effective_budget,
        now_utc=effective_now,
        baseline_version=baseline_version,
        candidate_version=candidate_version,
        candidate_rules=candidate_rules,
        candidate_label=candidate_label,
        top_k=top_k,
        degradation_tolerance=degradation_tolerance,
        major_degradation_threshold=major_degradation_threshold,
        estimated_candidate_rerun_seconds=effective_cost,
        seconds_per_order=effective_per_order,
        safety_margin_seconds=safety_margin_seconds,
        impact_screen_max_orders=impact_screen_max_orders,
        report_id=report_id,
        output_path=str(output_path) if output_path else None,
    )
    service = EditionReviewService(
        hub=active_hub, policy=policy, probe=probe, progress_callback=progress_callback
    )
    report = service.run_review(request)
    if output_path is not None:
        from marine_rope_query.sqlite_wal import atomic_write_json

        atomic_write_json(output_path, report.to_json_dict())
    return report
