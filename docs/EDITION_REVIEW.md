# 交班时限换版复核报告（`edition_review`）

面向“缆绳召回评测必须在交班时限内交一份换版复核报告”的场景：系统根据**新规对召回的影响**与**剩余时间**决定正式交付哪一版词典，同时保证评测与线上换版并发时一份报告不混用两版词典、同单标签冲突不计指标、报告注明版本并把出报告时已停用的版本标为历史结果。

## 1. 业务规则与决策矩阵

输入两个关键量：

- `remaining_seconds`：距交班时限的剩余秒数（由 `--now` 与 `--deadline`/`--time-budget-seconds` 计算；无时限视为无限）。
- `estimated_candidate_rerun_seconds`（CLI `--estimated-rerun-seconds`）：新版词典全量重跑的预估耗时；未显式给出时用 `seconds_per_order × 纳入单数` 估算。另有 `safety_margin_seconds` 安全余量。

影响量 `recall_delta = macro_recall@K(candidate) - macro_recall@K(baseline)`，在同一批通过标签审计的询单上计算；默认 `degradation_tolerance=0`、`major_degradation_threshold=0.10`。

| 剩余时间 vs 重跑成本 | 新规影响 | 交付版本 | 决策码 | 报告结论/建议 |
|---|---|---|---|---|
| 足够（`R ≥ C+M`） | 无显著退化（`Δ ≥ -tol`） | 候选新版 vN | `DELIVER_CANDIDATE_FULL_RERUN` | `NEW_EDITION_ACCEPTED`，可随线上换版继续 |
| 足够 | 退化（`Δ < -tol`，≤ -0.10 为 MAJOR） | 候选新版 vN（全量真实指标） | `DELIVER_CANDIDATE_WITH_REGRESSION` | `NEW_EDITION_RECALL_REGRESSION`，建议暂停推广/回滚 |
| 不足 | 影响筛查显示退化 | 基线旧版 vB（正式指标） | `DELIVER_BASELINE_WITH_DEGRADATION_ALERT` | `BASELINE_REPORT_WITH_DEGRADATION_ALERT`，挂退化告警、交班后全量补跑 |
| 不足 | 无退化/未知 | 基线旧版 vB（正式指标） | `DELIVER_BASELINE_TIME_BUDGET` | `BASELINE_REPORT_TIME_FALLBACK`，交班后补跑新版全量复核 |

时间不足时不会假装跑完新版：默认只对排序后前 `impact_screen_max_orders=3` 张单做**有界影响筛查**（报告中 `impact.exact=false`、`coverage_orders<total_orders`，候选评测块 `screen_only=true`）；把 `--screen-max-orders 0` 或足够大即可在任何分支跑全量。

## 2. 并发一致性：一份报告不混用两版词典

1. 报告开始时按 `baseline_version`/`candidate_version`（缺省取当时活动版）从 SQLite 读取 `EditionRecord`，深拷贝 `rules_payload`，形成不可变 `PinnedEdition(version, edition_label, config_hash)`。
2. 每个评测块构造**私有** `PinnedQueryPipeline`（独立的词法/单位/改写树/护套门/排序服务），只使用快照规则；它不注册到 `RopeLexiconHubService`，因此线上 `publish`/`rollback` 的缓存失效广播不会重载它。
3. 每张单执行后记录 `CaseRunRecord(edition_version, config_hash, ...)`；评测结束校验所有 hash 等于钉版 hash，输出 `dictionary_consistent` / `mixed_edition_detected`。
4. 报告的 `formal_metrics` 只来自决策选中的**一个**版本；基线与候选的比较指标分别位于 `evaluations[]` 两个独立钉版块中，互不合并。
5. 线上检索服务（`serve`/`/api/query/rewrite` 与既有 publish/rollback）全程照常换版；复核只读版本表、不写活动状态。

## 3. 同单标签不一致剔除

数据集为 JSON 行数组，每行是一条样本；同一询单用 `order_id`（或 `inquiry_id`/`inquiry_order_id`/`order_no`/`ticket_id`；缺省回退 `query_id`）归组：

