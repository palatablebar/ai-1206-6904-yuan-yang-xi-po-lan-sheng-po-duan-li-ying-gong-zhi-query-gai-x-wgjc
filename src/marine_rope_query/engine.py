"""Top-level orchestrator wiring all 8 maritime rope query modules."""

from __future__ import annotations

import copy
import json
import os
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence

from marine_rope_query.breakload_unit_norm.service import BreakloadUnitNormService
from marine_rope_query.cryo_sheath_gate.contracts import ClassCertificate, SheathSpec
from marine_rope_query.cryo_sheath_gate.service import CryoSheathGateService
from marine_rope_query.edition_review.contracts import (
    EditionReviewReport,
    HandoverReviewRequest,
)
from marine_rope_query.edition_review.service import EditionReviewService
from marine_rope_query.fiber_alias_tree.contracts import AliasEdge
from marine_rope_query.fiber_alias_tree.service import FiberAliasTreeService
from marine_rope_query.hawser_receipt_log.contracts import ExportResult, HawserDecisionReceipt
from marine_rope_query.hawser_receipt_log.service import HawserReceiptLogService
from marine_rope_query.hawser_term_lexer.service import HawserTermLexerService
from marine_rope_query.mooring_rank_cal.service import MooringRankCalService
from marine_rope_query.rope_lexicon_hub.contracts import LexiconActiveState, PublishResult
from marine_rope_query.rope_lexicon_hub.service import RopeLexiconHubService
from marine_rope_query.rope_recall_probe.contracts import (
    ProbeBenchmarkReport,
    ProbePrediction,
    ProbeQueryCase,
)
from marine_rope_query.rope_recall_probe.service import RopeRecallProbeService
from marine_rope_query.sqlite_wal import SqliteWalStore, utc_now_iso


def default_project_root() -> Path:
    """Locate project root directory from package layout."""
    return Path(__file__).resolve().parents[2]


