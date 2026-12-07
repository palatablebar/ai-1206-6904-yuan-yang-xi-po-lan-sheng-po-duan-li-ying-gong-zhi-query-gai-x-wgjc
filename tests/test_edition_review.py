"""Tests for the shift-handover edition review report subsystem."""

from __future__ import annotations

import io
import json
import logging
import contextlib
import tempfile
import threading
import time
import unittest
from pathlib import Path

from marine_rope_query.cli import main as cli_main
from marine_rope_query.edition_review import (
    DECISION_BASELINE_DEGRADATION_ALERT,
    DECISION_BASELINE_TIME_BUDGET,
    DECISION_CANDIDATE_FULL_RERUN,
    DECISION_CANDIDATE_REGRESSION,
    EditionReviewService,
    HandoverReviewRequest,
    ReviewSample,
    audit_label_consistency,
    decide_delivery,
    generate_handover_report,
)
from marine_rope_query.edition_review.contracts import IMPACT_MAJOR, IMPACT_NONE, ImpactAssessment
from marine_rope_query.edition_review.pipeline_compat import default_project_root
from marine_rope_query.engine import MarineRopeQueryEngine
from marine_rope_query.web_handler import dispatch

ROOT = default_project_root()
REVIEW_CASES = json.loads((ROOT / "sample_data" / "edition_review_cases.json").read_text(encoding="utf-8"))
NEW_RULES = json.loads((ROOT / "configs" / "edition_review_new_rules.json").read_text(encoding="utf-8"))


def _impact(delta: float, level: str = IMPACT_MAJOR, exact: bool = True) -> ImpactAssessment:
    return ImpactAssessment(
        baseline_version=1,
        candidate_version=2,
        exact=exact,
        coverage_orders=7,
        total_orders=7,
        recall_delta=delta,
        mrr_delta=0.0,
        ndcg_delta=0.0,
        block_precision_delta=0.0,
        block_recall_delta=0.0,
        ood_accuracy_delta=0.0,
        zero_hit_delta=0,
        degraded=delta < 0,
        impact_level=level,
        tolerance=0.0,
    )


class TestLabelConsistencyAudit(unittest.TestCase):
    def test_inconsistent_order_excluded_and_consistent_order_counted_once(self) -> None:
        rows = [
            {"order_id": "O1", "query_id": "a", "raw_query": "120tf HMPE",
             "expected_relevants": ["HMPE"], "expected_blocked_targets": [], "expected_ood": False},
            {"order_id": "O1", "query_id": "b", "raw_query": "120tf HMPE",
             "expected_relevants": ["HMPE", "HMPE_CRYO_12S"], "expected_blocked_targets": [],
             "expected_ood": False},
            {"order_id": "O2", "query_id": "c", "raw_query": "810kN PA6 tail",
             "expected_relevants": ["PA6_SURGE_TAIL"], "expected_blocked_targets": [], "expected_ood": False},
            {"order_id": "O2", "query_id": "d", "raw_query": "810kN PA6 tail",
             "expected_relevants": ["PA6_SURGE_TAIL"], "expected_blocked_targets": [], "expected_ood": False},
        ]
        samples = [ReviewSample.from_dict(r, i) for i, r in enumerate(rows)]
        audit = audit_label_consistency(samples)
        self.assertEqual(audit.total_rows, 4)
        self.assertEqual(audit.total_orders, 2)
        self.assertEqual(audit.included_order_count, 1)
        self.assertEqual(audit.excluded_order_count, 1)
        excluded = audit.excluded_orders[0]
        self.assertEqual(excluded.order_id, "O1")
        self.assertEqual(excluded.reason_code, "INCONSISTENT_LABELS")
        self.assertEqual(excluded.sample_count, 2)
        self.assertEqual(len(excluded.distinct_signatures), 2)
        self.assertEqual([c.query_id for c in audit.canonical_cases], ["O2"])

    def test_order_id_aliases_and_query_id_fallback(self) -> None:
        s1 = ReviewSample.from_dict({"inquiry_id": "T-9", "query_id": "q1", "raw_query": "x"}, 0)
        self.assertEqual(s1.order_id, "T-9")
        s2 = ReviewSample.from_dict({"query_id": "Q-ONLY", "raw_query": "y"}, 1)
        self.assertEqual(s2.order_id, "Q-ONLY")
        audit = audit_label_consistency([s1, s2])
        self.assertEqual(audit.included_order_count, 2)

    def test_committed_fixture_has_one_conflicting_order(self) -> None:
        samples = [ReviewSample.from_dict(r, i) for i, r in enumerate(REVIEW_CASES)]
        audit = audit_label_consistency(samples)
        self.assertEqual(audit.total_rows, 10)
        self.assertEqual(audit.total_orders, 8)
        self.assertEqual(audit.included_order_count, 7)
        self.assertEqual(
            [e.order_id for e in audit.excluded_orders], ["ORD-CONFLICT-07"]
        )


