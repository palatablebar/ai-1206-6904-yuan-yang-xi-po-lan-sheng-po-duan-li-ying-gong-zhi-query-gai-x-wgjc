"""Unit tests for rope_recall_probe."""

import unittest

from marine_rope_query.rope_recall_probe import (
    ProbePrediction,
    ProbeQueryCase,
    RopeRecallProbeService,
)


class TestRopeRecallProbe(unittest.TestCase):
    def setUp(self) -> None:
        self.probe = RopeRecallProbeService()

    def test_normal_recall_mrr_ndcg_and_block_metrics(self) -> None:
        cases = [
            ProbeQueryCase("Q1", "120tf HMPE", "ARCTIC", -30.0, "2026-06-01T00:00:00Z", ("HMPE", "HMPE_CRYO_12S"), ("PP",), False),
            ProbeQueryCase("Q2", "810kN PA6", "NORTH_ATLANTIC", 5.0, "2026-06-01T00:00:00Z", ("PA6_SURGE_TAIL",), ("HMPE",), False),
        ]
        preds = [
            ProbePrediction("Q1", ("HMPE", "HMPE_CRYO_12S"), ("PP",), False),
            ProbePrediction("Q2", ("OTHER", "PA6_SURGE_TAIL"), ("HMPE",), False),
        ]
        rep = self.probe.evaluate_predictions(cases, preds, top_k=5)
        self.assertEqual(rep.status_code, "OK")
        self.assertAlmostEqual(rep.macro_recall_at_k, 1.0, places=6)
        self.assertAlmostEqual(rep.macro_mrr, 0.75, places=6)
        self.assertAlmostEqual(rep.substitution_block_precision, 1.0, places=6)
        self.assertAlmostEqual(rep.substitution_block_recall, 1.0, places=6)

    def test_zero_positive_and_zero_hit_boundary_safe(self) -> None:
        cases = [
            ProbeQueryCase("Q-EMPTY-POS", "920kN Dacron", "BALTIC_ICE", -25.0, "2026-12-31T00:00:00Z", (), ("SH_PU_LOWTEMP",), False),
            ProbeQueryCase("Q-ZERO-HIT", "120tf HMPE", "ARCTIC", -30.0, "2026-06-01T00:00:00Z", ("HMPE",), (), False),
        ]
        preds = [
            ProbePrediction("Q-EMPTY-POS", (), ("SH_PU_LOWTEMP",), False),
            ProbePrediction("Q-ZERO-HIT", ("UNRELATED",), (), False),
        ]
        rep = self.probe.evaluate_predictions(cases, preds, top_k=5)
        self.assertEqual(rep.status_code, "DEGRADED_EMPTY_HITS")
        self.assertEqual(rep.empty_positive_queries, 1)
        self.assertEqual(rep.zero_hit_queries, 1)
        self.assertEqual(rep.macro_recall_at_k, 0.0)
        self.assertEqual(rep.macro_ndcg_at_k, 0.0)

    def test_empty_benchmark_returns_safe_status(self) -> None:
        rep = self.probe.evaluate_predictions([], [], top_k=5)
        self.assertEqual(rep.status_code, "EMPTY_BENCHMARK")
        self.assertEqual(rep.total_queries, 0)
        self.assertEqual(rep.macro_mrr, 0.0)

    def test_ood_rejection_accuracy_accounting(self) -> None:
        cases = [
            ProbeQueryCase("Q-OOD-1", "espresso cup", "NORTH_ATLANTIC", 10.0, "2026-06-01T00:00:00Z", (), (), True),
            ProbeQueryCase("Q-IN-1", "120tf HMPE", "NORTH_ATLANTIC", 10.0, "2026-06-01T00:00:00Z", ("HMPE",), (), False),
        ]
        preds = [
            ProbePrediction("Q-OOD-1", (), (), True),
            ProbePrediction("Q-IN-1", ("HMPE",), (), False),
        ]
        rep = self.probe.evaluate_predictions(cases, preds, top_k=5)
        self.assertAlmostEqual(rep.ood_rejection_accuracy, 1.0, places=6)

    def test_evaluation_is_permutation_invariant(self) -> None:
        c1 = ProbeQueryCase("Q1", "120tf HMPE", "ARCTIC", -30.0, "2026-06-01T00:00:00Z", ("HMPE",), ("PP",), False)
        c2 = ProbeQueryCase("Q2", "810kN PA6", "NORTH_ATLANTIC", 5.0, "2026-06-01T00:00:00Z", ("PA6_SURGE_TAIL",), (), False)
        p1 = ProbePrediction("Q1", ("HMPE",), ("PP",), False)
        p2 = ProbePrediction("Q2", ("PA6_SURGE_TAIL",), (), False)
        r_fwd = self.probe.evaluate_predictions([c1, c2], [p1, p2], top_k=5)
        r_rev = self.probe.evaluate_predictions([c2, c1], [p2, p1], top_k=5)
        self.assertEqual(r_fwd, r_rev)

    def test_callback_runner_integration(self) -> None:
        cases = [
            ProbeQueryCase("Q-CB", "120tf HMPE", "ARCTIC", -30.0, "2026-06-01T00:00:00Z", ("HMPE",), (), False),
        ]
        rep = self.probe.evaluate_benchmark(
            cases,
            lambda c: ProbePrediction(c.query_id, ("HMPE",), (), False),
            top_k=3,
        )
        self.assertEqual(rep.status_code, "OK")
        self.assertAlmostEqual(rep.macro_ndcg_at_k, 1.0, places=6)


if __name__ == "__main__":
    unittest.main()
