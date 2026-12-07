#!/usr/bin/env bash
# 换版复核报告端到端演示：
#   1. 用仓库内置配置引导 v1 旧版词典；
#   2. 发布含召回退化风险的新规 v2（线上检索照常换版）；
#   3. 交班时限充足：系统固定 v1/v2 快照全量评测，交付 v2 复核报告并检出退化；
#   4. 线上按既有流程回滚到 v1 规则（生成单调新版本 v3）；
#   5. 再次出报告：所交 v2 出报告时已停用（ROLLED_BACK），标记为历史结果；
#   6. 时限紧迫（剩余 5s < 预估全量重跑 60s）：仅做有界影响筛查，
#      正式指标交付旧版 v1 固定快照并挂退化告警。
#
# 所有产物落在 gitignore 的 data/ 下，不污染仓库。
set -euo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
cd "$ROOT"
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

if [ -x "$ROOT/.venv/bin/python" ]; then
  PY="$ROOT/.venv/bin/python"
else
  PY="$(command -v python3)"
fi

DB="$ROOT/data/review_demo/review_demo.sqlite3"
OUT_DIR="$ROOT/data/reports"
CASES="$ROOT/sample_data/edition_review_cases.json"
NEW_RULES="$ROOT/configs/edition_review_new_rules.json"
mkdir -p "$(dirname "$DB")" "$OUT_DIR"
rm -f "$DB" "$DB-wal" "$DB-shm"

CLI=("$PY" -m marine_rope_query.cli --db-path "$DB")

echo "[1/5] 引导 v1 并发布新规候选 v2（线上换版照常进行）..."
"${CLI[@]}" publish \
  --label "lexicon-2026.12-r2-rule-change" \
  --expected-version 1 \
  --rules-file "$NEW_RULES" >/dev/null

echo "[2/5] 时限充足（剩余 3600s >= 预估重跑 30s）：生成新版全量复核报告..."
R1="$OUT_DIR/review_1_ample_candidate_regression.json"
"${CLI[@]}" review \
  --cases-file "$CASES" \
  --baseline-version 1 --candidate-version 2 \
  --now "2026-12-07T17:00:00Z" --deadline "2026-12-07T18:00:00Z" \
  --estimated-rerun-seconds 30 \
  --report-id "DEMO-R1-AMPLE" \
  --output "$R1" >/dev/null

echo "[3/5] 线上检索继续换版：回滚到 v1 规则（乐观锁 expected=2，生成 v3）..."
"${CLI[@]}" rollback \
  --target-version 1 --expected-version 2 \
  --note "demo online rollback after regression review" >/dev/null

echo "[4/5] 线上已回滚后再次出报告：v2 已停用，应标作历史结果..."
R2="$OUT_DIR/review_2_after_rollback_historical.json"
"${CLI[@]}" review \
  --cases-file "$CASES" \
  --baseline-version 1 --candidate-version 2 \
  --now "2026-12-07T18:30:00Z" \
  --time-budget-seconds 3600 \
  --estimated-rerun-seconds 30 \
  --report-id "DEMO-R2-HISTORICAL" \
  --output "$R2" >/dev/null

echo "[5/5] 交班时限紧迫（剩余 5s < 预估 60s）：有界影响筛查 + 旧版正式指标告警..."
R3="$OUT_DIR/review_3_tight_deadline_baseline_alert.json"
"${CLI[@]}" review \
  --cases-file "$CASES" \
  --baseline-version 1 --candidate-version 2 \
  --now "2026-12-07T17:00:00Z" --deadline "2026-12-07T17:00:05Z" \
  --estimated-rerun-seconds 60 --screen-max-orders 3 \
  --report-id "DEMO-R3-TIGHT" \
  --output "$R3" >/dev/null

"$PY" - "$R1" "$R2" "$R3" <<'PY'
import json, sys
for path in sys.argv[1:]:
    r = json.load(open(path, encoding="utf-8"))
    d = r["decision"]; la = r["label_audit"]; m = r["formal_metrics"]; dm = r["delivered_mark"]
    impact = r.get("impact") or {}
    print("-" * 72)
    print(f"报告: {r['report_id']} -> {path}")
    print(f"  决策码   : {d['decision_code']}")
    print(f"  交付版本 : v{dm['version']} ({dm['edition_label']}) "
          f"标记={dm['result_mark']} 出报告时库状态={dm['db_status_at_report']}")
    print(f"  标签审计 : {la['total_rows']} 行 / {la['total_orders']} 单 -> "
          f"计入 {la['included_order_count']}，剔除 {la['excluded_order_count']} "
          f"{[e['order_id'] for e in la['excluded_orders']]}")
    print(f"  正式指标 : macro Recall@5={m['macro_recall_at_k']} (status={m['status_code']})")
    print(f"  新规影响 : level={d['impact_level']} delta={d['recall_delta']} "
          f"exact={d['impact_exact']} 覆盖={impact.get('coverage_orders')}/{impact.get('total_orders')}")
    print(f"  线上活动 : v{r['online_active_at_report'].get('active_version')} "
          f"({r['online_active_at_report'].get('edition_label')})")
    print(f"  告警     : {r['warnings']}")
PY
echo
echo "演示报告已写入 $OUT_DIR/"