class TestDeliveryPolicy(unittest.TestCase):
    def test_ample_time_benign_impact_delivers_candidate(self) -> None:
        d = decide_delivery(
            remaining_seconds=3600, estimated_rerun_seconds=30,
            impact=_impact(0.0, IMPACT_NONE), baseline_version=1, candidate_version=2,
        )
        self.assertTrue(d.feasible)
        self.assertEqual(d.chosen_role, "CANDIDATE")
        self.assertEqual(d.chosen_version, 2)
        self.assertEqual(d.decision_code, DECISION_CANDIDATE_FULL_RERUN)

    def test_ample_time_regression_still_delivers_candidate_with_alert(self) -> None:
        d = decide_delivery(
            remaining_seconds=100, estimated_rerun_seconds=30,
            impact=_impact(-0.533333), baseline_version=1, candidate_version=2,
        )
        self.assertEqual(d.decision_code, DECISION_CANDIDATE_REGRESSION)
        self.assertEqual(d.chosen_role, "CANDIDATE")
        self.assertIn("CANDIDATE_RECALL_REGRESSION_DETECTED", d.alerts)
        self.assertEqual(d.verdict_code, "NEW_EDITION_RECALL_REGRESSION")

    def test_tight_time_benign_impact_falls_back_to_baseline(self) -> None:
        d = decide_delivery(
            remaining_seconds=5, estimated_rerun_seconds=60,
            impact=_impact(0.0, IMPACT_NONE, exact=False), baseline_version=1, candidate_version=2,
        )
        self.assertFalse(d.feasible)
        self.assertEqual(d.chosen_role, "BASELINE")
        self.assertEqual(d.chosen_version, 1)
        self.assertEqual(d.decision_code, DECISION_BASELINE_TIME_BUDGET)

    def test_tight_time_degradation_delivers_baseline_with_alert(self) -> None:
        d = decide_delivery(
            remaining_seconds=5, estimated_rerun_seconds=60,
            impact=_impact(-0.666666, exact=False), baseline_version=1, candidate_version=2,
        )
        self.assertEqual(d.decision_code, DECISION_BASELINE_DEGRADATION_ALERT)
        self.assertEqual(d.chosen_role, "BASELINE")
        self.assertIn("DEGRADATION_SCREEN_ONLY_FULL_RERUN_PENDING", d.alerts)

    def test_past_deadline_clamps_to_zero(self) -> None:
        d = decide_delivery(remaining_seconds=-12, estimated_rerun_seconds=10)
        self.assertEqual(d.remaining_seconds, 0.0)
        self.assertFalse(d.feasible)
        self.assertEqual(d.decision_code, DECISION_BASELINE_TIME_BUDGET)

    def test_no_deadline_means_unlimited_time(self) -> None:
        d = decide_delivery(remaining_seconds=None, estimated_rerun_seconds=10_000)
        self.assertTrue(d.feasible)
        self.assertEqual(d.chosen_role, "CANDIDATE")

    def test_tolerance_boundary(self) -> None:
        from marine_rope_query.edition_review.policy import classify_impact_level

        self.assertEqual(classify_impact_level(-0.001, tolerance=0.01), IMPACT_NONE)
        self.assertEqual(classify_impact_level(-0.05), "MINOR_DEGRADATION")
        self.assertEqual(classify_impact_level(-0.2), IMPACT_MAJOR)
        self.assertEqual(classify_impact_level(None), "UNKNOWN")


