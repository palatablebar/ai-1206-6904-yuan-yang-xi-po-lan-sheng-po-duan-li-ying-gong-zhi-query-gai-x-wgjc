> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 远洋系泊缆绳破断力英公制查询改写与耐磨词典换版引擎 (`marine_rope_query`)

面向远洋大副、海务机务与船舶物料检索系统的纯 Python 3.11 标准库后端引擎，提供系泊缆绳英公制破断力词法对齐、编织材质归一化、无环受限改写树生成、极地低温护套船级社有效期拦截、自由能 OOD 拒识、词典原子换版回滚以及凭证审计导出能力。

## 快速运行

```bash
# 运行标准库单元测试（72 条用例）
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py"

# 运行常规与极地系泊检索改写演示
PYTHONPATH=src python3 -m marine_rope_query.cli demo

# 运行脏输入、边界超时、版本冲突与 OOD 退化演示
PYTHONPATH=src python3 -m marine_rope_query.cli degraded

# 交班时限内生成换版复核报告（固定词典快照、标签一致性审计、版本历史标记）
# 全新库即可运行：候选规则以暂存快照合并到引导出的 v1 基线（不写线上版本）
PYTHONPATH=src python3 -m marine_rope_query.cli review \
  --cases-file sample_data/edition_review_cases.json \
  --candidate-rules-file configs/edition_review_new_rules.json \
  --now 2026-12-07T17:00:00Z --deadline 2026-12-07T18:00:00Z \
  --estimated-rerun-seconds 30 --output data/reports/review.json

# 已发布 v1/v2 时按版本钉版复核（全局 --db-path 须在子命令前）；完整故事线见一键演示
PYTHONPATH=src python3 -m marine_rope_query.cli --db-path data/review_demo/review_demo.sqlite3 review \
  --baseline-version 1 --candidate-version 2 \
  --now 2026-12-07T17:00:00Z --deadline 2026-12-07T18:00:00Z \
  --estimated-rerun-seconds 30

# 一键演示完整场景：发布退化新规 -> 充足时限交新版 -> 线上回滚 -> 历史标记 -> 时限兜底告警
bash scripts/run_edition_review_demo.sh

# 启动标准库 HTTP JSON 服务（默认监听 8000，Compose 映射 19404:8000）
PYTHONPATH=src python3 -m marine_rope_query.cli serve --host 0.0.0.0 --port 8000
```

### 换版复核报告（`edition_review`）

面向交班时限的换版复核决策层（详见 [docs/EDITION_REVIEW.md](docs/EDITION_REVIEW.md) 与 [docs/SPEC.md](docs/SPEC.md) 第 8 节）：

- **按时限与新规影响决定交哪一版**：`decide_delivery` 以“剩余时间 vs 新版全量重跑预估耗时 + 安全余量”判定可行性，以候选版相对旧版的 macro Recall 差值划分 `NONE / MINOR_DEGRADATION / MAJOR_DEGRADATION`。时间充足则交付新版全量复核结果（检出退化时给出 `NEW_EDITION_RECALL_REGRESSION` 与回滚建议）；时间不足则交付旧版固定快照正式指标，并用有界影响筛查挂 `DEGRADATION_ALERT`，不因沿用旧版而漏掉新规退化。
- **并发不混词典**：每份报告在评测开始时按版本号钉住不可变 `PinnedEdition`（深拷贝 rules + `config_hash`），使用包内私有 `PinnedQueryPipeline` 评测，不注册到 `rope_lexicon_hub`、不接收换版广播；逐单记录所用 hash 并校验全块一致。线上 `publish/rollback/serve` 照常换版。
- **同单标签不一致整单剔除**：样本按 `order_id`（兼容 `inquiry_id/order_no` 等）归组，标签签名不一致的询单记入 `label_audit.excluded_orders`（原因码 `INCONSISTENT_LABELS`），不进入正式指标；标签一致的多样本单只计一次。
- **版本溯源与历史标记**：报告注明所交版本、`edition_label`、`config_hash`；出报告时回读 SQLite 状态，已 `SUPERSEDED/ROLLED_BACK` 的版本标记为 `HISTORICAL_RESULT`，仍 `ACTIVE` 的标记为 `CURRENT_RESULT`，并记录线上当前活动版本。
- 入口：CLI `review`（别名 `review-report`、`handover-review`）、HTTP `POST /api/review/handover-report`、服务 `EditionReviewService.run_review(HandoverReviewRequest)` 与门面 `generate_handover_report(...)`；样例数据 `sample_data/edition_review_cases.json`，退化新规样例 `configs/edition_review_new_rules.json`。

## 容器化部署

```bash
docker compose up -d --build
curl -s http://127.0.0.1:19404/healthz
curl -s http://127.0.0.1:19404/routes
docker compose down --remove-orphans
```

## 子包结构

- `hawser_term_lexer`：海事多语/英公制混写解析、零宽控制字符剥离及原始字符/UTF-8 字节区间偏移映射。
- `breakload_unit_norm`：最小破断力（MBL）`kN`/`tf`/`LT`/`kgf` 高精度换算、8股/12股编织直径与纤维材质归一化。
- `fiber_alias_tree`：缆绳材质俗称图 Tarjan 强连通分量消环与长度归一化受限束搜索改写树。
- `cryo_sheath_gate`：极地低温护套玻璃化脆断禁代判定与船级社认证 `[start, end)` 严格半开 UTC 窗口核验。
- `mooring_rank_cal`：平移 LogSumExp/Softmax 稳定打分、温度缩放概率校准与 Helmholtz 自由能 OOD 拒识。
- `rope_lexicon_hub`：耐磨护套词典换版与回滚、SQLite WAL `BEGIN IMMEDIATE` 乐观锁及下游缓存失效广播。
- `hawser_receipt_log`：改写树与低温脆断错代阻断凭证审计台账及临时文件原子替换 JSON 导出。
- `rope_recall_probe`：离线检索改写命中率与错代阻断率评测探针（含零正例/零命中边界安全返回）。
- `edition_review`：交班时限内的换版复核报告决策层——新规影响×剩余时间选版、词典快照隔离防混用、同单标签一致性审计、出报告时停用版本的历史结果标记（CLI `review` / HTTP `/api/review/handover-report`）。