```json
{
  "order_id": "ORD-CONFLICT-07",
  "query_id": "REV-007A",
  "raw_query": "120tf 64mm 迪尼玛 mooring",
  "sea_area": "NORTH_ATLANTIC",
  "ambient_temp_c": 4.0,
  "query_utc": "2026-06-15T08:30:00Z",
  "expected_relevants": ["HMPE"],
  "expected_blocked_targets": [],
  "expected_ood": false
}
```

标签签名对 `expected_relevants`、`expected_blocked_targets`（大写、去空、集合无序）与 `expected_ood` 取规范签名。同组签名不一致 → 整单进入 `label_audit.excluded_orders`（`reason_code="INCONSISTENT_LABELS"`，附各签名与样本 id），不参与任何正式指标；签名一致的多行折叠为一张规范用例（取最早行），该单只计一次。

随仓库提供的 `sample_data/edition_review_cases.json`：10 行 / 8 张单，其中 `ORD-CONFLICT-07` 两行标签冲突被剔除，`ORD-DUP-08` 两行标签一致计一单，最终 7 张单进入正式指标。

## 4. 版本标注与历史结果

报告 `delivered_mark` 与每个 `evaluations[].mark` 都包含：

- `version` / `edition_label` / `config_hash`：实际所用词典；
- `db_status_at_pin`：钉版时库内状态；
- `db_status_at_report`：报告定稿时回读的状态；
- `result_mark`：`CURRENT_RESULT`（出报告时仍 `ACTIVE`）、`HISTORICAL_RESULT`（已 `SUPERSEDED`/`ROLLED_BACK` 或版本缺失）、`STAGED_RESULT`（未落库的 `--candidate-rules-file` 暂存规则）；
- `historical`、`online_active_at_report`。

另在 `online_active_at_report` 记录出报告时刻线上活动版本，在 `notes[]` 中用中文写明所交版本与历史标记。

## 5. 使用方式

### CLI

```bash
# 前置：bash scripts/solo-dev.sh（或直接用系统 python3，本特性仅需标准库）
export PYTHONPATH=src

# 已发布 v1/v2 时，按交班时限出报告并原子落盘
python3 -m marine_rope_query.cli review \
  --db-path /path/to/review.sqlite3 \
  --cases-file sample_data/edition_review_cases.json \
  --baseline-version 1 --candidate-version 2 \
  --now 2026-12-07T17:00:00Z --deadline 2026-12-07T18:00:00Z \
  --estimated-rerun-seconds 30 \
  --output data/reports/review.json

# 只有新规规则文件、尚未发布：把候选规则合并到基线快照做暂存评测
python3 -m marine_rope_query.cli review \
  --cases-file sample_data/edition_review_cases.json \
  --candidate-rules-file configs/edition_review_new_rules.json \
  --now 2026-12-07T17:00:00Z --time-budget-seconds 5 \
  --estimated-rerun-seconds 60 --screen-max-orders 3
```

子命令别名：`review-report`、`handover-review`。注意全局 `--db-path` 要放在子命令之前（与其它命令一致）。退出码恒为 0 表示报告已生成；决策结论中的退化/兜底请看 JSON 的 `decision.decision_code` 与 `warnings`。

### 一键演示

```bash
bash scripts/run_edition_review_demo.sh
```

脚本用 `data/review_demo/` 下的独立 SQLite 复现完整故事线（产物在 `data/reports/`，均已 gitignore）：

1. 引导 v1（`configs/rope_catalog_seed.json` + `configs/mooring_policy.json`）；
2. 发布 `configs/edition_review_new_rules.json` 为 v2（删除 `NYLON_PA6→PA6_SURGE_TAIL`、`HMPE_CRYO_12S→HMPE_ARCTIC_PRO` 两条深层边，并把 `SH_PU_LOWTEMP` 下限由 -40°C 收紧到 -18°C，模拟新规召回退化）；
3. 充足时限 → `DELIVER_CANDIDATE_WITH_REGRESSION`，v2 正式 macro Recall@5 由 1.0 降到 0.466667（Δ=-0.533333）；
4. 线上回滚到 v1 规则生成 v3，再出报告 → 所交 v2 状态 `ROLLED_BACK`，标记 `HISTORICAL_RESULT`，线上活动为 v3；
5. 紧迫时限（5s < 60s）→ 3 单筛查 Δ=-0.666666，交付 v1 正式指标（macro 1.0）并挂退化告警，v1 因已被 v2 取代同样标 `HISTORICAL_RESULT`。

