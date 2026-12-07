# 远洋系泊缆绳破断力英公制查询改写与耐磨词典换版 设计文档

## 1. 项目定位与核心目标
- 应用领域：AI/ML - 搜索与推荐
- 工程定位：纯 Python 3.11 标准库驱动的远洋系泊缆绳检索词法对齐、无环受限改写树生成、极地低温护套阻断与词典原子换版服务，持久化台账与版本状态基于 SQLite WAL 事务保障。
- 目标场景：远洋船舶大副及岸基海务机务在编制系泊缆绳申购与替代检索时，提交混合英公制（`kN`、`tf`、`LT`、`inch`、`mm`、`circ`）及多语言俗称检索词，系统输出安全可行的破断力改写树与低温脆断错代阻断单。

## 2. 系统模块划分与调用入口
| 子系统模块 | 核心职责 | 对外入口 | 核心实现 | 测试套件 |
|---|---|---|---|---|
| `hawser_term_lexer` | 多语/英公制词法切分、零宽字符剥离与精确偏移映射 | `HawserTermLexerService.tokenize` | `src/marine_rope_query/hawser_term_lexer/service.py` | `tests/test_hawser_term_lexer.py` |
| `breakload_unit_norm` | `kN`/`tf`/`LT`/`kgf` 高精度换算与股绳编织直径/材质归一 | `BreakloadUnitNormService.normalize` | `src/marine_rope_query/breakload_unit_norm/service.py` | `tests/test_breakload_unit_norm.py` |
| `fiber_alias_tree` | 俗称图 Tarjan 强连通消环与受限长度归一化束搜索 | `FiberAliasTreeService.build_rewrite_tree` | `src/marine_rope_query/fiber_alias_tree/service.py` | `tests/test_fiber_alias_tree.py` |
| `cryo_sheath_gate` | 极地低温护套脆断禁代与船级社半开 UTC 认证窗核验 | `CryoSheathGateService.evaluate` | `src/marine_rope_query/cryo_sheath_gate/service.py` | `tests/test_cryo_sheath_gate.py` |
| `mooring_rank_cal` | 平移 LogSumExp/Softmax 稳定校准与自由能 OOD 拒识 | `MooringRankCalService.score_and_calibrate` | `src/marine_rope_query/mooring_rank_cal/service.py` | `tests/test_mooring_rank_cal.py` |
| `rope_lexicon_hub` | 耐磨词典换版/回滚、SQLite `BEGIN IMMEDIATE` 锁与缓存失效广播 | `RopeLexiconHubService.publish_edition` | `src/marine_rope_query/rope_lexicon_hub/service.py` | `tests/test_rope_lexicon_hub.py` |
| `hawser_receipt_log` | 改写树与阻断凭证持久化台账及原子临时文件替换导出 | `HawserReceiptLogService.record_and_export` | `src/marine_rope_query/hawser_receipt_log/service.py` | `tests/test_hawser_receipt_log.py` |
| `rope_recall_probe` | 离线检索改写命中率与错代阻断率评测探针 | `RopeRecallProbeService.evaluate_benchmark` | `src/marine_rope_query/rope_recall_probe/service.py` | `tests/test_rope_recall_probe.py` |
| `edition_review` | 交班时限内换版复核报告：新规影响×剩余时间选版、词典快照隔离、同单标签一致性审计、停用版本历史标记 | `EditionReviewService.run_review` / `decide_delivery` / CLI `review` / `POST /api/review/handover-report` | `src/marine_rope_query/edition_review/service.py` | `tests/test_edition_review.py` |

