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
from marine_rope_query.rope_recall_probe.contracts import ProbeQueryCase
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

    p_rb = sub.add_parser("rollback", help="Roll back lexicon to target version")
    p_rb.add_argument("--target-version", type=int, required=True, help="Target version to restore")
    p_rb.add_argument("--expected-version", type=int, required=True, help="Current optimistic lock version")

    p_probe = sub.add_parser("probe", help="Run offline recall and block-rate probe")
    p_probe.add_argument("--top-k", type=int, default=5, help="Cutoff K for Recall and NDCG")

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
        res = engine.publish_lexicon(args.label, rules, expected_version=args.expected_version)
        print(json.dumps(asdict(res), ensure_ascii=False, indent=2))
        return 0 if res.accepted else 2

    if args.command == "rollback":
        res = engine.rollback_lexicon(args.target_version, expected_version=args.expected_version)
        print(json.dumps(asdict(res), ensure_ascii=False, indent=2))
        return 0 if res.accepted else 2

    if args.command == "probe":
        print(json.dumps(run_probe_command(engine, root, top_k=args.top_k), ensure_ascii=False, indent=2))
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
