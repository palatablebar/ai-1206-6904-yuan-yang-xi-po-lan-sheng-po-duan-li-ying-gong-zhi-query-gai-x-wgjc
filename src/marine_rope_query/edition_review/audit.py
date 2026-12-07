"""Inquiry-order label consistency audit.

Multiple sample rows may describe the same inquiry order (same ``order_id``).
When their labels disagree the ticket is unreliable and is excluded entirely
from the formal metrics; agreeing rows are collapsed into one canonical case so
the order is counted exactly once.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Any, Iterable, Sequence

from marine_rope_query.edition_review.contracts import (
    LabelAudit,
    ExcludedOrder,
    ORDER_LABEL_CONFLICT,
    ReviewSample,
)
from marine_rope_query.rope_recall_probe.contracts import ProbeQueryCase


def coerce_sample(row: Any, source_row: int = 0) -> ReviewSample:
    """Coerce a dict or an existing case/sample object into a :class:`ReviewSample`."""
    if isinstance(row, ReviewSample):
        return row
    if isinstance(row, dict):
        return ReviewSample.from_dict(row, source_row=source_row)
    # Backward compatibility with ProbeQueryCase (and any duck-typed case).
    order_id = str(getattr(row, "order_id", None) or getattr(row, "query_id", ""))
    return ReviewSample(
        order_id=order_id,
        query_id=str(getattr(row, "query_id", order_id)),
        raw_query=str(getattr(row, "raw_query", "")),
        sea_area=str(getattr(row, "sea_area", "NORTH_ATLANTIC")),
        ambient_temp_c=float(getattr(row, "ambient_temp_c", 5.0)),
        query_utc=str(getattr(row, "query_utc", "2026-06-01T12:00:00Z")),
        expected_relevants=tuple(getattr(row, "expected_relevants", ())),
        expected_blocked_targets=tuple(getattr(row, "expected_blocked_targets", ())),
        expected_ood=bool(getattr(row, "expected_ood", False)),
        source_row=source_row,
    )


def audit_label_consistency(samples: Iterable[ReviewSample]) -> LabelAudit:
    """Group rows by inquiry order and drop orders whose sample labels disagree."""
    rows = tuple(samples)
    groups: "OrderedDict[str, list[ReviewSample]]" = OrderedDict()
    for idx, sample in enumerate(rows):
        sample = coerce_sample(sample, idx)
        groups.setdefault(sample.order_id, []).append(sample)

    excluded: list[ExcludedOrder] = []
    canonical: list[ProbeQueryCase] = []

    for order_id in sorted(groups):
        members = groups[order_id]
        signatures = tuple(sorted({s.label_signature() for s in members}))
        if len(signatures) > 1:
            excluded.append(
                ExcludedOrder(
                    order_id=order_id,
                    reason_code=ORDER_LABEL_CONFLICT,
                    sample_count=len(members),
                    query_ids=tuple(s.query_id for s in members),
                    distinct_signatures=signatures,
                    detail=(
                        f"Order {order_id} has {len(members)} sample rows with "
                        f"{len(signatures)} distinct label signatures; excluded from formal metrics."
                    ),
                )
            )
            continue

        # Labels agree: the order is counted once, represented by its earliest row.
        representative = min(members, key=lambda s: (s.source_row, s.query_id))
        canonical.append(
            ProbeQueryCase(
                query_id=order_id,
                raw_query=representative.raw_query,
                sea_area=representative.sea_area,
                ambient_temp_c=representative.ambient_temp_c,
                query_utc=representative.query_utc,
                expected_relevants=representative.expected_relevants,
                expected_blocked_targets=representative.expected_blocked_targets,
                expected_ood=representative.expected_ood,
            )
        )

    canonical.sort(key=lambda c: c.query_id)
    return LabelAudit(
        total_rows=len(rows),
        total_orders=len(groups),
        included_order_count=len(canonical),
        excluded_orders=tuple(excluded),
        canonical_cases=tuple(canonical),
        excluded_order_count=len(excluded),
    )


def load_samples_from_dicts(rows: Sequence[dict[str, Any]]) -> tuple[ReviewSample, ...]:
    """Convenience loader used by CLI/HTTP surfaces."""
    return tuple(ReviewSample.from_dict(row, source_row=idx) for idx, row in enumerate(rows))
