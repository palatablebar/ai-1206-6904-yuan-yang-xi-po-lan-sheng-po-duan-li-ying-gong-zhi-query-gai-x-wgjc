"""Data contracts for offline mooring rewrite recall and block-rate probing."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Tuple


@dataclass(frozen=True)
class ProbeQueryCase:
    """Labeled benchmark sample for offline rewrite and cryogenic block evaluation."""

    query_id: str
    raw_query: str
    sea_area: str
    ambient_temp_c: float
    query_utc: str
    expected_relevants: Tuple[str, ...]
    expected_blocked_targets: Tuple[str, ...]
    expected_ood: bool = False


@dataclass(frozen=True)
class ProbePrediction:
    """Observed system output for a single benchmark query."""

    query_id: str
    predicted_terms: Tuple[str, ...]
    blocked_terms: Tuple[str, ...]
    predicted_ood: bool


@dataclass(frozen=True)
class QueryProbeMetrics:
    """Per-query offline evaluation metrics with explicit empty-set status."""

    query_id: str
    recall_at_k: float
    mrr: float
    ndcg_at_k: float
    block_precision: float
    block_recall: float
    ood_match: bool
    empty_positives: bool
    zero_hits: bool


@dataclass(frozen=True)
class ProbeBenchmarkReport:
    """Aggregated offline recall, ranking, substitution-blocking, and OOD metrics."""

    status_code: str
    top_k: int
    total_queries: int
    evaluated_positive_queries: int
    empty_positive_queries: int
    zero_hit_queries: int
    macro_recall_at_k: float
    macro_mrr: float
    macro_ndcg_at_k: float
    substitution_block_precision: float
    substitution_block_recall: float
    ood_rejection_accuracy: float
    per_query: Tuple[QueryProbeMetrics, ...] = field(default_factory=tuple)
