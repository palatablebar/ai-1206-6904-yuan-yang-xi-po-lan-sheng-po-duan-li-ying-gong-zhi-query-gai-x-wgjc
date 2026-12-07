"""Command-line interface for marine_rope_query."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Sequence

from marine_rope_query.engine import MarineRopeQueryEngine, default_project_root
from marine_rope_query.edition_review.contracts import HandoverReviewRequest
from marine_rope_query.edition_review.audit import load_samples_from_dicts
from marine_rope_query.rope_recall_probe.contracts import ProbeQueryCase
from marine_rope_query.sqlite_wal import atomic_write_json
from marine_rope_query.web_handler import create_http_server


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def run_demo_command(engine: MarineRopeQueryEngine, root: Path) -> Dict[str, Any]:
    """Run clean mooring query samples and summarize rewrite trees."""
    samples = _load_json(root / "sample_data" / "clean_mooring_queries.json")
    results: List[Dict[str, Any]] = []
    for item in samples:
        res = engine.process_query(
            raw_query=item["query"],
            query_id=item["query_id"],
            sea_area=item.get("sea_area", "NORTH_ATLANTIC"),
            ambient_temp_c=item.get("ambient_temp_c", 5.0),
            query_utc=item.get("query_utc", "2026-06-01T12:00:00Z"),
        )
        results.append(res)
    return {
        "mode": "demo",
        "lexicon_state": asdict(engine.get_lexicon_state()),
        "processed_count": len(results),
        "results": results,
    }


def run_degraded_command(engine: MarineRopeQueryEngine, root: Path) -> Dict[str, Any]:
    """Run dirty inputs, cryogenic blocks, boundary UTC certs, OOD, and stale lock rejection."""
    dirty_samples = _load_json(root / "sample_data" / "degraded_dirty_queries.json")
    query_outcomes: List[Dict[str, Any]] = []
    for item in dirty_samples:
        res = engine.process_query(
            raw_query=item["query"],
            query_id=item["query_id"],
            sea_area=item.get("sea_area", "ARCTIC"),
            ambient_temp_c=item.get("ambient_temp_c", -30.0),
            query_utc=item.get("query_utc", "2026-06-01T00:00:00Z"),
        )
        query_outcomes.append(res)

    state_before = engine.get_lexicon_state()
    # Demonstrate optimistic lock rejection with stale version=0.
    stale_publish = engine.publish_lexicon(
        edition_label="stale-attempt",
        rules_payload={},
        expected_version=0,
        note="degraded stale lock verification",
    )

    with tempfile.TemporaryDirectory() as tmp_dir:
        export_res = engine.export_receipts(Path(tmp_dir) / "degraded_receipts.json", blocked_only=True)

    return {
        "mode": "degraded",
        "lexicon_state": asdict(state_before),
        "dirty_query_count": len(query_outcomes),
        "query_outcomes": query_outcomes,
        "stale_publish_attempt": asdict(stale_publish),
        "blocked_export": asdict(export_res),
    }


def run_probe_command(engine: MarineRopeQueryEngine, root: Path, top_k: int) -> Dict[str, Any]:
    """Run offline benchmark evaluation from sample_data/probe_benchmark_cases.json."""
    raw_cases = _load_json(root / "sample_data" / "probe_benchmark_cases.json")
    cases = [
        ProbeQueryCase(
            query_id=str(c["query_id"]),
            raw_query=str(c["raw_query"]),
            sea_area=str(c.get("sea_area", "NORTH_ATLANTIC")),
            ambient_temp_c=float(c.get("ambient_temp_c", 5.0)),
            query_utc=str(c.get("query_utc", "2026-06-01T12:00:00Z")),
            expected_relevants=tuple(c.get("expected_relevants", [])),
            expected_blocked_targets=tuple(c.get("expected_blocked_targets", [])),
            expected_ood=bool(c.get("expected_ood", False)),
        )
        for c in raw_cases
    ]
    report = engine.evaluate_probe(cases, top_k=top_k)
    return asdict(report)


def run_review_command(engine: MarineRopeQueryEngine, args: argparse.Namespace) -> Dict[str, Any]:
    """Build and run the shift-handover edition review report.

    The review pins one dictionary snapshot per evaluation block, audits
    per-inquiry label consistency, and decides the delivered edition from the
    measured new-rule impact and the remaining handover time.
    """
    cases_path = Path(args.cases_file)
    if not cases_path.is_absolute():
        cases_path = default_project_root() / cases_path
    raw_rows = _load_json(cases_path)
    samples = load_samples_from_dicts(raw_rows if isinstance(raw_rows, list) else raw_rows.get("cases", []))

    candidate_rules = None
    if args.candidate_rules_file:
        rules_path = Path(args.candidate_rules_file)
        if not rules_path.is_absolute():
            rules_path = default_project_root() / rules_path
        candidate_rules = _load_json(rules_path)

    request = HandoverReviewRequest(
        samples=samples,
        deadline_utc=args.deadline,
        time_budget_seconds=args.time_budget_seconds,
        now_utc=args.now,
        baseline_version=args.baseline_version,
        candidate_version=args.candidate_version,
        candidate_rules=candidate_rules,
        candidate_label=args.candidate_label,
        top_k=args.top_k,
        degradation_tolerance=args.recall_tolerance,
        major_degradation_threshold=args.major_degradation_threshold,
        estimated_candidate_rerun_seconds=args.estimated_rerun_seconds,
        seconds_per_order=args.seconds_per_order,
        safety_margin_seconds=args.safety_margin_seconds,
        impact_screen_max_orders=args.screen_max_orders,
        report_id=args.report_id,
        output_path=args.output,
    )
    report = engine.run_edition_review(request)
    payload = report.to_json_dict()
    if args.output:
        atomic_write_json(args.output, payload)
        payload["_report_file"] = str(Path(args.output))
    return payload


def build_parser() -> argparse.ArgumentParser:
    """Create structured CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="marine-rope-query",
        description="Ocean mooring hawser breakload query rewrite and sheath lexicon engine",
    )
    parser.add_argument("--db-path", default=None, help="SQLite WAL database path")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Run clean maritime mooring query rewrite demonstration")
    sub.add_parser("degraded", help="Run dirty-input, cryo-block, OOD, and lock-conflict demonstration")

    p_rewrite = sub.add_parser("rewrite", help="Rewrite a single mooring hawser query")
    p_rewrite.add_argument("--query", required=True, help="Raw hawser search query")
    p_rewrite.add_argument("--sea-area", default="NORTH_ATLANTIC", help="Sea area code")
    p_rewrite.add_argument("--temp-c", type=float, default=5.0, help="Ambient temperature in Celsius")
    p_rewrite.add_argument("--utc", default="2026-06-01T12:00:00Z", help="Evaluation UTC timestamp")

    p_pub = sub.add_parser("publish", help="Publish a new lexicon edition")
    p_pub.add_argument("--label", required=True, help="Edition label")
    p_pub.add_argument("--expected-version", type=int, required=True, help="Optimistic lock version")
    p_pub.add_argument("--rules-file", required=True, help="Path to JSON rules payload")
    p_pub.add_argument("--note", default="", help="Optional publish note")

    p_rb = sub.add_parser("rollback", help="Roll back lexicon to target version")
    p_rb.add_argument("--target-version", type=int, required=True, help="Target version to restore")
    p_rb.add_argument("--expected-version", type=int, required=True, help="Current optimistic lock version")
    p_rb.add_argument("--note", default="rollback", help="Optional rollback note")

    p_probe = sub.add_parser("probe", help="Run offline recall and block-rate probe")
    p_probe.add_argument("--top-k", type=int, default=5, help="Cutoff K for Recall and NDCG")

    p_review = sub.add_parser(
        "review",
        aliases=["review-report", "handover-review"],
        help="Generate the deadline-bounded edition-change review report (换版复核报告)",
    )
    p_review.add_argument(
        "--cases-file",
        default="sample_data/edition_review_cases.json",
        help="JSON rows with order_id/grouped inquiry labels (default: edition_review_cases.json)",
    )
    p_review.add_argument("--output", default=None, help="Optional atomic JSON report output path")
    p_review.add_argument("--deadline", default=None, help="Handover deadline ISO-8601 UTC (交班时限)")
    p_review.add_argument(
        "--time-budget-seconds",
        type=float,
        default=None,
        help="Remaining handover budget in seconds from --now (alternative to --deadline)",
    )
    p_review.add_argument("--now", default=None, help="Decision clock ISO-8601 UTC (deterministic tests/demos)")
    p_review.add_argument("--baseline-version", type=int, default=None, help="Old/baseline edition version")
    p_review.add_argument("--candidate-version", type=int, default=None, help="New/candidate edition version")
    p_review.add_argument(
        "--candidate-rules-file",
        default=None,
        help="JSON rules payload for a staged candidate edition (merged onto baseline)",
    )
    p_review.add_argument("--candidate-label", default=None, help="Label for a staged candidate edition")
    p_review.add_argument("--top-k", type=int, default=5, help="Cutoff K for Recall and NDCG")
    p_review.add_argument(
        "--recall-tolerance",
        type=float,
        default=0.0,
        help="Allowed candidate-minus-baseline macro recall drop before marking degradation",
    )
    p_review.add_argument(
        "--major-degradation-threshold",
        type=float,
        default=0.10,
        help="Recall drop at/above which impact is classified MAJOR",
    )
    p_review.add_argument(
        "--estimated-rerun-seconds",
        type=float,
        default=None,
        help="Estimated wall-clock seconds for the full candidate rerun vs the deadline",
    )
    p_review.add_argument(
        "--seconds-per-order",
        type=float,
        default=0.0,
        help="Fallback cost model: estimated rerun seconds per included inquiry order",
    )
    p_review.add_argument(
        "--safety-margin-seconds",
        type=float,
        default=0.0,
        help="Extra buffer required before the deadline for report assembly",
    )
    p_review.add_argument(
        "--screen-max-orders",
        type=int,
        default=3,
        help="Bounded impact-screen order count when the full rerun cannot fit (0 disables screen)",
    )
    p_review.add_argument("--report-id", default=None, help="Optional deterministic report id")

    p_serve = sub.add_parser("serve", help="Start standard-library HTTP JSON API server")
    p_serve.add_argument("--host", default="0.0.0.0", help="Listen host")
    p_serve.add_argument("--port", type=int, default=8000, help="Listen port")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning exit code 0 on success."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    root = default_project_root()

    if args.command in {"demo", "degraded"} and args.db_path is None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            engine = MarineRopeQueryEngine(db_path=Path(tmp_dir) / "cli_run.sqlite3")
            out = run_demo_command(engine, root) if args.command == "demo" else run_degraded_command(engine, root)
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0

    engine = MarineRopeQueryEngine(db_path=args.db_path)

    if args.command == "demo":
        print(json.dumps(run_demo_command(engine, root), ensure_ascii=False, indent=2))
        return 0

    if args.command == "degraded":
        print(json.dumps(run_degraded_command(engine, root), ensure_ascii=False, indent=2))
        return 0

    if args.command == "rewrite":
        out = engine.process_query(
            raw_query=args.query,
            sea_area=args.sea_area,
            ambient_temp_c=args.temp_c,
            query_utc=args.utc,
        )
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if args.command == "publish":
        rules = _load_json(Path(args.rules_file))
        res = engine.publish_lexicon(
            args.label, rules, expected_version=args.expected_version, note=args.note
        )
        print(json.dumps(asdict(res), ensure_ascii=False, indent=2))
        return 0 if res.accepted else 2

    if args.command == "rollback":
        res = engine.rollback_lexicon(
            args.target_version, expected_version=args.expected_version, note=args.note
        )
        print(json.dumps(asdict(res), ensure_ascii=False, indent=2))
        return 0 if res.accepted else 2

    if args.command == "probe":
        print(json.dumps(run_probe_command(engine, root, top_k=args.top_k), ensure_ascii=False, indent=2))
        return 0

    if args.command in {"review", "review-report", "handover-review"}:
        print(json.dumps(run_review_command(engine, args), ensure_ascii=False, indent=2))
        return 0

    if args.command == "serve":
        server = create_http_server(args.host, args.port, engine)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
