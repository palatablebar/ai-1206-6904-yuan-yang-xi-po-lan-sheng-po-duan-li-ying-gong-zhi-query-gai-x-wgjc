"""Unit tests for cryo_sheath_gate."""

import unittest

from marine_rope_query.cryo_sheath_gate import (
    ClassCertificate,
    CryoSheathGateService,
    SheathSpec,
)
from marine_rope_query.fiber_alias_tree import RewriteBranch, RewriteTreeResult


class TestCryoSheathGate(unittest.TestCase):
    def setUp(self) -> None:
        self.sheaths = {
            "SH_UHMWPE_CRYO": SheathSpec("SH_UHMWPE_CRYO", "Cryo UHMWPE", -55.0, 5, True),
            "SH_PU_LOWTEMP": SheathSpec("SH_PU_LOWTEMP", "LowTemp PU", -40.0, 4, True),
            "SH_PA_STD": SheathSpec("SH_PA_STD", "Std PA", -15.0, 3, False),
        }
        self.certs = (
            ClassCertificate("DNV-1", "DNV", "SH_UHMWPE_CRYO", "2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z", -55.0),
            ClassCertificate("CCS-1", "CCS", "SH_PU_LOWTEMP", "2026-03-01T00:00:00Z", "2026-12-31T00:00:00Z", -40.0),
            ClassCertificate("LR-1", "LR", "SH_PA_STD", "2025-01-01T00:00:00Z", "2026-06-01T00:00:00Z", -15.0),
        )
        self.gate = CryoSheathGateService(self.sheaths, self.certs, config_hash="cfg-1")

    def _tree_with(self, *sheath_codes: str) -> RewriteTreeResult:
        branches = tuple(
            RewriteBranch(
                path=("ROOT", f"TARGET_{code}"),
                target_term=f"TARGET_{code}",
                target_fiber="HMPE",
                sheath_code=code,
                estimated_mbl_kn=2000.0,
                elongation_pct=3.8,
                raw_log_score=-0.1,
                length_normalized_score=-0.1,
            )
            for code in sheath_codes
        )
        return RewriteTreeResult("ROOT", "ROOT", "cfg-1", (), branches, ())

    def test_half_open_utc_boundary_and_overlap(self) -> None:
        tree = self._tree_with("SH_PU_LOWTEMP")
        # Exact start timestamp is valid: [start, end)
        ok_start = self.gate.evaluate(tree, "NORTH_ATLANTIC", -10.0, "2026-03-01T00:00:00Z")
        self.assertEqual(len(ok_start.approved_branches), 1)
        # Exact end timestamp is expired under half-open [start, end)
        exp_end = self.gate.evaluate(tree, "NORTH_ATLANTIC", -10.0, "2026-12-31T00:00:00Z")
        self.assertEqual(len(exp_end.approved_branches), 0)
        self.assertEqual(exp_end.blocked_items[0].reason_code, "CERT_EXPIRED_AT_BOUNDARY")

    def test_timezone_offset_normalized_to_utc(self) -> None:
        tree = self._tree_with("SH_PU_LOWTEMP")
        # 2026-12-31T08:00:00+08:00 == 2026-12-31T00:00:00Z -> expired at boundary!
        res = self.gate.evaluate(tree, "NORTH_ATLANTIC", -5.0, "2026-12-31T08:00:00+08:00")
        self.assertEqual(res.query_utc, "2026-12-31T00:00:00Z")
        self.assertEqual(res.blocked_items[0].reason_code, "CERT_EXPIRED_AT_BOUNDARY")

    def test_overlapping_certificate_windows_flagged_and_blocked(self) -> None:
        overlap_certs = self.certs + (
            ClassCertificate("CCS-2", "CCS", "SH_PU_LOWTEMP", "2026-06-01T00:00:00Z", "2027-06-01T00:00:00Z", -40.0),
        )
        gate = CryoSheathGateService(self.sheaths, overlap_certs, config_hash="cfg-ov")
        tree = self._tree_with("SH_PU_LOWTEMP")
        res = gate.evaluate(tree, "NORTH_ATLANTIC", -5.0, "2026-07-01T00:00:00Z")
        self.assertTrue(res.overlap_conflicts)
        self.assertEqual(res.blocked_items[0].reason_code, "CERT_WINDOW_OVERLAP")

    def test_cryo_glass_transition_and_polar_rating_block(self) -> None:
        tree = self._tree_with("SH_UHMWPE_CRYO", "SH_PA_STD")
        res = self.gate.evaluate(tree, "ARCTIC", -30.0, "2026-04-01T00:00:00Z")
        self.assertTrue(res.polar_regime)
        self.assertEqual([b.sheath_code for b in res.approved_branches], ["SH_UHMWPE_CRYO"])
        self.assertEqual(res.blocked_items[0].reason_code, "CRYO_GLASS_TRANSITION")

    def test_polar_sea_area_rejects_non_polar_sheath_even_at_mild_temp(self) -> None:
        tree = self._tree_with("SH_PA_STD")
        res = self.gate.evaluate(tree, "BALTIC_ICE", -5.0, "2026-04-01T00:00:00Z")
        self.assertTrue(res.polar_regime)
        self.assertEqual(res.blocked_items[0].reason_code, "SHEATH_NOT_POLAR_RATED")

    def test_cache_invalidation_on_edition_change(self) -> None:
        tree = self._tree_with("SH_UHMWPE_CRYO")
        r1 = self.gate.evaluate(tree, "ARCTIC", -30.0, "2026-04-01T00:00:00Z")
        r2 = self.gate.evaluate(tree, "ARCTIC", -30.0, "2026-04-01T00:00:00Z")
        self.assertFalse(r1.cache_hit)
        self.assertTrue(r2.cache_hit)
        evicted = self.gate.invalidate_cache("cfg-2")
        self.assertEqual(evicted, 1)
        r3 = self.gate.evaluate(tree, "ARCTIC", -30.0, "2026-04-01T00:00:00Z")
        self.assertFalse(r3.cache_hit)
        self.assertEqual(r3.config_hash, "cfg-2")


if __name__ == "__main__":
    unittest.main()
