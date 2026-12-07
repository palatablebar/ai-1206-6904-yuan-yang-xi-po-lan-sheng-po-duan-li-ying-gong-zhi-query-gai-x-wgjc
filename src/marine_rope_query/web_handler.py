"""Standard-library ThreadingHTTPServer JSON API and pure-function router."""

from __future__ import annotations

import json
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Tuple
from urllib.parse import parse_qs, urlparse

from marine_rope_query.engine import MarineRopeQueryEngine
from marine_rope_query.edition_review.audit import load_samples_from_dicts
from marine_rope_query.edition_review.contracts import HandoverReviewRequest
from marine_rope_query.rope_recall_probe.contracts import ProbeQueryCase

ROUTES_CATALOG = (
    {"method": "GET", "path": "/healthz", "summary": "Liveness and SQLite WAL status"},
    {"method": "GET", "path": "/routes", "summary": "Available HTTP JSON endpoints"},
    {"method": "GET", "path": "/api/lexicon/state", "summary": "Active lexicon version and config hash"},
    {"method": "GET", "path": "/api/receipts", "summary": "List persisted rewrite and block receipts"},
    {"method": "POST", "path": "/api/query/rewrite", "summary": "Rewrite hawser query with cryo gate and OOD check"},
    {"method": "POST", "path": "/api/lexicon/publish", "summary": "Publish new lexicon edition with optimistic lock"},
    {"method": "POST", "path": "/api/lexicon/rollback", "summary": "Roll back lexicon edition and broadcast invalidation"},
    {"method": "POST", "path": "/api/receipts/export", "summary": "Atomically export audit receipts to JSON"},
    {"method": "POST", "path": "/api/probe/evaluate", "summary": "Run offline recall and block-rate probe"},
    {"method": "POST", "path": "/api/review/handover-report", "summary": "Deadline-bounded pinned edition review report (换版复核报告)"},
)