### Python API

```python
from marine_rope_query.engine import MarineRopeQueryEngine
from marine_rope_query.edition_review import HandoverReviewRequest

engine = MarineRopeQueryEngine(db_path="data/review.sqlite3")
report = engine.run_edition_review(HandoverReviewRequest(
    samples=rows,                      # dict / ReviewSample / ProbeQueryCase 均可
    now_utc="2026-12-07T17:00:00Z",
    deadline_utc="2026-12-07T18:00:00Z",
    baseline_version=1, candidate_version=2,
    estimated_candidate_rerun_seconds=30,
))
payload = report.to_json_dict()       # JSON 可序列化
```

也可直接用门面（自动建引擎/写文件）：

```python
from marine_rope_query.edition_review import generate_handover_report
report = generate_handover_report(
    cases="sample_data/edition_review_cases.json",  # 或 cases_file=...
    db_path="data/review.sqlite3",
    candidate_rules_file="configs/edition_review_new_rules.json",
    now_utc="2026-12-07T17:00:00Z", time_budget_seconds=3600,
    output_path="data/reports/review.json",
)
```

纯策略函数可脱离数据库单测：`decide_delivery(remaining_seconds=..., estimated_rerun_seconds=..., impact=...)`。

### HTTP

```bash
curl -s -X POST http://127.0.0.1:8000/api/review/handover-report \
  -H 'Content-Type: application/json' \
  -d '{"samples":[...],"baseline_version":1,"candidate_version":2,
       "now_utc":"2026-12-07T17:00:00Z","deadline_utc":"2026-12-07T18:00:00Z",
       "estimated_candidate_rerun_seconds":30}'
```

## 6. 报告 JSON 顶层结构（v1）

| 字段 | 含义 |
|---|---|
| `report_schema` | 固定 `marine_rope_query.edition_review_report/v1` |
| `report_id` / `title` / `generated_at_utc` | 报告标识、中文标题、定稿时间（可用 `--report-id`/`now_utc` 注入） |
| `time_accounting` | 决策时钟、截止时间、剩余秒（无时限为 `null`）、预估重跑成本、余量、可行性 |
| `label_audit` | 行数/单数、纳入数、`excluded_orders[]`（含冲突签名）、规范用例（序列化在 `canonical_cases` 中为用例字段） |
| `decision` | `DeliveryDecision`：决策码、交付角色/版本、理由、结论码、建议码、影响等级、Δ、是否全量、告警 |
| `delivered_role` / `delivered_mark` | 正式指标所用版本及其 CURRENT/HISTORICAL/STAGED 标记 |
| `formal_metrics` | 交付版本在纳入订单上的 `ProbeBenchmarkReport`（macro Recall/MRR/NDCG、阻断、OOD、per-query） |
| `evaluations[]` | 基线/候选各自的钉版评测块：`mark`、`metrics`、耗时、`dictionary_consistent`、`mixed_edition_detected`、`observed_config_hashes`、`case_records[]`、筛查标记 |
| `impact` | `ImpactAssessment`：各指标差值、受影响订单、逐单 Δ、是否精确全量、覆盖数、`rule_diff` 结构变更 |
| `online_active_at_report` | 定稿时线上活动版本快照 |
| `warnings[]` / `notes[]` | 机器可读告警码与中文说明 |

## 7. 测试

```bash
PYTHONPATH=src python3 -m unittest tests.test_edition_review -v
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py"   # 全量 72 条
PYTHONPATH=src python3 -m pytest -q
```

`tests/test_edition_review.py` 覆盖：标签冲突剔除与一致折叠、决策矩阵四象限 + 超时/无时限/容差边界、真实管线端到端退化检出、时限筛查兜底、回滚后历史标记、288 单并发发布风暴下的词典 hash 一致性、CLI 两个命令名、HTTP 路由与门面落盘。
