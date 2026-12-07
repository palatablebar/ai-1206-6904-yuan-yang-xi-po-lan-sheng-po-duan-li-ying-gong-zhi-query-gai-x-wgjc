"""Rule-change diffing and candidate-vs-baseline recall impact assessment."""

from __future__ import annotations

from typing import Any, Dict, Tuple

from marine_rope_query.edition_review.contracts import (
    ImpactAssessment,
    RuleChangeDiff,
)
from marine_rope_query.edition_review.policy import classify_impact_level
from marine_rope_query.edition_review.contracts import EditionEvaluationSummary


def _edge_key(edge: Dict[str, Any]) -> Tuple[str, str]:
    return (str(edge.get("src", "")).upper(), str(edge.get("dst", "")).upper())


def diff_rules(
    baseline_payload: Dict[str, Any],
    candidate_payload: Dict[str, Any],
    baseline_version: int,
    candidate_version: int,
) -> RuleChangeDiff:
    """Summarize structural lexicon/policy changes between two edition payloads."""
    base_edges = {_edge_key(e): e for e in baseline_payload.get("alias_edges", [])}
    cand_edges = {_edge_key(e): e for e in candidate_payload.get("alias_edges", [])}

    added = tuple(f"{src}->{dst}" for (src, dst) in sorted(set(cand_edges) - set(base_edges)))
    removed = tuple(f"{src}->{dst}" for (src, dst) in sorted(set(base_edges) - set(cand_edges)))
    changed: list[str] = []
    for key in sorted(set(base_edges) & set(cand_edges)):
        b, c = base_edges[key], cand_edges[key]
        diffs = []
        for field_name in ("weight", "fiber", "mbl_factor", "elongation_pct", "sheath_code"):
            if b.get(field_name) != c.get(field_name):
                diffs.append(f"{field_name}:{b.get(field_name)}->{c.get(field_name)}")
        if diffs:
            changed.append(f"{key[0]}->{key[1]} [{'; '.join(diffs)}]")

    base_sheaths = {str(k): v for k, v in baseline_payload.get("sheath_catalog", {}).items()}
    cand_sheaths = {str(k): v for k, v in candidate_payload.get("sheath_catalog", {}).items()}
    base_certs = {str(c.get("cert_id")): c for c in baseline_payload.get("class_certificates", [])}
    cand_certs = {str(c.get("cert_id")): c for c in candidate_payload.get("class_certificates", [])}

    sheath_changed: list[str] = []
    for code in sorted(set(base_sheaths) & set(cand_sheaths)):
        b_spec, c_spec = base_sheaths[code], cand_sheaths[code]
        spec_diffs = []
        for field_name in ("name", "min_operating_temp_c", "abrasion_grade", "polar_rated"):
            if b_spec.get(field_name) != c_spec.get(field_name):
                spec_diffs.append(
                    f"{field_name}:{b_spec.get(field_name)}->{c_spec.get(field_name)}"
                )
        if spec_diffs:
            sheath_changed.append(f"{code} [{'; '.join(spec_diffs)}]")

    certs_changed: list[str] = []
    for cert_id in sorted(set(base_certs) & set(cand_certs)):
        b_cert, c_cert = base_certs[cert_id], cand_certs[cert_id]
        cert_diffs = []
        for field_name in ("society", "sheath_code", "valid_from", "valid_until", "min_temp_c"):
            if b_cert.get(field_name) != c_cert.get(field_name):
                cert_diffs.append(f"{field_name}:{b_cert.get(field_name)}->{c_cert.get(field_name)}")
        if cert_diffs:
            certs_changed.append(f"{cert_id} [{'; '.join(cert_diffs)}]")

    dimensions = []
    if added:
        dimensions.append(f"alias_edges_added={len(added)}")
    if removed:
        dimensions.append(f"alias_edges_removed={len(removed)}")
    if changed:
        dimensions.append(f"alias_edges_changed={len(changed)}")
    if set(cand_sheaths) - set(base_sheaths):
        dimensions.append(f"sheath_codes_added={len(set(cand_sheaths) - set(base_sheaths))}")
    if set(base_sheaths) - set(cand_sheaths):
        dimensions.append(f"sheath_codes_removed={len(set(base_sheaths) - set(cand_sheaths))}")
    if sheath_changed:
        dimensions.append(f"sheath_specs_changed={len(sheath_changed)}")
    if set(cand_certs) - set(base_certs):
        dimensions.append(f"certificates_added={len(set(cand_certs) - set(base_certs))}")
    if set(base_certs) - set(cand_certs):
        dimensions.append(f"certificates_removed={len(set(base_certs) - set(cand_certs))}")
    if certs_changed:
        dimensions.append(f"certificates_changed={len(certs_changed)}")

    return RuleChangeDiff(
        baseline_version=int(baseline_version),
        candidate_version=int(candidate_version),
        alias_edges_added=added,
        alias_edges_removed=removed,
        alias_edges_changed=tuple(changed),
        sheath_codes_added=tuple(sorted(set(cand_sheaths) - set(base_sheaths))),
        sheath_codes_removed=tuple(sorted(set(base_sheaths) - set(cand_sheaths))),
        sheath_specs_changed=tuple(sheath_changed),
        certificate_ids_added=tuple(sorted(set(cand_certs) - set(base_certs))),
        certificate_ids_removed=tuple(sorted(set(base_certs) - set(cand_certs))),
        certificates_changed=tuple(certs_changed),
        changed_dimensions=tuple(dimensions),
    )


