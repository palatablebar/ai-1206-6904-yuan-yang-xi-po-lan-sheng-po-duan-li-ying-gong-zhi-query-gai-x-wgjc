"""Isolated per-edition evaluation pipeline.

A :class:`PinnedQueryPipeline` owns private lexer/normalizer/rewrite/cryo/rank
services built from one immutable :class:`PinnedEdition` snapshot. It is never
registered with ``RopeLexiconHubService`` and therefore never receives cache
invalidation or dictionary reloads while a report is being assembled. Concurrent
online publishes only mutate SQLite and the engine's live downstream services.
"""

from __future__ import annotations

from typing import Any, Dict, Tuple

from marine_rope_query.breakload_unit_norm.service import BreakloadUnitNormService
from marine_rope_query.cryo_sheath_gate.contracts import ClassCertificate, SheathSpec
from marine_rope_query.cryo_sheath_gate.service import CryoSheathGateService
from marine_rope_query.fiber_alias_tree.contracts import AliasEdge
from marine_rope_query.fiber_alias_tree.service import FiberAliasTreeService
from marine_rope_query.hawser_term_lexer.service import HawserTermLexerService
from marine_rope_query.mooring_rank_cal.service import MooringRankCalService
from marine_rope_query.rope_recall_probe.contracts import ProbePrediction, ProbeQueryCase

from marine_rope_query.edition_review.contracts import PinnedEdition


def parse_edges(rules_payload: Dict[str, Any]) -> Tuple[AliasEdge, ...]:
    return tuple(
        AliasEdge(
            src=str(e["src"]),
            dst=str(e["dst"]),
            weight=float(e["weight"]),
            fiber=str(e["fiber"]),
            mbl_factor=float(e["mbl_factor"]),
            elongation_pct=float(e["elongation_pct"]),
            sheath_code=str(e["sheath_code"]),
        )
        for e in rules_payload.get("alias_edges", [])
    )


def parse_sheath_policy(
    rules_payload: Dict[str, Any],
) -> Tuple[Dict[str, SheathSpec], Tuple[ClassCertificate, ...]]:
    sheaths: Dict[str, SheathSpec] = {}
    for code, item in rules_payload.get("sheath_catalog", {}).items():
        sheaths[code] = SheathSpec(
            sheath_code=str(code),
            name=str(item["name"]),
            min_operating_temp_c=float(item["min_operating_temp_c"]),
            abrasion_grade=int(item["abrasion_grade"]),
            polar_rated=bool(item["polar_rated"]),
        )
    certs = tuple(
        ClassCertificate(
            cert_id=str(c["cert_id"]),
            society=str(c["society"]),
            sheath_code=str(c["sheath_code"]),
            valid_from_utc=str(c["valid_from"]),
            valid_until_utc=str(c["valid_until"]),
            min_temp_c=float(c["min_temp_c"]),
        )
        for c in rules_payload.get("class_certificates", [])
    )
    return sheaths, certs


class PinnedQueryPipeline:
    """Run the full query pipeline against exactly one pinned dictionary."""

    def __init__(self, edition: PinnedEdition, policy: Dict[str, Any] | None = None) -> None:
        self.edition = edition
        policy = policy or {}
        self.policy = policy
        self.lexer = HawserTermLexerService()
        self.normalizer = BreakloadUnitNormService()
        self.fiber_tree = FiberAliasTreeService(
            edges=parse_edges(edition.rules_payload),
            config_hash=edition.config_hash,
            mbl_tolerance_ratio=float(policy.get("mbl_tolerance_ratio", 0.02)),
            beam_width=int(policy.get("beam_width", 6)),
            max_hops=int(policy.get("beam_max_hops", 4)),
            length_penalty=float(policy.get("beam_length_penalty", 0.65)),
        )
        sheaths, certs = parse_sheath_policy(edition.rules_payload)
        self.cryo_gate = CryoSheathGateService(
            sheaths=sheaths,
            certificates=certs,
            config_hash=edition.config_hash,
            polar_threshold_c=float(policy.get("polar_threshold_c", -20.0)),
        )
        self.rank_cal = MooringRankCalService(
            temperature=float(policy.get("logit_temperature", 1.35)),
            ood_energy_threshold=float(policy.get("ood_energy_threshold", -1.15)),
            ood_min_domain_coverage=float(policy.get("ood_min_domain_coverage", 0.25)),
            extreme_logit_clamp=float(policy.get("extreme_logit_clamp", 600.0)),
        )

    @property
    def config_hash(self) -> str:
        """Fingerprint of the dictionary this private pipeline is bound to."""
        return self.fiber_tree.config_hash

    def run_case(self, case: ProbeQueryCase) -> Tuple[ProbePrediction, str]:
        """Execute one benchmark order through the pinned stages; return prediction + hash."""
        lex_res = self.lexer.tokenize(case.raw_query)
        norm_spec = self.normalizer.normalize(lex_res)
        rewrite_tree = self.fiber_tree.build_rewrite_tree(norm_spec)
        cryo_decision = self.cryo_gate.evaluate(
            rewrite_tree, case.sea_area, case.ambient_temp_c, case.query_utc
        )
        has_numeric_spec = (norm_spec.mbl_kn is not None) or (norm_spec.diameter_mm is not None)
        ranking = self.rank_cal.score_and_calibrate(
            cryo_decision,
            domain_token_ratio=lex_res.domain_token_ratio,
            has_numeric_spec=has_numeric_spec,
        )
        predicted_terms = tuple(candidate.target_term for candidate in ranking.candidates)
        blocked_terms = tuple(
            [branch.candidate_term for branch in rewrite_tree.blocked_branches]
            + [item.sheath_code for item in cryo_decision.blocked_items]
        )
        prediction = ProbePrediction(
            query_id=case.query_id,
            predicted_terms=predicted_terms,
            blocked_terms=blocked_terms,
            predicted_ood=bool(ranking.calibration.ood_rejected),
        )
        return prediction, self.config_hash
