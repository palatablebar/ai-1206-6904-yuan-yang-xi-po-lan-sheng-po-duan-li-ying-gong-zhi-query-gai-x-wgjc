"""Offline retrieval rewrite hit-rate and substitution-block probe with empty-set safety."""

from __future__ import annotations

import math
from typing import Callable, Dict, Sequence, Tuple

from marine_rope_query.rope_recall_probe.contracts import (
    ProbeBenchmarkReport,
    ProbePrediction,
    ProbeQueryCase,
    QueryProbeMetrics,
)


class RopeRecallProbeService:
    """Evaluate offline query rewrite quality and cryogenic block accuracy safely."""

    @staticmethod
    def _compute_ndcg_at_k(predicted: Tuple[str, ...], relevant: set[str], k: int) -> float:
        if not relevant or k <= 0:
            return 0.0
        dcg = 0.0
        seen: set[str] = set()
        for rank_idx, item in enumerate(predicted[:k], 1):
            norm_item = item.upper()
            if norm_item in relevant and norm_item not in seen:
                seen.add(norm_item)
                dcg += 1.0 / math.log2(rank_idx + 1)
        ideal_hits = min(len(relevant), k)
        idcg = sum(1.0 / math.log2(i + 1) for i in range(1, ideal_hits + 1))
        if idcg <= 0.0:
            return 0.0
        return dcg / idcg

    @staticmethod
    def _compute_mrr(predicted: Tuple[str, ...], relevant: set[str]) -> float:
        if not relevant:
            return 0.0
        for idx, item in enumerate(predicted, 1):
            if item.upper() in relevant:
                return 1.0 / idx
        return 0.0

    def score_single_case(
        self,
        case: ProbeQueryCase,
        pred: ProbePrediction,
        top_k: int = 5,
    ) -> QueryProbeMetrics:
        """Compute per-query Recall@K, MRR, NDCG@K, and block metrics without 0/0 errors."""
        rel_set = {r.upper() for r in case.expected_relevants if r.strip()}
        pred_top = tuple(p.upper() for p in pred.predicted_terms[:top_k] if p.strip())

        empty_positives = len(rel_set) == 0
        hits = len(set(pred_top) & rel_set) if not empty_positives else 0
        zero_hits = (not empty_positives) and (hits == 0)

        if empty_positives:
            recall_k = 0.0
            mrr = 0.0
            ndcg_k = 0.0
        else:
            recall_k = hits / len(rel_set)
            mrr = self._compute_mrr(pred_top, rel_set)
            ndcg_k = self._compute_ndcg_at_k(pred_top, rel_set, top_k)

        exp_blk = {b.upper() for b in case.expected_blocked_targets if b.strip()}
        obs_blk = {b.upper() for b in pred.blocked_terms if b.strip()}

        if not exp_blk and not obs_blk:
            blk_prec = 1.0
            blk_rec = 1.0
        elif not obs_blk:
            blk_prec = 1.0 if not exp_blk else 0.0
            blk_rec = 0.0
        elif not exp_blk:
            blk_prec = 0.0
            blk_rec = 1.0
        else:
            tp = len(exp_blk & obs_blk)
            blk_prec = tp / len(obs_blk)
            blk_rec = tp / len(exp_blk)

        return QueryProbeMetrics(
            query_id=case.query_id,
            recall_at_k=round(recall_k, 6),
            mrr=round(mrr, 6),
            ndcg_at_k=round(ndcg_k, 6),
            block_precision=round(blk_prec, 6),
            block_recall=round(blk_rec, 6),
            ood_match=(case.expected_ood == pred.predicted_ood),
            empty_positives=empty_positives,
            zero_hits=zero_hits,
        )

    def evaluate_predictions(
        self,
        cases: Sequence[ProbeQueryCase],
        predictions: Sequence[ProbePrediction],
        top_k: int = 5,
    ) -> ProbeBenchmarkReport:
        """Aggregate benchmark metrics cleanly across normal, zero-hit, and empty datasets."""
        if not cases:
            return ProbeBenchmarkReport(
                status_code="EMPTY_BENCHMARK",
                top_k=top_k,
                total_queries=0,
                evaluated_positive_queries=0,
                empty_positive_queries=0,
                zero_hit_queries=0,
                macro_recall_at_k=0.0,
                macro_mrr=0.0,
                macro_ndcg_at_k=0.0,
                substitution_block_precision=0.0,
                substitution_block_recall=0.0,
                ood_rejection_accuracy=0.0,
                per_query=(),
            )

        pred_by_id: Dict[str, ProbePrediction] = {p.query_id: p for p in predictions}
        ordered_cases = sorted(cases, key=lambda c: c.query_id)

        per_query: list[QueryProbeMetrics] = []
        pos_metrics: list[QueryProbeMetrics] = []
        empty_pos_count = 0
        zero_hit_count = 0

        for case in ordered_cases:
            pred = pred_by_id.get(
                case.query_id,
                ProbePrediction(
                    query_id=case.query_id,
                    predicted_terms=(),
                    blocked_terms=(),
                    predicted_ood=False,
                ),
            )
            m = self.score_single_case(case, pred, top_k=top_k)
            per_query.append(m)
            if m.empty_positives:
                empty_pos_count += 1
            else:
                pos_metrics.append(m)
                if m.zero_hits:
                    zero_hit_count += 1

        n_pos = len(pos_metrics)
        macro_recall = sum(m.recall_at_k for m in pos_metrics) / n_pos if n_pos else 0.0
        macro_mrr = sum(m.mrr for m in pos_metrics) / n_pos if n_pos else 0.0
        macro_ndcg = sum(m.ndcg_at_k for m in pos_metrics) / n_pos if n_pos else 0.0

        n_all = len(per_query)
        blk_prec = sum(m.block_precision for m in per_query) / n_all if n_all else 0.0
        blk_rec = sum(m.block_recall for m in per_query) / n_all if n_all else 0.0
        ood_acc = sum(1.0 for m in per_query if m.ood_match) / n_all if n_all else 0.0

        if n_pos == 0 or zero_hit_count == n_pos:
            status = "DEGRADED_EMPTY_HITS"
        elif empty_pos_count > 0 or zero_hit_count > 0:
            status = "OK_WITH_EMPTY_BOUNDARIES"
        else:
            status = "OK"

        return ProbeBenchmarkReport(
            status_code=status,
            top_k=top_k,
            total_queries=n_all,
            evaluated_positive_queries=n_pos,
            empty_positive_queries=empty_pos_count,
            zero_hit_queries=zero_hit_count,
            macro_recall_at_k=round(macro_recall, 6),
            macro_mrr=round(macro_mrr, 6),
            macro_ndcg_at_k=round(macro_ndcg, 6),
            substitution_block_precision=round(blk_prec, 6),
            substitution_block_recall=round(blk_rec, 6),
            ood_rejection_accuracy=round(ood_acc, 6),
            per_query=tuple(per_query),
        )

    def evaluate_benchmark(
        self,
        cases: Sequence[ProbeQueryCase],
        runner: Callable[[ProbeQueryCase], ProbePrediction],
        top_k: int = 5,
    ) -> ProbeBenchmarkReport:
        """Execute callback over benchmark queries and compute safe aggregated metrics."""
        preds = [runner(c) for c in cases]
        return self.evaluate_predictions(cases, preds, top_k=top_k)