def _metrics_by_order(evaluation: EditionEvaluationSummary) -> Dict[str, Any]:
    return {m.query_id: m for m in evaluation.metrics.per_query}


def assess_impact(
    baseline_evaluation: EditionEvaluationSummary,
    candidate_evaluation: EditionEvaluationSummary,
    *,
    exact: bool,
    coverage_orders: int,
    total_orders: int,
    tolerance: float = 0.0,
    major_threshold: float = 0.10,
    rule_diff: RuleChangeDiff | None = None,
) -> ImpactAssessment:
    """Compare two separately-pinned evaluations over the same ordered orders."""
    b_report = baseline_evaluation.metrics
    c_report = candidate_evaluation.metrics
    b_by_id = _metrics_by_order(baseline_evaluation)
    c_by_id = _metrics_by_order(candidate_evaluation)

    recall_delta = round(c_report.macro_recall_at_k - b_report.macro_recall_at_k, 6)
    mrr_delta = round(c_report.macro_mrr - b_report.macro_mrr, 6)
    ndcg_delta = round(c_report.macro_ndcg_at_k - b_report.macro_ndcg_at_k, 6)
    block_prec_delta = round(
        c_report.substitution_block_precision - b_report.substitution_block_precision, 6
    )
    block_rec_delta = round(
        c_report.substitution_block_recall - b_report.substitution_block_recall, 6
    )
    ood_delta = round(c_report.ood_rejection_accuracy - b_report.ood_rejection_accuracy, 6)
    zero_hit_delta = c_report.zero_hit_queries - b_report.zero_hit_queries

    per_order_delta: Dict[str, float] = {}
    affected: list[str] = []
    for order_id in sorted(set(b_by_id) & set(c_by_id)):
        delta = round(c_by_id[order_id].recall_at_k - b_by_id[order_id].recall_at_k, 6)
        per_order_delta[order_id] = delta
        if delta < -float(tolerance) - 1e-9:
            affected.append(order_id)

    level = classify_impact_level(recall_delta, tolerance, major_threshold)
    degraded = recall_delta < -float(tolerance) - 1e-9

    return ImpactAssessment(
        baseline_version=baseline_evaluation.mark.version,
        candidate_version=candidate_evaluation.mark.version,
        exact=bool(exact),
        coverage_orders=int(coverage_orders),
        total_orders=int(total_orders),
        recall_delta=recall_delta,
        mrr_delta=mrr_delta,
        ndcg_delta=ndcg_delta,
        block_precision_delta=block_prec_delta,
        block_recall_delta=block_rec_delta,
        ood_accuracy_delta=ood_delta,
        zero_hit_delta=zero_hit_delta,
        degraded=degraded,
        impact_level=level,
        tolerance=float(tolerance),
        affected_order_ids=tuple(affected),
        per_order_recall_delta=per_order_delta,
        rule_diff=rule_diff,
    )