class MarineRopeQueryEngine:
    """End-to-end mooring query rewriter, cryogenic gate, and edition controller."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        policy_path: str | Path | None = None,
        catalog_path: str | Path | None = None,
    ) -> None:
        root = default_project_root()
        resolved_db = db_path or os.environ.get("ROPE_DB_PATH") or (root / "data" / "marine_rope_query.sqlite3")
        resolved_policy = Path(policy_path or os.environ.get("ROPE_POLICY_PATH") or (root / "configs" / "mooring_policy.json"))
        resolved_catalog = Path(catalog_path or os.environ.get("ROPE_CATALOG_PATH") or (root / "configs" / "rope_catalog_seed.json"))

        self._policy: Dict[str, Any] = json.loads(resolved_policy.read_text(encoding="utf-8"))
        self._catalog: Dict[str, Any] = json.loads(resolved_catalog.read_text(encoding="utf-8"))

        self.store = SqliteWalStore(resolved_db)
        self.hub = RopeLexiconHubService(self.store)

        seed_rules = {
            "alias_edges": copy.deepcopy(self._catalog.get("alias_edges", [])),
            "sheath_catalog": copy.deepcopy(self._policy.get("sheath_catalog", {})),
            "class_certificates": copy.deepcopy(self._policy.get("class_certificates", [])),
        }
        seed_label = str(self._catalog.get("edition_label", "lexicon-seed-r1"))
        self.hub.bootstrap_if_empty(seed_label, seed_rules)
        active = self.hub.get_active_edition()

        self.lexer = HawserTermLexerService()
        self.normalizer = BreakloadUnitNormService()
        self.fiber_tree = FiberAliasTreeService(
            edges=self._parse_edges(active.rules_payload),
            config_hash=active.config_hash,
            mbl_tolerance_ratio=float(self._policy.get("mbl_tolerance_ratio", 0.02)),
            beam_width=int(self._policy.get("beam_width", 6)),
            max_hops=int(self._policy.get("beam_max_hops", 4)),
            length_penalty=float(self._policy.get("beam_length_penalty", 0.65)),
        )
        sheaths, certs = self._parse_sheath_policy(active.rules_payload)
        self.cryo_gate = CryoSheathGateService(
            sheaths=sheaths,
            certificates=certs,
            config_hash=active.config_hash,
            polar_threshold_c=float(self._policy.get("polar_threshold_c", -20.0)),
        )
        self.rank_cal = MooringRankCalService(
            temperature=float(self._policy.get("logit_temperature", 1.35)),
            ood_energy_threshold=float(self._policy.get("ood_energy_threshold", -1.15)),
            ood_min_domain_coverage=float(self._policy.get("ood_min_domain_coverage", 0.25)),
            extreme_logit_clamp=float(self._policy.get("extreme_logit_clamp", 600.0)),
        )
        self.receipt_log = HawserReceiptLogService(self.store, active.config_hash)
        self.probe = RopeRecallProbeService()
        self.review = EditionReviewService(hub=self.hub, policy=self._policy, probe=self.probe)

        self.hub.bind_downstream(self.fiber_tree, self.cryo_gate, self.receipt_log)

    @staticmethod
    def _parse_edges(rules_payload: Dict[str, Any]) -> Tuple[AliasEdge, ...]:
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

    @staticmethod
    def _parse_sheath_policy(
        rules_payload: Dict[str, Any],
    ) -> tuple[Dict[str, SheathSpec], tuple[ClassCertificate, ...]]:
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

    def process_query(
        self,
        raw_query: str,
        query_id: str | None = None,
        sea_area: str | None = None,
        ambient_temp_c: float | None = None,
        query_utc: str | None = None,
        strict_acyclic: bool = False,
        persist_receipt: bool = True,
    ) -> Dict[str, Any]:
        """Run full 7-stage mooring query rewrite, cryogenic gating, calibration, and receipting."""
        qid = query_id or f"qry-{uuid.uuid4().hex[:10]}"
        area = sea_area or str(self._policy.get("default_sea_area", "NORTH_ATLANTIC"))
        temp_c = float(
            self._policy.get("default_ambient_temp_c", 5.0)
            if ambient_temp_c is None
            else ambient_temp_c
        )
        ts_utc = query_utc or utc_now_iso()

        state = self.hub.get_active_state()
        lex_res = self.lexer.tokenize(raw_query)
        norm_spec = self.normalizer.normalize(lex_res)
        rewrite_tree = self.fiber_tree.build_rewrite_tree(norm_spec, strict_acyclic=strict_acyclic)
        cryo_decision = self.cryo_gate.evaluate(rewrite_tree, area, temp_c, ts_utc)
        has_num_spec = (norm_spec.mbl_kn is not None) or (norm_spec.diameter_mm is not None)
        ranking = self.rank_cal.score_and_calibrate(
            cryo_decision,
            domain_token_ratio=lex_res.domain_token_ratio,
            has_numeric_spec=has_num_spec,
        )

        mbl_str = str(norm_spec.mbl_kn) if norm_spec.mbl_kn is not None else None
        diam_str = str(norm_spec.diameter_mm) if norm_spec.diameter_mm is not None else None

        receipt: HawserDecisionReceipt | None = None
        if persist_receipt:
            receipt = self.receipt_log.build_and_persist(
                query_id=qid,
                raw_query=raw_query,
                lexicon_version=state.active_version,
                mbl_kn=mbl_str,
                diameter_mm=diam_str,
                rewrite_tree=rewrite_tree,
                cryo_decision=cryo_decision,
                ranking=ranking,
            )

        return {
            "query_id": qid,
            "lexicon_version": state.active_version,
            "config_hash": state.active_config_hash,
            "status_code": ranking.status_code,
            "accepted": ranking.accepted,
            "cleaned_text": lex_res.cleaned_text,
            "stripped_control_count": len(lex_res.stripped_control_positions),
            "tokens": [
                {
                    "normalized": t.normalized,
                    "raw_slice": t.raw_slice,
                    "kind": t.kind.value,
                    "char_span": list(t.char_span),
                    "utf8_byte_span": list(t.utf8_byte_span),
                }
                for t in lex_res.tokens
            ],
            "normalized_spec": {
                "mbl_kn": mbl_str,
                "diameter_mm": diam_str,
                "braid": norm_spec.braid.value,
                "fiber_family": norm_spec.fiber_family.value,
                "requires_surge_elongation": norm_spec.requires_surge_elongation,
                "conversions": [
                    {
                        "source_raw": c.source_raw,
                        "normalized_value": str(c.normalized_value),
                        "normalized_unit": c.normalized_unit,
                    }
                    for c in norm_spec.conversions
                ],
            },
            "rewrite_tree": {
                "root_term": rewrite_tree.root_term,
                "canonical_rep": rewrite_tree.canonical_rep,
                "detected_cycles": [list(c) for c in rewrite_tree.detected_cycles],
                "cache_hit": rewrite_tree.cache_hit,
                "branches": [asdict(b) for b in rewrite_tree.branches],
                "blocked_branches": [asdict(b) for b in rewrite_tree.blocked_branches],
            },
            "cryo_gate": {
                "sea_area": cryo_decision.sea_area,
                "ambient_temp_c": cryo_decision.ambient_temp_c,
                "query_utc": cryo_decision.query_utc,
                "polar_regime": cryo_decision.polar_regime,
                "overlap_conflicts": list(cryo_decision.overlap_conflicts),
                "blocked_items": [asdict(item) for item in cryo_decision.blocked_items],
            },
            "calibration": asdict(ranking.calibration),
            "candidates": [asdict(c) for c in ranking.candidates],
            "receipt_id": receipt.receipt_id if receipt else None,
            "receipt_digest": receipt.digest_sha256 if receipt else None,
        }

    def publish_lexicon(
        self,
        edition_label: str,
        rules_payload: Dict[str, Any],
        expected_version: int,
        note: str = "",
    ) -> PublishResult:
        """Publish a full or patched lexicon edition with optimistic lock check."""
        active = self.hub.get_active_edition()
        merged = copy.deepcopy(active.rules_payload)
        for key in ("alias_edges", "sheath_catalog", "class_certificates"):
            if key in rules_payload:
                merged[key] = copy.deepcopy(rules_payload[key])
        return self.hub.publish_edition(
            edition_label=edition_label,
            rules_payload=merged,
            expected_version=expected_version,
            note=note,
        )

    def rollback_lexicon(self, target_version: int, expected_version: int, note: str = "rollback") -> PublishResult:
        """Roll back active lexicon to an earlier version and broadcast invalidation."""
        return self.hub.rollback_edition(target_version=target_version, expected_version=expected_version, note=note)

    def get_lexicon_state(self) -> LexiconActiveState:
        """Return active version metadata."""
        return self.hub.get_active_state()

    def export_receipts(self, output_path: str | Path, blocked_only: bool = False) -> ExportResult:
        """Export persisted receipts atomically as JSON."""
        return self.receipt_log.export_receipts_json(output_path, blocked_only=blocked_only)

    def evaluate_probe(self, cases: Sequence[ProbeQueryCase], top_k: int = 5) -> ProbeBenchmarkReport:
        """Run offline benchmark queries through the active query pipeline."""

        def run_case(case: ProbeQueryCase) -> ProbePrediction:
            res = self.process_query(
                raw_query=case.raw_query,
                query_id=case.query_id,
                sea_area=case.sea_area,
                ambient_temp_c=case.ambient_temp_c,
                query_utc=case.query_utc,
                persist_receipt=False,
            )
            preds = tuple(c["target_term"] for c in res["candidates"])
            blocked_terms = tuple(
                [b["candidate_term"] for b in res["rewrite_tree"]["blocked_branches"]]
                + [b["sheath_code"] for b in res["cryo_gate"]["blocked_items"]]
            )
            return ProbePrediction(
                query_id=case.query_id,
                predicted_terms=preds,
                blocked_terms=blocked_terms,
                predicted_ood=bool(res["calibration"]["ood_rejected"]),
            )

        return self.probe.evaluate_benchmark(cases, run_case, top_k=top_k)

    def run_edition_review(self, request: HandoverReviewRequest) -> EditionReviewReport:
        """Produce the deadline-bounded, version-pinned shift-handover review report."""
        return self.review.run_review(request)

    def generate_edition_review_report(self, request: HandoverReviewRequest) -> EditionReviewReport:
        """Alias of :meth:`run_edition_review` for callers preferring verb phrasing."""
        return self.review.generate_review_report(request)
