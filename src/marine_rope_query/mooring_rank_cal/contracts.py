"""Data contracts for shifted LogSumExp calibration and Helmholtz OOD rejection."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Tuple


@dataclass(frozen=True)
class RankedRewriteCandidate:
    """Calibrated candidate rewrite branch with probability and raw logit."""

    target_term: str
    target_fiber: str
    sheath_code: str
    path: Tuple[str, ...]
    raw_logit: float
    calibrated_prob: float
    estimated_mbl_kn: float | None
    rank: int


@dataclass(frozen=True)
class CalibrationSummary:
    """Calibration diagnostics including ECE and shifted free energy."""

    temperature: float
    free_energy: float
    log_sum_exp: float
    ood_rejected: bool
    ood_reason: str | None
    ece_before: float | None = None
    ece_after: float | None = None


@dataclass(frozen=True)
class RankingOutcome:
    """Final ranked candidates or OOD rejection decision."""

    accepted: bool
    status_code: str
    candidates: Tuple[RankedRewriteCandidate, ...]
    calibration: CalibrationSummary
    diagnostics: Tuple[str, ...] = field(default_factory=tuple)
