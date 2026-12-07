"""Audit receipt persistence ledger and atomic temp-file replacement JSON exporter."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Dict, List, Tuple

from marine_rope_query.cryo_sheath_gate.contracts import CryoGateDecision
from marine_rope_query.fiber_alias_tree.contracts import RewriteTreeResult
from marine_rope_query.hawser_receipt_log.contracts import (
    BlockedSubstitutionRecord,
    ExportResult,
    HawserDecisionReceipt,
)
from marine_rope_query.mooring_rank_cal.contracts import RankingOutcome
from marine_rope_query.sqlite_wal import (
    SqliteWalStore,
    atomic_write_json,
    canonical_json_bytes,
    utc_now_iso,
)


class HawserReceiptLogService:
    """Record rewrite trees and cryogenic block decisions into SQLite WAL and atomic JSON."""

    def __init__(self, store: SqliteWalStore, config_hash: str) -> None:
        self._store = store
        self._config_hash = config_hash
        self._receipt_cache: Dict[str, HawserDecisionReceipt] = {}

    @property
    def config_hash(self) -> str:
        return self._config_hash

    def invalidate_cache(self, new_config_hash: str) -> int:
        """Purge cached receipt snapshots when lexicon edition changes."""
        evicted = len(self._receipt_cache)
        self._receipt_cache.clear()
        self._config_hash = new_config_hash
        return evicted

    @staticmethod
    def compute_receipt_digest(payload: Dict[str, object]) -> str:
        """Compute deterministic SHA-256 integrity digest over receipt fields."""
        return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()

    def build_and_persist(
        self,
        query_id: str,
        raw_query: str,
        lexicon_version: int,
        mbl_kn: str | None,
        diameter_mm: str | None,
        rewrite_tree: RewriteTreeResult,
        cryo_decision: CryoGateDecision,
        ranking: RankingOutcome,
    ) -> HawserDecisionReceipt:
        """Assemble, sign, cache, and persist a mooring query decision receipt."""
        receipt_id = f"rcpt-{uuid.uuid4().hex[:12]}"
        created_at = utc_now_iso()

        blocked: List[BlockedSubstitutionRecord] = []
        for b in rewrite_tree.blocked_branches:
            blocked.append(
                BlockedSubstitutionRecord(
                    source_stage="fiber_alias_tree",
                    target_term=b.candidate_term,
                    sheath_or_fiber=b.candidate_fiber,
                    reason_code=b.reason_code,
                    detail=b.detail,
                )
            )
        for c in cryo_decision.blocked_items:
            blocked.append(
                BlockedSubstitutionRecord(
                    source_stage="cryo_sheath_gate",
                    target_term=c.target_term,
                    sheath_or_fiber=c.sheath_code,
                    reason_code=c.reason_code,
                    detail=c.detail,
                )
            )

        approved_dicts = tuple(
            {
                "rank": cand.rank,
                "target_term": cand.target_term,
                "target_fiber": cand.target_fiber,
                "sheath_code": cand.sheath_code,
                "path": list(cand.path),
                "raw_logit": cand.raw_logit,
                "calibrated_prob": cand.calibrated_prob,
                "estimated_mbl_kn": cand.estimated_mbl_kn,
            }
            for cand in ranking.candidates
        )

        unsigned_payload = {
            "receipt_id": receipt_id,
            "query_id": query_id,
            "raw_query": raw_query,
            "lexicon_version": lexicon_version,
            "config_hash": self._config_hash,
            "status_code": ranking.status_code,
            "mbl_kn": mbl_kn,
            "diameter_mm": diameter_mm,
            "sea_area": cryo_decision.sea_area,
            "ambient_temp_c": cryo_decision.ambient_temp_c,
            "query_utc": cryo_decision.query_utc,
            "approved_candidates": list(approved_dicts),
            "blocked_substitutions": [asdict(item) for item in blocked],
            "free_energy": ranking.calibration.free_energy,
            "created_at": created_at,
        }
        digest = self.compute_receipt_digest(unsigned_payload)
        receipt = HawserDecisionReceipt(
            receipt_id=receipt_id,
            query_id=query_id,
            raw_query=raw_query,
            lexicon_version=lexicon_version,
            config_hash=self._config_hash,
            status_code=ranking.status_code,
            mbl_kn=mbl_kn,
            diameter_mm=diameter_mm,
            sea_area=cryo_decision.sea_area,
            ambient_temp_c=cryo_decision.ambient_temp_c,
            query_utc=cryo_decision.query_utc,
            approved_candidates=approved_dicts,
            blocked_substitutions=tuple(blocked),
            free_energy=ranking.calibration.free_energy,
            digest_sha256=digest,
            created_at=created_at,
            cache_hit=False,
        )

        serialized = json.dumps({**unsigned_payload, "digest_sha256": digest}, ensure_ascii=False)
        with self._store.immediate_tx() as conn:
            conn.execute(
                """
                INSERT INTO hawser_receipts (
                    receipt_id, query_id, raw_query, lexicon_version, config_hash,
                    status, blocked_count, receipt_json, digest_sha256, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    receipt.receipt_id,
                    receipt.query_id,
                    receipt.raw_query,
                    receipt.lexicon_version,
                    receipt.config_hash,
                    receipt.status_code,
                    len(receipt.blocked_substitutions),
                    serialized,
                    receipt.digest_sha256,
                    receipt.created_at,
                ),
            )
        self._receipt_cache[receipt.receipt_id] = receipt
        return receipt

    def _row_to_receipt(self, data: Dict[str, object], cache_hit: bool) -> HawserDecisionReceipt:
        blocked = tuple(
            BlockedSubstitutionRecord(**item)
            for item in data.get("blocked_substitutions", ())  # type: ignore[arg-type]
        )
        return HawserDecisionReceipt(
            receipt_id=str(data["receipt_id"]),
            query_id=str(data["query_id"]),
            raw_query=str(data["raw_query"]),
            lexicon_version=int(data["lexicon_version"]),  # type: ignore[arg-type]
            config_hash=str(data["config_hash"]),
            status_code=str(data["status_code"]),
            mbl_kn=data.get("mbl_kn"),  # type: ignore[arg-type]
            diameter_mm=data.get("diameter_mm"),  # type: ignore[arg-type]
            sea_area=str(data["sea_area"]),
            ambient_temp_c=float(data["ambient_temp_c"]),  # type: ignore[arg-type]
            query_utc=str(data["query_utc"]),
            approved_candidates=tuple(data.get("approved_candidates", ())),  # type: ignore[arg-type]
            blocked_substitutions=blocked,
            free_energy=float(data["free_energy"]),  # type: ignore[arg-type]
            digest_sha256=str(data["digest_sha256"]),
            created_at=str(data["created_at"]),
            cache_hit=cache_hit,
        )

    def get_receipt(self, receipt_id: str) -> HawserDecisionReceipt | None:
        """Fetch receipt from cache if config_hash matches, else query SQLite WAL."""
        cached = self._receipt_cache.get(receipt_id)
        if cached is not None and cached.config_hash == self._config_hash:
            return HawserDecisionReceipt(
                receipt_id=cached.receipt_id,
                query_id=cached.query_id,
                raw_query=cached.raw_query,
                lexicon_version=cached.lexicon_version,
                config_hash=cached.config_hash,
                status_code=cached.status_code,
                mbl_kn=cached.mbl_kn,
                diameter_mm=cached.diameter_mm,
                sea_area=cached.sea_area,
                ambient_temp_c=cached.ambient_temp_c,
                query_utc=cached.query_utc,
                approved_candidates=cached.approved_candidates,
                blocked_substitutions=cached.blocked_substitutions,
                free_energy=cached.free_energy,
                digest_sha256=cached.digest_sha256,
                created_at=cached.created_at,
                cache_hit=True,
            )
        with self._store.read_session() as conn:
            row = conn.execute(
                "SELECT receipt_json FROM hawser_receipts WHERE receipt_id = ?",
                (receipt_id,),
            ).fetchone()
        if row is None:
            return None
        loaded = json.loads(row["receipt_json"])
        rec = self._row_to_receipt(loaded, cache_hit=False)
        if rec.config_hash == self._config_hash:
            self._receipt_cache[rec.receipt_id] = rec
        return rec

    def list_receipts(self, blocked_only: bool = False, limit: int = 50) -> Tuple[HawserDecisionReceipt, ...]:
        """List recent audit receipts, optionally filtered to blocked substitutions."""
        sql = "SELECT receipt_json FROM hawser_receipts"
        params: List[object] = []
        if blocked_only:
            sql += " WHERE blocked_count > 0"
        sql += " ORDER BY rowid DESC LIMIT ?"
        params.append(max(1, limit))
        with self._store.read_session() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return tuple(self._row_to_receipt(json.loads(r["receipt_json"]), cache_hit=False) for r in rows)

    def verify_receipt_digest(self, receipt: HawserDecisionReceipt) -> bool:
        """Recompute SHA-256 digest and confirm integrity against stored digest."""
        unsigned = {
            "receipt_id": receipt.receipt_id,
            "query_id": receipt.query_id,
            "raw_query": receipt.raw_query,
            "lexicon_version": receipt.lexicon_version,
            "config_hash": receipt.config_hash,
            "status_code": receipt.status_code,
            "mbl_kn": receipt.mbl_kn,
            "diameter_mm": receipt.diameter_mm,
            "sea_area": receipt.sea_area,
            "ambient_temp_c": receipt.ambient_temp_c,
            "query_utc": receipt.query_utc,
            "approved_candidates": list(receipt.approved_candidates),
            "blocked_substitutions": [asdict(item) for item in receipt.blocked_substitutions],
            "free_energy": receipt.free_energy,
            "created_at": receipt.created_at,
        }
        return self.compute_receipt_digest(unsigned) == receipt.digest_sha256

    def export_receipts_json(self, output_path: str | Path, blocked_only: bool = False) -> ExportResult:
        """Atomically export audit receipts to JSON via temporary file replacement."""
        receipts = self.list_receipts(blocked_only=blocked_only, limit=500)
        payload = {
            "schema_version": "1.0",
            "active_config_hash": self._config_hash,
            "exported_at": utc_now_iso(),
            "receipt_count": len(receipts),
            "receipts": [asdict(r) for r in receipts],
        }
        try:
            digest = atomic_write_json(output_path, payload)
        except OSError as exc:
            return ExportResult(
                exported=False,
                output_path=str(output_path),
                receipt_count=len(receipts),
                digest_sha256=None,
                error_code="EXPORT_IO_ERROR",
                error_detail=str(exc),
            )
        return ExportResult(
            exported=True,
            output_path=str(output_path),
            receipt_count=len(receipts),
            digest_sha256=digest,
        )