def dispatch(
    method: str,
    raw_path: str,
    payload: Dict[str, Any] | None,
    engine: MarineRopeQueryEngine,
) -> Tuple[int, Dict[str, Any]]:
    """Pure-function HTTP request router testable without opening TCP sockets."""
    parsed = urlparse(raw_path)
    path = parsed.path
    query_params = parse_qs(parsed.query)
    body = payload or {}
    verb = method.upper()

    if verb == "GET" and path == "/healthz":
        wal = engine.store.inspect_wal_info()
        state = engine.get_lexicon_state()
        return HTTPStatus.OK, {
            "status": "ok",
            "service": "marine_rope_query",
            "wal": asdict(wal),
            "lexicon": asdict(state),
        }

    if verb == "GET" and path == "/routes":
        return HTTPStatus.OK, {"routes": list(ROUTES_CATALOG)}

    if verb == "GET" and path == "/api/lexicon/state":
        state = engine.get_lexicon_state()
        editions = [
            {
                "version": e.version,
                "edition_label": e.edition_label,
                "config_hash": e.config_hash,
                "status": e.status,
                "parent_version": e.parent_version,
                "created_at": e.created_at,
                "note": e.note,
            }
            for e in engine.hub.list_editions()
        ]
        events = [asdict(ev) for ev in engine.hub.list_invalidation_events(limit=20)]
        return HTTPStatus.OK, {
            "active": asdict(state),
            "editions": editions,
            "invalidation_events": events,
        }

    if verb == "GET" and path == "/api/receipts":
        blocked_only = query_params.get("blocked_only", ["false"])[0].lower() in {"1", "true", "yes"}
        limit = int(query_params.get("limit", ["50"])[0])
        receipts = [asdict(r) for r in engine.receipt_log.list_receipts(blocked_only=blocked_only, limit=limit)]
        return HTTPStatus.OK, {"count": len(receipts), "receipts": receipts}

    if verb == "POST" and path == "/api/query/rewrite":
        raw_query = body.get("query")
        if raw_query is None:
            return HTTPStatus.BAD_REQUEST, {"error": "MISSING_QUERY", "detail": "Field 'query' is required"}
        result = engine.process_query(
            raw_query=str(raw_query),
            query_id=body.get("query_id"),
            sea_area=body.get("sea_area"),
            ambient_temp_c=body.get("ambient_temp_c"),
            query_utc=body.get("query_utc"),
            strict_acyclic=bool(body.get("strict_acyclic", False)),
            persist_receipt=bool(body.get("persist_receipt", True)),
        )
        return HTTPStatus.OK, result

    if verb == "POST" and path == "/api/lexicon/publish":
        if "expected_version" not in body or "edition_label" not in body:
            return HTTPStatus.BAD_REQUEST, {
                "error": "INVALID_PUBLISH_REQUEST",
                "detail": "Fields 'edition_label' and 'expected_version' are required",
            }
        pub = engine.publish_lexicon(
            edition_label=str(body["edition_label"]),
            rules_payload=dict(body.get("rules_payload", {})),
            expected_version=int(body["expected_version"]),
            note=str(body.get("note", "")),
        )
        code = HTTPStatus.OK if pub.accepted else HTTPStatus.CONFLICT
        return code, asdict(pub)

    if verb == "POST" and path == "/api/lexicon/rollback":
        if "target_version" not in body or "expected_version" not in body:
            return HTTPStatus.BAD_REQUEST, {
                "error": "INVALID_ROLLBACK_REQUEST",
                "detail": "Fields 'target_version' and 'expected_version' are required",
            }
        rb = engine.rollback_lexicon(
            target_version=int(body["target_version"]),
            expected_version=int(body["expected_version"]),
            note=str(body.get("note", "api_rollback")),
        )
        code = HTTPStatus.OK if rb.accepted else HTTPStatus.CONFLICT
        return code, asdict(rb)

    if verb == "POST" and path == "/api/receipts/export":
        out_path = body.get("output_path")
        if not out_path:
            return HTTPStatus.BAD_REQUEST, {"error": "MISSING_OUTPUT_PATH"}
        exp = engine.export_receipts(
            output_path=str(out_path),
            blocked_only=bool(body.get("blocked_only", False)),
        )
        code = HTTPStatus.OK if exp.exported else HTTPStatus.INTERNAL_SERVER_ERROR
        return code, asdict(exp)

    if verb == "POST" and path == "/api/probe/evaluate":
        raw_cases = body.get("cases", [])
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
        report = engine.evaluate_probe(cases, top_k=int(body.get("top_k", 5)))
        return HTTPStatus.OK, asdict(report)

    if verb == "POST" and path == "/api/review/handover-report":
        raw_rows = body.get("samples")
        if raw_rows is None:
            raw_rows = body.get("cases", [])
        if isinstance(raw_rows, dict):
            raw_rows = raw_rows.get("cases", [])
        samples = load_samples_from_dicts(list(raw_rows))
        request = HandoverReviewRequest(
            samples=samples,
            deadline_utc=body.get("deadline_utc") or body.get("deadline"),
            time_budget_seconds=(
                float(body["time_budget_seconds"]) if body.get("time_budget_seconds") is not None else None
            ),
            now_utc=body.get("now_utc") or body.get("now"),
            baseline_version=body.get("baseline_version"),
            candidate_version=body.get("candidate_version"),
            candidate_rules=body.get("candidate_rules"),
            candidate_label=body.get("candidate_label"),
            top_k=int(body.get("top_k", 5)),
            degradation_tolerance=float(body.get("degradation_tolerance", body.get("recall_tolerance", 0.0))),
            major_degradation_threshold=float(body.get("major_degradation_threshold", 0.10)),
            estimated_candidate_rerun_seconds=(
                float(body["estimated_candidate_rerun_seconds"])
                if body.get("estimated_candidate_rerun_seconds") is not None
                else body.get("estimated_rerun_seconds")
            ),
            seconds_per_order=float(body.get("seconds_per_order", body.get("seconds_per_case", 0.0)) or 0.0),
            safety_margin_seconds=float(body.get("safety_margin_seconds", 0.0) or 0.0),
            impact_screen_max_orders=(
                int(body["impact_screen_max_orders"])
                if body.get("impact_screen_max_orders") is not None
                else int(body.get("screen_max_orders", 3))
            ),
            report_id=body.get("report_id"),
        )
        review = engine.run_edition_review(request)
        return HTTPStatus.OK, review.to_json_dict()

    return HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "path": path}


class MarineRopeHttpHandler(BaseHTTPRequestHandler):
    """HTTP handler forwarding JSON requests to MarineRopeQueryEngine."""

    engine: MarineRopeQueryEngine

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _send_json(self, status_code: int, body: Dict[str, Any]) -> None:
        raw = json.dumps(body, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        status, resp = dispatch("GET", self.path, None, self.engine)
        self._send_json(status, resp)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        raw_bytes = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "INVALID_JSON", "detail": str(exc)})
            return
        status, resp = dispatch("POST", self.path, payload, self.engine)
        self._send_json(status, resp)


def create_http_server(
    host: str,
    port: int,
    engine: MarineRopeQueryEngine,
) -> ThreadingHTTPServer:
    """Create configured ThreadingHTTPServer bound to the provided engine."""

    class BoundHandler(MarineRopeHttpHandler):
        pass

    BoundHandler.engine = engine
    return ThreadingHTTPServer((host, port), BoundHandler)
