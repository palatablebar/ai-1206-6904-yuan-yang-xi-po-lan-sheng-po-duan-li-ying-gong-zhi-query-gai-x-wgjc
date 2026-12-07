"""Data contracts for cyclic fiber synonym condensation and constrained beam rewriting."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Tuple


@dataclass(frozen=True)
class AliasEdge:
    """Directed synonym or upgrade transition in the mooring fiber lexicon."""

    src: str
    dst: str
    weight: float
    fiber: str
    mbl_factor: float
    elongation_pct: float
    sheath_code: str


@dataclass(frozen=True)
class CondensationGraph:
    """Acyclic SCC condensation graph built from raw fiber alias edges."""

    node_to_rep: Dict[str, str]
    scc_groups: Tuple[Tuple[str, ...], ...]
    detected_cycles: Tuple[Tuple[str, ...], ...]
    dag_edges: Dict[str, Tuple[AliasEdge, ...]]


@dataclass(frozen=True)
class RewriteBranch:
    """Accepted length-normalized rewrite path in the fiber alias tree."""

    path: Tuple[str, ...]
    target_term: str
    target_fiber: str
    sheath_code: str
    estimated_mbl_kn: float | None
    elongation_pct: float
    raw_log_score: float
    length_normalized_score: float


@dataclass(frozen=True)
class BlockedBranch:
    """Rejected substitution candidate blocked due to safety constraints."""

    source_term: str
    candidate_term: str
    candidate_fiber: str
    reason_code: str
    detail: str


@dataclass(frozen=True)
class RewriteTreeResult:
    """Complete rewrite tree and safety block report for a normalized hawser spec."""

    root_term: str
    canonical_rep: str
    config_hash: str
    detected_cycles: Tuple[Tuple[str, ...], ...]
    branches: Tuple[RewriteBranch, ...]
    blocked_branches: Tuple[BlockedBranch, ...]
    cache_hit: bool = False
    diagnostics: Tuple[str, ...] = field(default_factory=tuple)
