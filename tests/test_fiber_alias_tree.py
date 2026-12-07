"""Unit tests for fiber_alias_tree."""

import unittest
from decimal import Decimal

from marine_rope_query.breakload_unit_norm import (
    BraidArchitecture,
    FiberFamily,
    NormalizedHawserSpec,
)
from marine_rope_query.fiber_alias_tree import AliasEdge, FiberAliasTreeService


class TestFiberAliasTree(unittest.TestCase):
    def _sample_edges(self) -> tuple[AliasEdge, ...]:
        return (
            AliasEdge("迪尼玛", "DYNEEMA_SK78", 0.96, "HMPE", 1.02, 3.6, "SH_UHMWPE_CRYO"),
            AliasEdge("DYNEEMA_SK78", "大力马", 0.95, "HMPE", 1.00, 3.5, "SH_UHMWPE_CRYO"),
            AliasEdge("大力马", "迪尼玛", 0.94, "HMPE", 1.00, 3.5, "SH_UHMWPE_CRYO"),
            AliasEdge("DYNEEMA_SK78", "HMPE", 0.98, "HMPE", 1.05, 3.8, "SH_UHMWPE_CRYO"),
            AliasEdge("HMPE", "HMPE_CRYO_12S", 0.93, "HMPE", 1.06, 3.8, "SH_UHMWPE_CRYO"),
            AliasEdge("HMPE_CRYO_12S", "HMPE_ARCTIC_PRO", 0.92, "HMPE", 1.08, 3.9, "SH_UHMWPE_CRYO"),
            AliasEdge("HMPE", "POLYPROPYLENE_PP", 0.45, "POLYPROPYLENE_PP", 0.25, 16.0, "SH_PVC_ECONOMY"),
            AliasEdge("NYLON_PA6", "PA6_SURGE_TAIL", 0.91, "NYLON_PA6", 1.03, 21.0, "SH_PU_LOWTEMP"),
            AliasEdge("NYLON_PA6", "HMPE", 0.60, "HMPE", 2.40, 3.5, "SH_UHMWPE_CRYO"),
        )

    def test_cyclic_alias_tarjan_condensation(self) -> None:
        svc = FiberAliasTreeService(self._sample_edges(), config_hash="cfg-v1")
        cond = svc.condensation
        self.assertGreaterEqual(len(cond.detected_cycles), 1)
        self.assertEqual(cond.node_to_rep["迪尼玛"], cond.node_to_rep["大力马"])
        self.assertEqual(cond.node_to_rep["DYNEEMA_SK78"], cond.node_to_rep["大力马"])

    def test_strict_acyclic_mode_rejects_cycles_explicitly(self) -> None:
        svc = FiberAliasTreeService(self._sample_edges(), config_hash="cfg-v1")
        spec = NormalizedHawserSpec(
            mbl_kn=Decimal("1200"),
            diameter_mm=Decimal("64"),
            braid=BraidArchitecture.TWELVE_STRAND_SINGLE,
            fiber_family=FiberFamily.HMPE,
            raw_fiber_aliases=("迪尼玛",),
            sheath_hint=None,
            requires_surge_elongation=False,
            min_elongation_pct=3.5,
        )
        res = svc.build_rewrite_tree(spec, strict_acyclic=True)
        self.assertEqual(res.branches, ())
        self.assertIn("CYCLE_REJECTED_STRICT_MODE", res.diagnostics)

    def test_beam_forbids_mbl_and_elongation_downgrade(self) -> None:
        svc = FiberAliasTreeService(self._sample_edges(), config_hash="cfg-v1")
        hmpe_spec = NormalizedHawserSpec(
            mbl_kn=Decimal("2400"),
            diameter_mm=Decimal("64"),
            braid=BraidArchitecture.TWELVE_STRAND_SINGLE,
            fiber_family=FiberFamily.HMPE,
            raw_fiber_aliases=("迪尼玛",),
            sheath_hint=None,
            requires_surge_elongation=False,
            min_elongation_pct=3.5,
        )
        hmpe_tree = svc.build_rewrite_tree(hmpe_spec)
        blocked_codes = {b.reason_code for b in hmpe_tree.blocked_branches}
        self.assertIn("MBL_DOWNGRADE_FORBIDDEN", blocked_codes)
        self.assertNotIn("POLYPROPYLENE_PP", {b.target_term for b in hmpe_tree.branches})

        nylon_spec = NormalizedHawserSpec(
            mbl_kn=Decimal("810"),
            diameter_mm=Decimal("64"),
            braid=BraidArchitecture.EIGHT_STRAND_PLAITED,
            fiber_family=FiberFamily.NYLON_PA6,
            raw_fiber_aliases=("NYLON_PA6",),
            sheath_hint=None,
            requires_surge_elongation=True,
            min_elongation_pct=18.0,
        )
        nylon_tree = svc.build_rewrite_tree(nylon_spec)
        nylon_blocked = {b.reason_code for b in nylon_tree.blocked_branches}
        self.assertIn("ELONGATION_DOWNGRADE_FORBIDDEN", nylon_blocked)
        self.assertNotIn("HMPE", {b.target_term for b in nylon_tree.branches})

    def test_length_normalization_does_not_penalize_multi_hop_canonical_paths(self) -> None:
        svc = FiberAliasTreeService(self._sample_edges(), config_hash="cfg-v1", length_penalty=0.75)
        spec = NormalizedHawserSpec(
            mbl_kn=Decimal("2400"),
            diameter_mm=Decimal("64"),
            braid=BraidArchitecture.TWELVE_STRAND_SINGLE,
            fiber_family=FiberFamily.HMPE,
            raw_fiber_aliases=("迪尼玛",),
            sheath_hint=None,
            requires_surge_elongation=False,
            min_elongation_pct=3.5,
        )
        tree = svc.build_rewrite_tree(spec)
        multi_hop = [b for b in tree.branches if len(b.path) >= 3]
        self.assertTrue(multi_hop)
        for b in multi_hop:
            self.assertGreater(b.length_normalized_score, b.raw_log_score)

    def test_self_loop_detected_by_tarjan(self) -> None:
        edges = (AliasEdge("HMPE", "HMPE", 0.99, "HMPE", 1.0, 3.5, "SH_UHMWPE_CRYO"),)
        svc = FiberAliasTreeService(edges, config_hash="cfg-self")
        self.assertIn(("HMPE", "HMPE"), svc.condensation.detected_cycles)

    def test_cache_hit_and_invalidation_on_config_hash(self) -> None:
        svc = FiberAliasTreeService(self._sample_edges(), config_hash="cfg-v1")
        spec = NormalizedHawserSpec(
            mbl_kn=Decimal("2400"),
            diameter_mm=Decimal("64"),
            braid=BraidArchitecture.TWELVE_STRAND_SINGLE,
            fiber_family=FiberFamily.HMPE,
            raw_fiber_aliases=("迪尼玛",),
            sheath_hint=None,
            requires_surge_elongation=False,
            min_elongation_pct=3.5,
        )
        first = svc.build_rewrite_tree(spec)
        second = svc.build_rewrite_tree(spec)
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)
        evicted = svc.invalidate_cache("cfg-v2")
        self.assertEqual(evicted, 1)
        third = svc.build_rewrite_tree(spec)
        self.assertFalse(third.cache_hit)
        self.assertEqual(third.config_hash, "cfg-v2")


if __name__ == "__main__":
    unittest.main()
