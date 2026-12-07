"""Data contracts for cryogenic sheath embrittlement gating and UTC class certificates."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Tuple

from marine_rope_query.fiber_alias_tree.contracts import RewriteBranch


@dataclass(frozen=True)
class SheathSpec:
    """Thermal and abrasion rating metadata for a mooring rope protective sheath."""

    sheath_code: str
    name: str
    min_operating_temp_c: float
    abrasion_grade: int
    polar_rated: bool


@dataclass(frozen=True)
class ClassCertificate:
    """Classification society certificate bounded by half-open UTC [valid_from, valid_until)."""

    cert_id: str
    society: str
    sheath_code: str
    valid_from_utc: str
    valid_until_utc: str
    min_temp_c: float


@dataclass(frozen=True)
class SheathBlockItem:
    """Detailed block entry explaining why a sheath substitution was rejected."""

    target_term: str
    sheath_code: str
    reason_code: str
    detail: str
    query_utc: str


@dataclass(frozen=True)
class CryoGateDecision:
    """Gate output separating certified safe branches from cryogenic/expired blocks."""

    sea_area: str
    ambient_temp_c: float
    query_utc: str
    polar_regime: bool
    config_hash: str
    approved_branches: Tuple[RewriteBranch, ...]
    blocked_items: Tuple[SheathBlockItem, ...]
    overlap_conflicts: Tuple[str, ...] = field(default_factory=tuple)
    cache_hit: bool = False