class TestEditionReviewEndToEnd(unittest.TestCase):
    def _engine_with_candidate(self, tmp: Path) -> MarineRopeQueryEngine:
        engine = MarineRopeQueryEngine(db_path=tmp / "review_test.sqlite3")
        pub = engine.publish_lexicon(
            "lexicon-2026.12-r2-rule-change", NEW_RULES, expected_version=1, note="test new rules"
        )
        self.assertTrue(pub.accepted, pub.error_detail)
        self.assertEqual(pub.active_version, 2)
        return engine

    def test_ample_time_report_pins_candidate_and_records_regression(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            engine = self._engine_with_candidate(Path(td))
            request = HandoverReviewRequest(
                samples=REVIEW_CASES,
                now_utc="2026-12-07T17:00:00Z",
                deadline_utc="2026-12-07T18:00:00Z",
                baseline_version=1,
                candidate_version=2,
                estimated_candidate_rerun_seconds=30,
                report_id="TEST-AMPLE",
            )
            report = engine.run_edition_review(request)
            d = report.to_json_dict()
            self.assertEqual(d["report_schema"], "marine_rope_query.edition_review_report/v1")
            self.assertEqual(d["report_id"], "TEST-AMPLE")
            self.assertEqual(d["decision"]["decision_code"], DECISION_CANDIDATE_REGRESSION)
            self.assertEqual(d["decision"]["chosen_role"], "CANDIDATE")
            self.assertEqual(d["decision"]["impact_level"], IMPACT_MAJOR)
            self.assertAlmostEqual(d["decision"]["recall_delta"], -0.533333, places=5)
            self.assertTrue(d["decision"]["impact_exact"])

            # Label hygiene: conflicting order excluded, formal metrics cover 7 orders.
            self.assertEqual(d["label_audit"]["excluded_order_count"], 1)
            self.assertEqual(d["formal_metrics"]["total_queries"], 7)
            self.assertEqual(d["formal_metrics"]["macro_recall_at_k"], 0.466667)
            self.assertEqual(d["delivered_mark"]["version"], 2)
            self.assertEqual(d["delivered_mark"]["result_mark"], "CURRENT_RESULT")
            self.assertFalse(d["delivered_mark"]["historical"])

            # Every evaluation block is single-dictionary and hash-uniform.
            self.assertEqual(len(d["evaluations"]), 2)
            for ev in d["evaluations"]:
                self.assertTrue(ev["dictionary_consistent"])
                self.assertFalse(ev["mixed_edition_detected"])
                self.assertEqual(len(ev["observed_config_hashes"]), 1)
                for rec in ev["case_records"]:
                    self.assertEqual(rec["config_hash"], ev["mark"]["config_hash"])
                    self.assertEqual(rec["edition_version"], ev["mark"]["version"])
            self.assertEqual(d["evaluations"][0]["role"], "BASELINE")
            self.assertEqual(d["evaluations"][0]["metrics"]["macro_recall_at_k"], 1.0)
            self.assertEqual(d["evaluations"][0]["mark"]["result_mark"], "HISTORICAL_RESULT")
            self.assertTrue(any("INCONSISTENT_LABELS" in w for w in d["warnings"]))
            rule_diff = d["impact"]["rule_diff"]
            self.assertIn("HMPE_CRYO_12S->HMPE_ARCTIC_PRO", rule_diff["alias_edges_removed"])
            self.assertTrue(
                any("SH_PU_LOWTEMP" in change and "min_operating_temp_c" in change
                    for change in rule_diff["sheath_specs_changed"])
            )

            # Report must be JSON serializable and carry Chinese provenance notes.
            encoded = json.dumps(d, ensure_ascii=False)
            self.assertIn("缆绳召回换版复核报告", encoded)
            self.assertIn("HISTORICAL_RESULT", encoded)

    def test_tight_deadline_uses_baseline_formal_metrics_with_screen_alert(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            engine = self._engine_with_candidate(Path(td))
            request = HandoverReviewRequest(
                samples=REVIEW_CASES,
                now_utc="2026-12-07T17:00:00Z",
                deadline_utc="2026-12-07T17:00:05Z",
                baseline_version=1,
                candidate_version=2,
                estimated_candidate_rerun_seconds=60,
                impact_screen_max_orders=3,
            )
            report = engine.run_edition_review(request)
            d = report.to_json_dict()
            self.assertEqual(d["decision"]["decision_code"], DECISION_BASELINE_DEGRADATION_ALERT)
            self.assertEqual(d["delivered_role"], "BASELINE")
            self.assertEqual(d["formal_metrics"]["macro_recall_at_k"], 1.0)
            # v1 was superseded by the v2 publish before/during report finalization.
            self.assertEqual(d["delivered_mark"]["result_mark"], "HISTORICAL_RESULT")
            self.assertEqual(d["delivered_mark"]["db_status_at_report"], "SUPERSEDED")
            impact = d["impact"]
            self.assertFalse(impact["exact"])
            self.assertEqual(impact["coverage_orders"], 3)
            self.assertEqual(impact["total_orders"], 7)
            self.assertLess(impact["recall_delta"], -0.5)
            candidate_block = [e for e in d["evaluations"] if e["role"] == "CANDIDATE"][0]
            self.assertTrue(candidate_block["screen_only"])
            self.assertTrue(any("FULL_CANDIDATE_RERUN_SKIPPED" in w for w in d["warnings"]))
            self.assertTrue(
                any("DELIVERED_EDITION_DEACTIVATED" in w for w in d["warnings"])
            )

    def test_version_deactivated_at_report_time_is_marked_historical(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            engine = self._engine_with_candidate(Path(td))
            # Online search switches again: roll back to v1 rules under a new monotonic v3.
            rb = engine.rollback_lexicon(target_version=1, expected_version=2, note="online rollback")
            self.assertTrue(rb.accepted)
            self.assertEqual(rb.active_version, 3)

            service = EditionReviewService(hub=engine.hub, policy=engine._policy, probe=engine.probe)
            request = HandoverReviewRequest(
                samples=REVIEW_CASES,
                now_utc="2026-12-07T18:30:00Z",
                time_budget_seconds=3600,
                baseline_version=1,
                candidate_version=2,
                estimated_candidate_rerun_seconds=30,
            )
            report = service.run_review(request)
            d = report.to_json_dict()
            # Delivered candidate v2 is now ROLLED_BACK (deactivated) -> historical.
            self.assertEqual(d["delivered_mark"]["version"], 2)
            self.assertEqual(d["delivered_mark"]["db_status_at_report"], "ROLLED_BACK")
            self.assertEqual(d["delivered_mark"]["result_mark"], "HISTORICAL_RESULT")
            self.assertTrue(d["delivered_mark"]["historical"])
            self.assertEqual(d["online_active_at_report"]["active_version"], 3)
            self.assertFalse(d["delivered_mark"]["online_active_at_report"])
            self.assertTrue(any("历史结果" in n for n in d["notes"]))

    def test_concurrent_online_publish_does_not_mix_dictionaries(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            engine = self._engine_with_candidate(Path(td))
            # Blow up the order count so the review window overlaps the publish storm.
            big_rows = []
            for i in range(48):
                for template in REVIEW_CASES[:6]:
                    row = dict(template)
                    row["order_id"] = f"STRESS-{i:03d}-{template['order_id']}"
                    row["query_id"] = f"STRESS-{i:03d}-{template['query_id']}"
                    big_rows.append(row)

            errors: list[BaseException] = []
            stop_publisher = threading.Event()

            def publish_storm() -> None:
                try:
                    while not stop_publisher.is_set():
                        state = engine.get_lexicon_state()
                        res = engine.publish_lexicon(
                            f"concurrent-switch-{state.active_version + 1}",
                            {},
                            expected_version=state.active_version,
                            note="concurrent online switch during review",
                        )
                        if not res.accepted:
                            # A conflicting switch lost the lock; retry with fresh state.
                            time.sleep(0.001)
                except BaseException as exc:  # pragma: no cover - surfaced via join
                    errors.append(exc)

            publisher = threading.Thread(target=publish_storm, daemon=True)
            publisher.start()
            try:
                request = HandoverReviewRequest(
                    samples=big_rows,
                    now_utc="2026-12-07T17:00:00Z",
                    deadline_utc="2026-12-07T19:00:00Z",
                    baseline_version=1,
                    candidate_version=2,
                    estimated_candidate_rerun_seconds=5,
                )
                report = engine.run_edition_review(request)
            finally:
                stop_publisher.set()
                publisher.join(timeout=30)

            self.assertFalse(publisher.is_alive())
            self.assertFalse(errors, errors)
            d = report.to_json_dict()
            self.assertEqual(d["label_audit"]["included_order_count"], len(big_rows))
            for ev in d["evaluations"]:
                self.assertTrue(ev["dictionary_consistent"], ev["role"])
                self.assertFalse(ev["mixed_edition_detected"], ev["role"])
                self.assertEqual(len(ev["observed_config_hashes"]), 1)
                pin_hash = ev["mark"]["config_hash"]
                self.assertTrue(all(r["config_hash"] == pin_hash for r in ev["case_records"]))
                # The pinned version's rules hash never changes; only its status may move.
                self.assertEqual(
                    engine.hub.get_edition(ev["mark"]["version"]).config_hash, pin_hash
                )
            json.dumps(d, ensure_ascii=False)

    def test_facade_with_db_path_and_output_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "reports" / "review.json"
            report = generate_handover_report(
                cases=REVIEW_CASES,
                db_path=Path(td) / "facade.sqlite3",
                cases_file=None,
                candidate_rules=NEW_RULES,
                now_utc="2026-12-07T17:00:00Z",
                deadline_utc="2026-12-07T18:00:00Z",
                estimated_rerun_seconds=30,
                baseline_version=None,
                candidate_version=None,
                output_path=out,
            )
            # No published v2: staged candidate merged onto bootstrapped v1.
            self.assertEqual(report.decision.chosen_role, "CANDIDATE")
            self.assertTrue(out.exists())
            on_disk = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(on_disk["report_id"], report.report_id)
            self.assertEqual(on_disk["decision"]["decision_code"], DECISION_CANDIDATE_REGRESSION)


class TestCLIReviewCommand(unittest.TestCase):
    def _run_cli(self, argv: list[str]) -> dict:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli_main(argv)
        self.assertEqual(code, 0, buf.getvalue())
        return json.loads(buf.getvalue())

    def test_review_command_ample_and_alias(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "cli.sqlite3"
            out = Path(td) / "review.json"
            payload = self._run_cli(
                [
                    "--db-path", str(db),
                    "review",
                    "--cases-file", str(ROOT / "sample_data" / "edition_review_cases.json"),
                    "--candidate-rules-file", str(ROOT / "configs" / "edition_review_new_rules.json"),
                    "--now", "2026-12-07T17:00:00Z",
                    "--deadline", "2026-12-07T18:00:00Z",
                    "--estimated-rerun-seconds", "30",
                    "--output", str(out),
                ]
            )
            self.assertEqual(payload["decision"]["decision_code"], DECISION_CANDIDATE_REGRESSION)
            self.assertEqual(payload["label_audit"]["excluded_order_count"], 1)
            self.assertTrue(out.exists())
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["report_schema"],
                             "marine_rope_query.edition_review_report/v1")

    def test_review_report_alias_tight_budget(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "cli2.sqlite3"
            payload = self._run_cli(
                [
                    "--db-path", str(db),
                    "review-report",
                    "--cases-file", str(ROOT / "sample_data" / "edition_review_cases.json"),
                    "--candidate-rules-file", str(ROOT / "configs" / "edition_review_new_rules.json"),
                    "--now", "2026-12-07T17:00:00Z",
                    "--time-budget-seconds", "5",
                    "--estimated-rerun-seconds", "60",
                    "--screen-max-orders", "3",
                ]
            )
            self.assertEqual(payload["decision"]["decision_code"], DECISION_BASELINE_DEGRADATION_ALERT)
            self.assertEqual(payload["delivered_role"], "BASELINE")


class TestReviewHTTPEndpoint(unittest.TestCase):
    def test_dispatch_handover_report(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            engine = MarineRopeQueryEngine(db_path=Path(td) / "http.sqlite3")
            body = {
                "samples": REVIEW_CASES,
                "candidate_rules": NEW_RULES,
                "now_utc": "2026-12-07T17:00:00Z",
                "deadline_utc": "2026-12-07T18:00:00Z",
                "estimated_candidate_rerun_seconds": 30,
            }
            status, payload = dispatch("POST", "/api/review/handover-report", body, engine)
            self.assertEqual(status, 200)
            self.assertEqual(payload["decision"]["decision_code"], DECISION_CANDIDATE_REGRESSION)
            self.assertEqual(payload["label_audit"]["excluded_order_count"], 1)

            status404, payload404 = dispatch("GET", "/api/review/nope", None, engine)
            self.assertEqual(status404, 404)
            self.assertEqual(payload404["error"], "NOT_FOUND")


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    unittest.main()
