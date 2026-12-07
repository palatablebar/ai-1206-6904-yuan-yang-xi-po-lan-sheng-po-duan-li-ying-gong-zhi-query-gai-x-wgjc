"""Unit tests for rope_lexicon_hub."""

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from marine_rope_query.breakload_unit_norm import (
    BraidArchitecture,
    FiberFamily,
    NormalizedHawserSpec,
)
from marine_rope_query.cryo_sheath_gate import ClassCertificate, CryoSheathGateService, SheathSpec
from marine_rope_query.fiber_alias_tree import AliasEdge, FiberAliasTreeService
from marine_rope_query.hawser_receipt_log import HawserReceiptLogService
from marine_rope_query.rope_lexicon_hub import RopeLexiconHubService
from marine_rope_query.sqlite_wal import OptimisticLockError, SqliteWalStore


class TestRopeLexiconHub(unittest.TestCase):
    def _base_rules(self) -> dict:
        return {
            "alias_edges": [
                {
                    "src": "迪尼玛",
                    "dst": "HMPE",
                    "weight": 0.95,
                    "fiber": "HMPE",
                    "mbl_factor": 1.02,
                    "elongation_pct": 3.7,
                    "sheath_code": "SH_UHMWPE_CRYO",
                }
            ],
            "sheath_catalog": {
                "SH_UHMWPE_CRYO": {
                    "name": "Cryo UHMWPE",
                    "min_operating_temp_c": -55.0,
                    "abrasion_grade": 5,
                    "polar_rated": True,
                }
            },
            "class_certificates": [
                {
                    "cert_id": "DNV-2026",
                    "society": "DNV",
                    "sheath_code": "SH_UHMWPE_CRYO",
                    "valid_from": "2026-01-01T00:00:00Z",
                    "valid_until": "2027-01-01T00:00:00Z",
                    "min_temp_c": -55.0,
                }
            ],
        }

    def _setup_hub(self, tmp_dir: str):
        store = SqliteWalStore(Path(tmp_dir) / "lexicon.sqlite3")
        hub = RopeLexiconHubService(store)
        v1 = hub.bootstrap_if_empty("seed-r1", self._base_rules())
        fiber_svc = FiberAliasTreeService(
            (AliasEdge("迪尼玛", "HMPE", 0.95, "HMPE", 1.02, 3.7, "SH_UHMWPE_CRYO"),),
            config_hash=v1.config_hash,
        )
        cryo_svc = CryoSheathGateService(
            {"SH_UHMWPE_CRYO": SheathSpec("SH_UHMWPE_CRYO", "Cryo UHMWPE", -55.0, 5, True)},
            (ClassCertificate("DNV-2026", "DNV", "SH_UHMWPE_CRYO", "2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z", -55.0),),
            config_hash=v1.config_hash,
        )
        receipt_svc = HawserReceiptLogService(store, v1.config_hash)
        hub.bind_downstream(fiber_svc, cryo_svc, receipt_svc)
        return store, hub, fiber_svc, cryo_svc, receipt_svc

    def test_bootstrap_is_idempotent_and_wal_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, hub, *_ = self._setup_hub(tmp)
            second = hub.bootstrap_if_empty("seed-r2", self._base_rules())
            self.assertEqual(second.version, 1)
            wal_info = store.inspect_wal_info()
            self.assertEqual(wal_info.journal_mode.lower(), "wal")

    def test_optimistic_lock_and_invalidation_broadcast(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, hub, fiber_svc, cryo_svc, receipt_svc = self._setup_hub(tmp)
            spec = NormalizedHawserSpec(
                mbl_kn=Decimal("2000"),
                diameter_mm=Decimal("64"),
                braid=BraidArchitecture.TWELVE_STRAND_SINGLE,
                fiber_family=FiberFamily.HMPE,
                raw_fiber_aliases=("迪尼玛",),
                sheath_hint=None,
                requires_surge_elongation=False,
                min_elongation_pct=3.5,
            )
            tree = fiber_svc.build_rewrite_tree(spec)
            cryo_svc.evaluate(tree, "ARCTIC", -30.0, "2026-06-01T00:00:00Z")

            new_rules = self._base_rules()
            new_rules["alias_edges"].append(
                {
                    "src": "HMPE",
                    "dst": "HMPE_ARCTIC_V2",
                    "weight": 0.94,
                    "fiber": "HMPE",
                    "mbl_factor": 1.05,
                    "elongation_pct": 3.9,
                    "sheath_code": "SH_UHMWPE_CRYO",
                }
            )
            pub = hub.publish_edition("r2", new_rules, expected_version=1, note="add v2 target")
            self.assertTrue(pub.accepted)
            self.assertEqual(pub.active_version, 2)
            targets = {b.target_module for b in pub.broadcasts}
            self.assertEqual(targets, {"fiber_alias_tree", "cryo_sheath_gate", "hawser_receipt_log"})
            self.assertEqual(fiber_svc.config_hash, pub.active_config_hash)
            self.assertEqual(cryo_svc.config_hash, pub.active_config_hash)
            self.assertEqual(receipt_svc.config_hash, pub.active_config_hash)

            # Stale expected_version=1 must be rejected cleanly!
            stale = hub.publish_edition("stale", new_rules, expected_version=1)
            self.assertFalse(stale.accepted)
            self.assertEqual(stale.error_code, "STALE_VERSION_CONFLICT")
            self.assertEqual(stale.active_version, 2)

    def test_optimistic_lock_raises_when_requested(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, hub, *_ = self._setup_hub(tmp)
            with self.assertRaises(OptimisticLockError):
                hub.publish_edition("bad", self._base_rules(), expected_version=99, raise_on_conflict=True)

    def test_rollback_creates_monotonic_version_and_restores_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, hub, fiber_svc, *_ = self._setup_hub(tmp)
            v2_rules = self._base_rules()
            v2_rules["alias_edges"].append(
                {
                    "src": "HMPE",
                    "dst": "HMPE_TEMP_BRANCH",
                    "weight": 0.91,
                    "fiber": "HMPE",
                    "mbl_factor": 1.03,
                    "elongation_pct": 3.8,
                    "sheath_code": "SH_UHMWPE_CRYO",
                }
            )
            hub.publish_edition("r2", v2_rules, expected_version=1)
            rb = hub.rollback_edition(target_version=1, expected_version=2, note="revert temp branch")
            self.assertTrue(rb.accepted)
            self.assertEqual(rb.active_version, 3)
            self.assertNotIn("HMPE_TEMP_BRANCH", fiber_svc.condensation.node_to_rep)

    def test_invalidation_events_persisted_in_sqlite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, hub, *_ = self._setup_hub(tmp)
            hub.publish_edition("r2", self._base_rules(), expected_version=1)
            events = hub.list_invalidation_events(limit=10)
            self.assertGreaterEqual(len(events), 3)
            self.assertEqual(events[0].version, 2)

    def test_rollback_unknown_target_returns_error_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, hub, *_ = self._setup_hub(tmp)
            res = hub.rollback_edition(target_version=42, expected_version=1)
            self.assertFalse(res.accepted)
            self.assertEqual(res.error_code, "TARGET_VERSION_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
