"""Data contracts for abrasion sheath lexicon edition publishing and cache invalidation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Tuple


@dataclass(frozen=True)
class EditionRecord:
    """Persisted lexicon and sheath rule snapshot in SQLite WAL."""

    version: int
    edition_label: str
    config_hash: str
    rules_payload: Dict[str, Any]
    status: str
    parent_version: int | None
    created_at: str
    note: str = ""


@dataclass(frozen=True)
class InvalidationBroadcast:
    """Record of downstream module cache invalidation triggered by edition change."""

    version: int
    config_hash: str
    target_module: str
    evicted_entries: int
    acknowledged_at: str


@dataclass(frozen=True)
class LexiconActiveState:
    """Currently active lexicon version and config hash."""

    active_version: int
    active_config_hash: str
    edition_label: str
    updated_at: str


@dataclass(frozen=True)
class PublishResult:
    """Outcome of a lexicon publish or rollback operation."""

    accepted: bool
    operation: str
    active_version: int
    active_config_hash: str
    broadcasts: Tuple[InvalidationBroadcast, ...]
    error_code: str | None = None
    error_detail: str | None = None
