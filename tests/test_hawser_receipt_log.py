"""Unit tests for hawser_receipt_log."""

import json
import tempfile
import unittest
from pathlib import Path

from marine_rope_query.cryo_sheath_gate import CryoGateDecision, SheathBlockItem
from marine_rope_query.fiber_alias_tree import BlockedBranch, RewriteBranch, RewriteTreeResult
from marine_rope_query.hawser_receipt_log import HawserReceiptLogService
from marine_rope_query.mooring_rank_cal import (
    CalibrationSummary,
    RankedRewriteCandidate,
    RankingOutcome,
)
from marine_rope_query.sqlite_wal import SqliteWalStore


class TestHawserReceiptLog(unittest.TestCase):
    def _sample_inputs(self, config_hash: str = "cfg-1"):
        tree = RewriteTreeResult(
            root_term="迪尼玛",
            canonical_rep="DYNEEMA_SK78",
            config_hash=config_hash,
            detected_cycles=(("DYNEEMA_SK78", "大力马", "迪尼玛"),),
            branches=(
                RewriteBranch(("DYNEEMA_SK78", "HMPE"), "HMPE", "HMPE", "SH_UHMWPE_CRYO", 1200.0, 3.8, -0.02, -0.02),
            ),
            blocked_branches=(
                BlockedBranch("HMPE", "POLYPROPYLENE_PP", "POLYPROPYLENE_PP", "MBL_DOWNGRADE_FORBIDDEN", "low mbl"),
            ),
        )
        cryo = CryoGateDecision(
            sea_area="ARCTIC",
            ambient_temp_c=-30.0,
            query_utc="2026-06-01T00:00:00Z",
            polar_regime=True,
            config_hash=config_hash,
            approved_branches=tree.branches,
            blocked_items=(
                SheathBlockItem("PA_OPT", "SH_PA_STD", "CRYO_GLASS_TRANSITION", "below floor", "2026-06-01T00:00:00Z"),
            ),
        )
        ranking = RankingOutcome(
            accepted=True,
            status_code="REWRITE_OK",
            candidates=(
                RankedRewriteCandidate("HMPE", "HMPE", "SH_UHMWPE_CRYO", ("DYNEEMA_SK78", "HMPE"), 3.2, 1.0, 1200.0, 1),
            ),
            calibration=CalibrationSummary(1.35, -3.2, 2.37, False, None),
        )
        return tree, cryo, ranking

    def test_persist_and_verify_receipt_digest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SqliteWalStore(Path(tmp) / "rcpt.sqlite3")
            svc = HawserReceiptLogService(store, config_hash="cfg-1")
            tree, cryo, ranking = self._sample_inputs()
            rec = svc.build_and_persist("Q-1", "120tf 迪尼玛", 1, "1176.798", "64.00", tree, cryo, ranking)
            self.assertTrue(svc.verify_receipt_digest(rec))
            self.assertEqual(len(rec.blocked_substitutions), 2)

    def test_cache_hit_and_invalidation_on_hash_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SqliteWalStore(Path(tmp) / "rcpt.sqlite3")
            svc = HawserReceiptLogService(store, config_hash="cfg-1")
            tree, cryo, ranking = self._sample_inputs("cfg-1")
            rec = svc.build_and_persist("Q-2", "120tf HMPE", 1, "1176.798", "64.00", tree, cryo, ranking)
            cached = svc.get_receipt(rec.receipt_id)
            self.assertIsNotNone(cached)
            self.assertTrue(cached.cache_hit)

            evicted = svc.invalidate_cache("cfg-2")
            self.assertEqual(evicted, 1)
            reloaded = svc.get_receipt(rec.receipt_id)
            self.assertIsNotNone(reloaded)
            self.assertFalse(reloaded.cache_hit)

    def test_atomic_json_export_and_reload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SqliteWalStore(Path(tmp) / "rcpt.sqlite3")
            svc = HawserReceiptLogService(store, config_hash="cfg-1")
            tree, cryo, ranking = self._sample_inputs()
            svc.build_and_persist("Q-3", "120tf HMPE", 1, "1176.798", "64.00", tree, cryo, ranking)
            out_file = Path(tmp) / "exports" / "receipts.json"
            res = svc.export_receipts_json(out_file)
            self.assertTrue(res.exported)
            self.assertEqual(res.receipt_count, 1)
            data = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(data["receipt_count"], 1)
            self.assertEqual(data["receipts"][0]["query_id"], "Q-3")

    def test_export_unwritable_parent_returns_error_without_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SqliteWalStore(Path(tmp) / "rcpt.sqlite3")
            svc = HawserReceiptLogService(store, config_hash="cfg-1")
            blocker_file = Path(tmp) / "not_a_dir"
            blocker_file.write_text("file-blocker", encoding="utf-8")
            res = svc.export_receipts_json(blocker_file / "nested" / "receipts.json")
            self.assertFalse(res.exported)
            self.assertEqual(res.error_code, "EXPORT_IO_ERROR")

    def test_list_blocked_only_filtering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SqliteWalStore(Path(tmp) / "rcpt.sqlite3")
            svc = HawserReceiptLogService(store, config_hash="cfg-1")
            tree, cryo, ranking = self._sample_inputs()
            svc.build_and_persist("Q-BLK", "120tf HMPE", 1, "1176.798", "64.00", tree, cryo, ranking)

            clean_tree = RewriteTreeResult("HMPE", "HMPE", "cfg-1", (), tree.branches, ())
            clean_cryo = CryoGateDecision("NORTH_ATLANTIC", 10.0, "2026-06-01T00:00:00Z", False, "cfg-1", tree.branches, ())
            svc.build_and_persist("Q-CLN", "120tf HMPE", 1, "1176.798", "64.00", clean_tree, clean_cryo, ranking)

            all_recs = svc.list_receipts(blocked_only=False)
            blk_recs = svc.list_receipts(blocked_only=True)
            self.assertEqual(len(all_recs), 2)
            self.assertEqual(len(blk_recs), 1)
            self.assertEqual(blk_recs[0].query_id, "Q-BLK")

    def test_missing_receipt_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SqliteWalStore(Path(tmp) / "rcpt.sqlite3")
            svc = HawserReceiptLogService(store, config_hash="cfg-1")
            self.assertIsNone(svc.get_receipt("rcpt-nonexistent"))


if __name__ == "__main__":
    unittest.main()
