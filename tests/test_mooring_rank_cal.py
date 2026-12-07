"""Unit tests for mooring_rank_cal."""

import math
import unittest

from marine_rope_query.cryo_sheath_gate import CryoGateDecision
from marine_rope_query.fiber_alias_tree import RewriteBranch
from marine_rope_query.mooring_rank_cal import MooringRankCalService


class TestMooringRankCal(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = MooringRankCalService(
            temperature=1.35,
            ood_energy_threshold=-1.15,
            ood_min_domain_coverage=0.25,
        )

    def test_extreme_logits_and_ood_rejection(self) -> None:
        # Shifted LogSumExp and Softmax remain finite across +/-500 logits where naive exp() overflows.
        extreme = [500.0, 499.0, -500.0]
        lse = self.svc.shifted_log_sum_exp(extreme)
        dec_ref = float(self.svc.decimal_reference_log_sum_exp(extreme))
        self.assertTrue(math.isfinite(lse))
        self.assertLess(abs(lse - dec_ref), 1e-6)

        probs = self.svc.shifted_softmax(extreme, temperature=1.0)
        self.assertEqual(len(probs), 3)
        self.assertTrue(all(math.isfinite(p) for p in probs))
        self.assertAlmostEqual(sum(probs), 1.0, places=6)

        # Synthetic OOD decision triggers explicit rejection instead of high-confidence output.
        empty_decision = CryoGateDecision("NORTH_ATLANTIC", 5.0, "2026-06-01T00:00:00Z", False, "cfg-1", (), ())
        ood_out = self.svc.score_and_calibrate(empty_decision, domain_token_ratio=0.0, has_numeric_spec=False)
        self.assertFalse(ood_out.accepted)
        self.assertEqual(ood_out.status_code, "OOD_REJECTED")
        self.assertTrue(ood_out.calibration.ood_rejected)

    def test_negative_extreme_logits_avoid_underflow_zero_division(self) -> None:
        neg = [-500.0, -501.0, -502.0]
        lse = self.svc.shifted_log_sum_exp(neg)
        probs = self.svc.shifted_softmax(neg, temperature=1.0)
        self.assertTrue(math.isfinite(lse))
        self.assertAlmostEqual(lse, -500.0 + math.log(1.0 + math.exp(-1.0) + math.exp(-2.0)), places=6)
        self.assertAlmostEqual(sum(probs), 1.0, places=6)

    def test_temperature_scaling_reduces_expected_calibration_error(self) -> None:
        # Overconfident logits with noisy labels benefit from T > 1 temperature scaling.
        logits = [3.5, 3.2, 2.8, 2.4, -2.9, -3.1, 1.8, -1.7, 3.0, -2.5]
        labels = [1, 0, 1, 1, 0, 1, 0, 0, 1, 0]
        best_t, ece_before, ece_after = self.svc.fit_temperature_grid(logits, labels)
        self.assertGreater(best_t, 1.0)
        self.assertLessEqual(ece_after, ece_before)

    def test_in_distribution_maritime_branches_ranked_and_accepted(self) -> None:
        b1 = RewriteBranch(("HMPE", "HMPE_CRYO_12S"), "HMPE_CRYO_12S", "HMPE", "SH_UHMWPE_CRYO", 2500.0, 3.8, -0.07, -0.07)
        b2 = RewriteBranch(("HMPE", "HMPE_CRYO_12S", "HMPE_ARCTIC_PRO"), "HMPE_ARCTIC_PRO", "HMPE", "SH_UHMWPE_CRYO", 2600.0, 3.9, -0.15, -0.13)
        decision = CryoGateDecision("ARCTIC", -30.0, "2026-06-01T00:00:00Z", True, "cfg-1", (b1, b2), ())
        out = self.svc.score_and_calibrate(decision, domain_token_ratio=0.85, has_numeric_spec=True)
        self.assertTrue(out.accepted)
        self.assertEqual(out.status_code, "REWRITE_OK")
        self.assertFalse(out.calibration.ood_rejected)
        self.assertAlmostEqual(sum(c.calibrated_prob for c in out.candidates), 1.0, places=4)

    def test_all_blocked_returns_non_ood_blocked_status(self) -> None:
        from marine_rope_query.cryo_sheath_gate import SheathBlockItem

        blocked = (SheathBlockItem("TARGET", "SH_PA_STD", "CRYO_GLASS_TRANSITION", "too cold", "2026-06-01T00:00:00Z"),)
        decision = CryoGateDecision("ARCTIC", -40.0, "2026-06-01T00:00:00Z", True, "cfg-1", (), blocked)
        out = self.svc.score_and_calibrate(decision, domain_token_ratio=0.8, has_numeric_spec=True)
        self.assertFalse(out.accepted)
        self.assertEqual(out.status_code, "ALL_CANDIDATES_BLOCKED")
        self.assertFalse(out.calibration.ood_rejected)

    def test_helmholtz_energy_threshold_rejects_weak_logits(self) -> None:
        weak_branch = RewriteBranch(("MISC",), "MISC", "UNKNOWN", "SH_PA_STD", None, 3.0, -2.5, -2.5)
        decision = CryoGateDecision("NORTH_ATLANTIC", 10.0, "2026-06-01T00:00:00Z", False, "cfg-1", (weak_branch,), ())
        out = self.svc.score_and_calibrate(decision, domain_token_ratio=0.25, has_numeric_spec=True)
        self.assertFalse(out.accepted)
        self.assertEqual(out.status_code, "OOD_REJECTED")
        self.assertEqual(out.calibration.ood_reason, "HELMHOLTZ_ENERGY_ABOVE_THRESHOLD")


if __name__ == "__main__":
    unittest.main()
