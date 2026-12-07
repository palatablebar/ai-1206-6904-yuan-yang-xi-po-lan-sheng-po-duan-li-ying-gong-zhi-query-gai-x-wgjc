"""Overflow-safe shifted LogSumExp/Softmax calibration and Helmholtz OOD energy detector."""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Sequence, Tuple

from marine_rope_query.cryo_sheath_gate.contracts import CryoGateDecision
from marine_rope_query.fiber_alias_tree.contracts import RewriteBranch
from marine_rope_query.mooring_rank_cal.contracts import (
    CalibrationSummary,
    RankedRewriteCandidate,
    RankingOutcome,
)


class MooringRankCalService:
    """Calibrate rewrite logits safely across extreme scales and reject OOD inputs."""

    def __init__(
        self,
        temperature: float = 1.35,
        ood_energy_threshold: float = -1.15,
        ood_min_domain_coverage: float = 0.25,
        extreme_logit_clamp: float = 600.0,
    ) -> None:
        if temperature <= 0.0:
            raise ValueError("temperature must be positive")
        self._temperature = float(temperature)
        self._ood_energy_threshold = float(ood_energy_threshold)
        self._ood_min_domain_coverage = float(ood_min_domain_coverage)
        self._extreme_clamp = float(extreme_logit_clamp)

    def shifted_log_sum_exp(self, logits: Sequence[float]) -> float:
        """Compute LogSumExp(x) = m + log(sum(exp(x_i - m))) without overflow/underflow."""
        if not logits:
            return -math.inf
        clamped = [max(-self._extreme_clamp, min(self._extreme_clamp, float(x))) for x in logits]
        m = max(clamped)
        acc = sum(math.exp(x - m) for x in clamped)
        return m + math.log(acc)

    def shifted_softmax(self, logits: Sequence[float], temperature: float = 1.0) -> Tuple[float, ...]:
        """Compute temperature-scaled Softmax shifted by max(logits / T)."""
        if not logits:
            return ()
        if temperature <= 0.0:
            raise ValueError("temperature must be positive")
        scaled = [
            max(-self._extreme_clamp, min(self._extreme_clamp, float(x) / temperature))
            for x in logits
        ]
        m = max(scaled)
        exps = [math.exp(v - m) for v in scaled]
        denom = sum(exps)
        if denom <= 0.0 or not math.isfinite(denom):
            n = len(logits)
            return tuple(1.0 / n for _ in range(n))
        return tuple(v / denom for v in exps)

    def decimal_reference_log_sum_exp(self, logits: Sequence[float]) -> Decimal:
        """High-precision Decimal reference LogSumExp for parity validation."""
        if not logits:
            return Decimal("-Infinity")
        dec_vals = [Decimal(str(max(-self._extreme_clamp, min(self._extreme_clamp, float(x))))) for x in logits]
        m = max(dec_vals)
        acc = sum((v - m).exp() for v in dec_vals)
        return m + acc.ln()

    def helmholtz_free_energy(self, logits: Sequence[float], temperature: float | None = None) -> float:
        """Compute Helmholtz free energy E(x; T) = -T * LogSumExp(z / T)."""
        if not logits:
            return math.inf
        temp = self._temperature if temperature is None else float(temperature)
        scaled = [float(x) / temp for x in logits]
        return -temp * self.shifted_log_sum_exp(scaled)

    @staticmethod
    def compute_ece(probs: Sequence[float], labels: Sequence[int], num_bins: int = 10) -> float:
        """Compute Expected Calibration Error across uniform [0, 1] confidence bins."""
        if not probs or len(probs) != len(labels):
            return 0.0
        n = len(probs)
        ece = 0.0
        for b in range(num_bins):
            lo = b / num_bins
            hi = (b + 1) / num_bins
            indices = [
                i for i, p in enumerate(probs)
                if (lo <= p < hi) or (b == num_bins - 1 and p == 1.0)
            ]
            if not indices:
                continue
            avg_conf = sum(probs[i] for i in indices) / len(indices)
            avg_acc = sum(labels[i] for i in indices) / len(indices)
            ece += (len(indices) / n) * abs(avg_acc - avg_conf)
        return round(ece, 6)

    def fit_temperature_grid(
        self,
        raw_logits: Sequence[float],
        labels: Sequence[int],
        candidates: Sequence[float] = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 2.5, 3.0),
    ) -> Tuple[float, float, float]:
        """Select optimal scalar temperature minimizing binary NLL and ECE on validation logits."""
        if not raw_logits or len(raw_logits) != len(labels):
            return self._temperature, 0.0, 0.0

        def sigmoid(z: float) -> float:
            if z >= 0:
                ez = math.exp(-min(z, 60.0))
                return 1.0 / (1.0 + ez)
            ez = math.exp(max(z, -60.0))
            return ez / (1.0 + ez)

        base_probs = [sigmoid(z) for z in raw_logits]
        ece_before = self.compute_ece(base_probs, labels)
        best_t = 1.0
        best_loss = math.inf
        best_ece = ece_before

        for t in candidates:
            t_probs = [sigmoid(z / t) for z in raw_logits]
            nll = -sum(
                y * math.log(max(p, 1e-12)) + (1 - y) * math.log(max(1.0 - p, 1e-12))
                for p, y in zip(t_probs, labels)
            ) / len(labels)
            if nll < best_loss:
                best_loss = nll
                best_t = t
                best_ece = self.compute_ece(t_probs, labels)
        return best_t, ece_before, best_ece

    def _branch_to_logit(self, branch: RewriteBranch, domain_coverage: float) -> float:
        # Combine length-normalized graph log-score with domain lexical coverage signal.
        coverage_term = 4.2 * max(0.0, min(1.0, domain_coverage))
        hop_bonus = 0.35 * max(0, len(branch.path) - 1)
        return round(coverage_term + hop_bonus + branch.length_normalized_score * 2.5, 6)

    def score_and_calibrate(
        self,
        cryo_decision: CryoGateDecision,
        domain_token_ratio: float,
        has_numeric_spec: bool = True,
    ) -> RankingOutcome:
        """Rank approved branches via shifted Softmax and reject OOD queries via free energy."""
        branches = cryo_decision.approved_branches
        diagnostics = []

        if domain_token_ratio < self._ood_min_domain_coverage and not has_numeric_spec:
            pseudo_logits = [-2.5, -3.1]
            energy = self.helmholtz_free_energy(pseudo_logits)
            lse = self.shifted_log_sum_exp(pseudo_logits)
            return RankingOutcome(
                accepted=False,
                status_code="OOD_REJECTED",
                candidates=(),
                calibration=CalibrationSummary(
                    temperature=self._temperature,
                    free_energy=round(energy, 6),
                    log_sum_exp=round(lse, 6),
                    ood_rejected=True,
                    ood_reason="LOW_DOMAIN_COVERAGE_AND_NO_SPEC",
                ),
                diagnostics=("OOD_REJECTED",),
            )

        if not branches:
            if cryo_decision.blocked_items:
                return RankingOutcome(
                    accepted=False,
                    status_code="ALL_CANDIDATES_BLOCKED",
                    candidates=(),
                    calibration=CalibrationSummary(
                        temperature=self._temperature,
                        free_energy=0.0,
                        log_sum_exp=-math.inf,
                        ood_rejected=False,
                        ood_reason=None,
                    ),
                    diagnostics=("ALL_CANDIDATES_BLOCKED",),
                )
            pseudo_logits = [-2.0]
            energy = self.helmholtz_free_energy(pseudo_logits)
            return RankingOutcome(
                accepted=False,
                status_code="OOD_REJECTED",
                candidates=(),
                calibration=CalibrationSummary(
                    temperature=self._temperature,
                    free_energy=round(energy, 6),
                    log_sum_exp=round(self.shifted_log_sum_exp(pseudo_logits), 6),
                    ood_rejected=True,
                    ood_reason="EMPTY_CANDIDATE_SPACE",
                ),
                diagnostics=("OOD_REJECTED",),
            )

        logits = [self._branch_to_logit(b, domain_token_ratio) for b in branches]
        lse = self.shifted_log_sum_exp(logits)
        energy = self.helmholtz_free_energy(logits)
        probs = self.shifted_softmax(logits, temperature=self._temperature)

        if energy > self._ood_energy_threshold:
            diagnostics.append("OOD_ENERGY_EXCEEDED")
            return RankingOutcome(
                accepted=False,
                status_code="OOD_REJECTED",
                candidates=(),
                calibration=CalibrationSummary(
                    temperature=self._temperature,
                    free_energy=round(energy, 6),
                    log_sum_exp=round(lse, 6),
                    ood_rejected=True,
                    ood_reason="HELMHOLTZ_ENERGY_ABOVE_THRESHOLD",
                ),
                diagnostics=tuple(diagnostics),
            )

        paired = list(zip(branches, logits, probs))
        paired.sort(key=lambda item: (-item[2], -item[1], item[0].target_term))

        ranked = tuple(
            RankedRewriteCandidate(
                target_term=b.target_term,
                target_fiber=b.target_fiber,
                sheath_code=b.sheath_code,
                path=b.path,
                raw_logit=round(logit, 6),
                calibrated_prob=round(prob, 6),
                estimated_mbl_kn=b.estimated_mbl_kn,
                rank=idx,
            )
            for idx, (b, logit, prob) in enumerate(paired, 1)
        )

        return RankingOutcome(
            accepted=True,
            status_code="REWRITE_OK",
            candidates=ranked,
            calibration=CalibrationSummary(
                temperature=self._temperature,
                free_energy=round(energy, 6),
                log_sum_exp=round(lse, 6),
                ood_rejected=False,
                ood_reason=None,
            ),
            diagnostics=tuple(diagnostics),
        )
