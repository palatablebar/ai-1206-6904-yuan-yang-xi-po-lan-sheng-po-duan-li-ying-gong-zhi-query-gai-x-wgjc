"""Lexicon edition versioning, BEGIN IMMEDIATE optimistic locking, and invalidation broadcast."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, Iterable, List, Tuple

from marine_rope_query.cryo_sheath_gate.contracts import ClassCertificate, SheathSpec
from marine_rope_query.cryo_sheath_gate.service import CryoSheathGateService
from marine_rope_query.fiber_alias_tree.contracts import AliasEdge
from marine_rope_query.fiber_alias_tree.service import FiberAliasTreeService
from marine_rope_query.hawser_receipt_log.service import HawserReceiptLogService
from marine_rope_query.rope_lexicon_hub.contracts import (
    EditionRecord,
    InvalidationBroadcast,
    LexiconActiveState,
    PublishResult,
)
from marine_rope_query.sqlite_wal import (
    OptimisticLockError,
    SqliteWalStore,
    compute_config_hash,
    utc_now_iso,
)


class RopeLexiconHubService:
    """Manage mooring sheath/fiber lexicon editions and broadcast cache invalidation."""

    STATE_KEY = "PRIMARY_LEXICON"

    def __init__(
        self,
        store: SqliteWalStore,
        fiber_service: FiberAliasTreeService | None = None,
        cryo_service: CryoSheathGateService | None = None,
        receipt_service: HawserReceiptLogService | None = None,
    ) -> None:
        self._store = store
        self._fiber_service = fiber_service
        self._cryo_service = cryo_service
        self._receipt_service = receipt_service

    def bind_downstream(
        self,
        fiber_service: FiberAliasTreeService,
        cryo_service: CryoSheathGateService,
        receipt_service: HawserReceiptLogService,
    ) -> None:
        """Bind downstream stateful services for edition invalidation broadcasts."""
        self._fiber_service = fiber_service
        self._cryo_service = cryo_service
        self._receipt_service = receipt_service

    @staticmethod
    def _extract_alias_edges(rules_payload: Dict[str, Any]) -> Tuple[AliasEdge, ...]:
        raw_edges = rules_payload.get("alias_edges", [])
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
            for e in raw_edges
        )

    @staticmethod
    def _extract_sheath_policy(
        rules_payload: Dict[str, Any],
    ) -> Tuple[Dict[str, SheathSpec], Tuple[ClassCertificate, ...]]:
        raw_sheaths = rules_payload.get("sheath_catalog", {})
        sheaths: Dict[str, SheathSpec] = {}
        for code, spec in raw_sheaths.items():
            sheaths[code] = SheathSpec(
                sheath_code=str(code),
                name=str(spec["name"]),
                min_operating_temp_c=float(spec["min_operating_temp_c"]),
                abrasion_grade=int(spec["abrasion_grade"]),
                polar_rated=bool(spec["polar_rated"]),
            )
        raw_certs = rules_payload.get("class_certificates", [])
        certs = tuple(
            ClassCertificate(
                cert_id=str(c["cert_id"]),
                society=str(c["society"]),
                sheath_code=str(c["sheath_code"]),
                valid_from_utc=str(c["valid_from"]),
                valid_until_utc=str(c["valid_until"]),
                min_temp_c=float(c["min_temp_c"]),
            )
            for c in raw_certs
        )
        return sheaths, certs

    def _broadcast_invalidation(
        self,
        version: int,
        config_hash: str,
        rules_payload: Dict[str, Any],
    ) -> Tuple[InvalidationBroadcast, ...]:
        now = utc_now_iso()
        events: List[InvalidationBroadcast] = []

        if self._fiber_service is not None:
            edges = self._extract_alias_edges(rules_payload)
            evicted = (
                self._fiber_service.reload_lexicon(edges, config_hash)
                if edges
                else self._fiber_service.invalidate_cache(config_hash)
            )
            events.append(
                InvalidationBroadcast(
                    version=version,
                    config_hash=config_hash,
                    target_module="fiber_alias_tree",
                    evicted_entries=evicted,
                    acknowledged_at=now,
                )
            )

        if self._cryo_service is not None:
            sheaths, certs = self._extract_sheath_policy(rules_payload)
            evicted = (
                self._cryo_service.reload_policy(sheaths, certs, config_hash)
                if sheaths or certs
                else self._cryo_service.invalidate_cache(config_hash)
            )
            events.append(
                InvalidationBroadcast(
                    version=version,
                    config_hash=config_hash,
                    target_module="cryo_sheath_gate",
                    evicted_entries=evicted,
                    acknowledged_at=now,
                )
            )

        if self._receipt_service is not None:
            evicted = self._receipt_service.invalidate_cache(config_hash)
            events.append(
                InvalidationBroadcast(
                    version=version,
                    config_hash=config_hash,
                    target_module="hawser_receipt_log",
                    evicted_entries=evicted,
                    acknowledged_at=now,
                )
            )

        with self._store.immediate_tx() as conn:
            for ev in events:
                conn.execute(
                    """
                    INSERT INTO invalidation_events (version, config_hash, target_module, acknowledged_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (ev.version, ev.config_hash, ev.target_module, ev.acknowledged_at),
                )
        return tuple(events)

    def bootstrap_if_empty(
        self,
        edition_label: str,
        rules_payload: Dict[str, Any],
    ) -> EditionRecord:
        """Initialize edition version 1 if no lexicon state exists in SQLite WAL."""
        now = utc_now_iso()
        with self._store.immediate_tx() as conn:
            row = conn.execute(
                "SELECT active_version FROM lexicon_state WHERE state_key = ?",
                (self.STATE_KEY,),
            ).fetchone()
            if row is not None:
                active_ver = int(row["active_version"])
                ed_row = conn.execute(
                    "SELECT * FROM lexicon_editions WHERE version = ?",
                    (active_ver,),
                ).fetchone()
                return EditionRecord(
                    version=int(ed_row["version"]),
                    edition_label=str(ed_row["edition_label"]),
                    config_hash=str(ed_row["config_hash"]),
                    rules_payload=json.loads(ed_row["rules_json"]),
                    status=str(ed_row["status"]),
                    parent_version=ed_row["parent_version"],
                    created_at=str(ed_row["created_at"]),
                    note=str(ed_row["note"]),
                )

            version = 1
            cfg_hash = compute_config_hash(rules_payload, version)
            rules_json = json.dumps(rules_payload, ensure_ascii=False, sort_keys=True)
            conn.execute(
                """
                INSERT INTO lexicon_editions (
                    version, edition_label, config_hash, rules_json, status, parent_version, created_at, note
                ) VALUES (?, ?, ?, ?, 'ACTIVE', NULL, ?, 'bootstrap')
                """,
                (version, edition_label, cfg_hash, rules_json, now),
            )
            conn.execute(
                """
                INSERT INTO lexicon_state (state_key, active_version, active_config_hash, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (self.STATE_KEY, version, cfg_hash, now),
            )
            return EditionRecord(
                version=version,
                edition_label=edition_label,
                config_hash=cfg_hash,
                rules_payload=rules_payload,
                status="ACTIVE",
                parent_version=None,
                created_at=now,
                note="bootstrap",
            )

    def get_active_state(self) -> LexiconActiveState:
        """Read current active version and config_hash from SQLite WAL."""
        with self._store.read_session() as conn:
            row = conn.execute(
                """
                SELECT s.active_version, s.active_config_hash, s.updated_at, e.edition_label
                FROM lexicon_state s
                JOIN lexicon_editions e ON e.version = s.active_version
                WHERE s.state_key = ?
                """,
                (self.STATE_KEY,),
            ).fetchone()
        if row is None:
            raise RuntimeError("Lexicon store has not been bootstrapped")
        return LexiconActiveState(
            active_version=int(row["active_version"]),
            active_config_hash=str(row["active_config_hash"]),
            edition_label=str(row["edition_label"]),
            updated_at=str(row["updated_at"]),
        )

    def get_active_edition(self) -> EditionRecord:
        """Return full EditionRecord for the currently active version."""
        with self._store.read_session() as conn:
            row = conn.execute(
                """
                SELECT e.*
                FROM lexicon_state s
                JOIN lexicon_editions e ON e.version = s.active_version
                WHERE s.state_key = ?
                """,
                (self.STATE_KEY,),
            ).fetchone()
        if row is None:
            raise RuntimeError("Lexicon store has not been bootstrapped")
        return self._edition_row_to_record(row)

    def get_edition(self, version: int) -> EditionRecord:
        """Return the persisted EditionRecord for an arbitrary monotonic version."""
        with self._store.read_session() as conn:
            row = conn.execute(
                "SELECT * FROM lexicon_editions WHERE version = ?",
                (int(version),),
            ).fetchone()
        if row is None:
            raise KeyError(f"Edition version {version} does not exist")
        return self._edition_row_to_record(row)

    @staticmethod
    def _edition_row_to_record(row: sqlite3.Row) -> EditionRecord:
        return EditionRecord(
            version=int(row["version"]),
            edition_label=str(row["edition_label"]),
            config_hash=str(row["config_hash"]),
            rules_payload=json.loads(row["rules_json"]),
            status=str(row["status"]),
            parent_version=row["parent_version"],
            created_at=str(row["created_at"]),
            note=str(row["note"]),
        )

    def list_editions(self) -> Tuple[EditionRecord, ...]:
        """List all persisted lexicon editions in descending version order."""
        with self._store.read_session() as conn:
            rows = conn.execute("SELECT * FROM lexicon_editions ORDER BY version DESC").fetchall()
        return tuple(
            EditionRecord(
                version=int(r["version"]),
                edition_label=str(r["edition_label"]),
                config_hash=str(r["config_hash"]),
                rules_payload=json.loads(r["rules_json"]),
                status=str(r["status"]),
                parent_version=r["parent_version"],
                created_at=str(r["created_at"]),
                note=str(r["note"]),
            )
            for r in rows
        )

    def list_invalidation_events(self, limit: int = 30) -> Tuple[InvalidationBroadcast, ...]:
        """Return recent cache invalidation audit records."""
        with self._store.read_session() as conn:
            rows = conn.execute(
                "SELECT * FROM invalidation_events ORDER BY event_id DESC LIMIT ?",
                (max(1, limit),),
            ).fetchall()
        return tuple(
            InvalidationBroadcast(
                version=int(r["version"]),
                config_hash=str(r["config_hash"]),
                target_module=str(r["target_module"]),
                evicted_entries=0,
                acknowledged_at=str(r["acknowledged_at"]),
            )
            for r in rows
        )

    def publish_edition(
        self,
        edition_label: str,
        rules_payload: Dict[str, Any],
        expected_version: int,
        note: str = "",
        raise_on_conflict: bool = False,
    ) -> PublishResult:
        """Atomically publish a new lexicon edition guarded by BEGIN IMMEDIATE optimistic lock."""
        now = utc_now_iso()
        try:
            with self._store.immediate_tx() as conn:
                state_row = conn.execute(
                    "SELECT active_version, active_config_hash FROM lexicon_state WHERE state_key = ?",
                    (self.STATE_KEY,),
                ).fetchone()
                if state_row is None:
                    raise RuntimeError("Lexicon store has not been bootstrapped")
                current_version = int(state_row["active_version"])
                if expected_version != current_version:
                    raise OptimisticLockError(expected_version, current_version)

                max_row = conn.execute("SELECT MAX(version) AS max_v FROM lexicon_editions").fetchone()
                new_version = int(max_row["max_v"]) + 1 if max_row and max_row["max_v"] is not None else 1
                new_hash = compute_config_hash(rules_payload, new_version)
                rules_json = json.dumps(rules_payload, ensure_ascii=False, sort_keys=True)

                conn.execute(
                    "UPDATE lexicon_editions SET status = 'SUPERSEDED' WHERE version = ?",
                    (current_version,),
                )
                conn.execute(
                    """
                    INSERT INTO lexicon_editions (
                        version, edition_label, config_hash, rules_json, status, parent_version, created_at, note
                    ) VALUES (?, ?, ?, ?, 'ACTIVE', ?, ?, ?)
                    """,
                    (new_version, edition_label, new_hash, rules_json, current_version, now, note),
                )
                conn.execute(
                    """
                    UPDATE lexicon_state
                    SET active_version = ?, active_config_hash = ?, updated_at = ?
                    WHERE state_key = ?
                    """,
                    (new_version, new_hash, now, self.STATE_KEY),
                )
        except OptimisticLockError as exc:
            if raise_on_conflict:
                raise
            active = self.get_active_state()
            return PublishResult(
                accepted=False,
                operation="publish",
                active_version=active.active_version,
                active_config_hash=active.active_config_hash,
                broadcasts=(),
                error_code=exc.reason_code,
                error_detail=str(exc),
            )

        broadcasts = self._broadcast_invalidation(new_version, new_hash, rules_payload)
        return PublishResult(
            accepted=True,
            operation="publish",
            active_version=new_version,
            active_config_hash=new_hash,
            broadcasts=broadcasts,
        )

    def rollback_edition(
        self,
        target_version: int,
        expected_version: int,
        note: str = "rollback",
        raise_on_conflict: bool = False,
    ) -> PublishResult:
        """Roll back rules to an earlier edition under a new monotonic version and config_hash."""
        now = utc_now_iso()
        try:
            with self._store.immediate_tx() as conn:
                state_row = conn.execute(
                    "SELECT active_version FROM lexicon_state WHERE state_key = ?",
                    (self.STATE_KEY,),
                ).fetchone()
                if state_row is None:
                    raise RuntimeError("Lexicon store has not been bootstrapped")
                current_version = int(state_row["active_version"])
                if expected_version != current_version:
                    raise OptimisticLockError(expected_version, current_version)

                target_row = conn.execute(
                    "SELECT edition_label, rules_json FROM lexicon_editions WHERE version = ?",
                    (target_version,),
                ).fetchone()
                if target_row is None:
                    active = self.get_active_state()
                    return PublishResult(
                        accepted=False,
                        operation="rollback",
                        active_version=active.active_version,
                        active_config_hash=active.active_config_hash,
                        broadcasts=(),
                        error_code="TARGET_VERSION_NOT_FOUND",
                        error_detail=f"Edition version {target_version} does not exist",
                    )

                rules_payload = json.loads(target_row["rules_json"])
                max_row = conn.execute("SELECT MAX(version) AS max_v FROM lexicon_editions").fetchone()
                new_version = int(max_row["max_v"]) + 1
                new_hash = compute_config_hash(rules_payload, new_version)
                label = f"{target_row['edition_label']}-rb{target_version}"

                conn.execute(
                    "UPDATE lexicon_editions SET status = 'ROLLED_BACK' WHERE version = ?",
                    (current_version,),
                )
                conn.execute(
                    """
                    INSERT INTO lexicon_editions (
                        version, edition_label, config_hash, rules_json, status, parent_version, created_at, note
                    ) VALUES (?, ?, ?, ?, 'ACTIVE', ?, ?, ?)
                    """,
                    (new_version, label, new_hash, target_row["rules_json"], target_version, now, note),
                )
                conn.execute(
                    """
                    UPDATE lexicon_state
                    SET active_version = ?, active_config_hash = ?, updated_at = ?
                    WHERE state_key = ?
                    """,
                    (new_version, new_hash, now, self.STATE_KEY),
                )
        except OptimisticLockError as exc:
            if raise_on_conflict:
                raise
            active = self.get_active_state()
            return PublishResult(
                accepted=False,
                operation="rollback",
                active_version=active.active_version,
                active_config_hash=active.active_config_hash,
                broadcasts=(),
                error_code=exc.reason_code,
                error_detail=str(exc),
            )

        broadcasts = self._broadcast_invalidation(new_version, new_hash, rules_payload)
        return PublishResult(
            accepted=True,
            operation="rollback",
            active_version=new_version,
            active_config_hash=new_hash,
            broadcasts=broadcasts,
        )