## 3. 关键边界条件与防错设计
| 边界场景 | 潜在风险 | 本项目设计策略 | 代码实现 | 验证测试 |
|---|---|---|---|---|
| 含零宽字符/全角符号/Emoji 混排输入 | 归一化后切分 Span 无法回切原始字符串 | 逐字符建立原始索引与 UTF-8 字节偏移表，保持 `[start, end)` 精确回溯 | `src/marine_rope_query/hawser_term_lexer/service.py` | `tests/test_hawser_term_lexer.py::TestHawserTermLexer::test_zero_width_and_emoji_offsets` |
| 俗称图存在双向同义环（如 迪尼玛↔大力马） | 朴素递归建树发生死循环或栈溢出 | Tarjan 算法先求强连通分量并缩点为无环 DAG，显式记录环路路径 | `src/marine_rope_query/fiber_alias_tree/service.py` | `tests/test_fiber_alias_tree.py::TestFiberAliasTree::test_cyclic_alias_tarjan_condensation` |
| 束搜索短路径偏置与低破断力误代 | 退化为单跳短词或用低破断力/低延展材质错代 | 引入长度惩罚归一化、`n-gram` 重复屏蔽以及 MBL/延展率硬约束过滤 | `src/marine_rope_query/fiber_alias_tree/service.py` | `tests/test_fiber_alias_tree.py::TestFiberAliasTree::test_beam_forbids_mbl_and_elongation_downgrade` |
| 极地航线低温护套与认证临界时间点 | 认证到期边界秒误放行或双证时间重叠取值不定 | 统一 UTC 时间戳并按 `[start, end)` 半开判定，先做区间重叠冲突检测 | `src/marine_rope_query/cryo_sheath_gate/service.py` | `tests/test_cryo_sheath_gate.py::TestCryoSheathGate::test_half_open_utc_boundary_and_overlap` |
| 极端分数尺度与分布外无关查询 | 指数溢出产生 `NaN/Inf` 或对 OOD 给出高置信误判 | 先减去局部最大 Logit 再求指数，结合 Helmholtz 自由能阈值触发拒识 | `src/marine_rope_query/mooring_rank_cal/service.py` | `tests/test_mooring_rank_cal.py::TestMooringRankCal::test_extreme_logits_and_ood_rejection` |
| 词典并发换版与陈旧缓存复用 | 过期版本号覆盖新版或下游仍沿用旧版改写缓存 | SQLite `BEGIN IMMEDIATE` 校验单调版本号，换版后计算新 `config_hash` 并广播失效下游三模块缓存 | `src/marine_rope_query/rope_lexicon_hub/service.py` | `tests/test_rope_lexicon_hub.py::TestRopeLexiconHub::test_optimistic_lock_and_invalidation_broadcast` |
| 离线评测零正例或零命中查询 | 计算 Recall/MRR/NDCG 时发生 `0/0` 除零异常 | 显式计数空正例与零命中样本，按约定安全语义返回诊断状态码 | `src/marine_rope_query/rope_recall_probe/service.py` | `tests/test_rope_recall_probe.py::TestRopeRecallProbe::test_zero_positive_and_zero_hit_boundary` |
| 交班时限内换版复核与线上并发换版 | 沿用旧版漏报新规退化、全量重跑赶不上交班；并发下一份报告混用两版词典；同单多样本标签冲突 | 纯函数决策矩阵按剩余时间与 Recall 影响选版；按版本钉住不可变快照并用私有流水线评测、逐单校验 hash；同单标签不一致整单剔除；出报告时回读版本状态，停用版本标 `HISTORICAL_RESULT` | `src/marine_rope_query/edition_review/{policy,service,pinned_pipeline,audit,impact}.py` | `tests/test_edition_review.py::TestEditionReviewEndToEnd::test_concurrent_online_publish_does_not_mix_dictionaries` |

## 4. 核心一致性与工程不变式
- **版本单调与传播一致性**：`rope_lexicon_hub` 每次发布或回滚均严格递增整型版本号并重算 SHA-256 `config_hash`，随后同步刷新 `fiber_alias_tree`、`cryo_sheath_gate` 与 `hawser_receipt_log` 的有效指纹，杜绝跨代缓存错配。
- **物理安全守恒约束**：MBL 换算基于 `Decimal` 与标准重力加速度 `9.80665 m/s²`，任意改写分支不得降低最小破断力，浪涌尾缆不得降级至低延展纤维，极地低温航线严禁使用非极地认证护套。
- **原子持久化与确定性重放**：SQLite WAL 事务保障写入原子性，JSON 导出通过同目录临时文件落盘加 `os.replace` 完成，相同输入与词典版本下输出完全确定可重放。

## 5. 当前范围与运行边界
- 纯 Python 3.11 标准库离线自足运行，不依赖第三方网络库、外网模型权重或外部数据库服务。
- 当前认证规则与纤维常数覆盖远洋商船常见系泊合成纤维缆（HMPE、Aramid、PET、PA6、PP）及 8 股/12 股结构，不含钢丝绳索具无损探伤与动态有限元疲劳寿命仿真。
