# 远洋系泊缆绳查询改写引擎 技术规格契约

## 1. 数据契约与偏移对齐
- **原始词法跨度 (`LexemeToken`)**：
  - `char_span`: `[start, end)`，指向清洗前原始查询字符串的精确 Unicode 码位区间。
  - `utf8_byte_span`: `[byte_start, byte_end)`，指向原始查询 UTF-8 编码字节序列的精确字节区间。
  - 零宽控制字符（`\u200b`、`\u200c`、`\u200d`、`\ufeff`、`\u2060`、`\u00ad`）在 NFKC 折叠与词法扫描前剥离，同时保留每字符到原始字符串的映射索引数组，保证 `raw_query[start:end]` 与原始子串逐字吻合。

## 2. 物理量纲与高精度换算公式
- **破断力统一基准（`Decimal` 四舍五入至 `0.001 kN`）**：
  - $1\text{ tf (公吨力)} = 9.80665\text{ kN}$
  - $1\text{ LT (英吨力)} = 9.96401641818\text{ kN}$
  - $1\text{ ST (短吨力)} = 8.896443230521\text{ kN}$
  - $1\text{ kgf} = 0.00980665\text{ kN}$
- **缆绳公称直径归一（`mm`）**：
  - 英寸（含分数如 `2-1/2"`）：$d_{\text{mm}} = d_{\text{in}} \times 25.4$
  - 航海周长（`circ`）：$d_{\text{mm}} = \frac{\text{circ}_{\text{in}} \times 25.4}{\pi}$

## 3. 改写树消环与受限束搜索规则
- **Tarjan 强连通分量缩点**：对所有同义边构建有向图，提取强连通分量（SCC），记录环路节点序列，并以最高强度等级或字典序最小节点作为 SCC 代表元建立无环 DAG。
- **束搜索长度归一化得分**：
  $$\text{Score}(p) = \frac{\sum_{e \in p} \log(\max(w_e, 10^{-9}))}{\left(\frac{5 + |p|}{6}\right)^\alpha}, \quad \alpha = 0.65$$
- **物理安全阻断条件**：
  - 若候选目标 MBL 低于请求 MBL 的 `1 - mbl_tolerance_ratio`，阻断并标记 `MBL_DOWNGRADE_FORBIDDEN`。
  - 若查询包含浪涌缓冲诉求（`surge` / `tail` / `PA6`）而候选材质断裂伸长率低于基准下限（`< 12%`），阻断并标记 `ELONGATION_DOWNGRADE_FORBIDDEN`。
  - 束搜索维护路径节点集合与 2-gram 边前缀以防止局部循环。

## 4. 低温护套脆断与半开证书窗
- **极地低温门槛**：当工作环境温度 `ambient_temp_c <= polar_threshold_c`（默认 `-20.0°C`）或航区属于极地航区（`ARCTIC`、`NORTHERN_SEA_ROUTE`、`ANTARCTIC`、`BALTIC_ICE`），护套必须满足 `polar_rated == true` 且 `min_operating_temp_c <= ambient_temp_c`。
- **船级社证书严格半开区间 `[start, end)` UTC**：
  - 将 `Z` 或带时区偏移的 ISO-8601 时间统一换算至 UTC 秒级时间点，判定条件为 `valid_from <= query_utc < valid_until`。
  - 若同一 `(sheath_code, society)` 存在两个有效期区间交叉（`max(s1, s2) < min(e1, e2)`），直接标记 `CERT_WINDOW_OVERLAP` 并拒绝模糊放行。

## 5. 平移 LogSumExp、概率校准与 OOD 自由能拒识
- **平移稳定 Softmax 与 LogSumExp**：
  - 对数域输入先限幅于 `[-600, 600]` 内的有限区间，令 $m = \max_i z_i$，计算 $\text{LSE}(z) = m + \log \sum_i \exp(z_i - m)$，确保极端输入 `±500` 相对 `Decimal` 参考值绝对误差 `< 1e-6`。
- **Helmholtz 自由能 OOD 判定**：
  - $E(x; T) = -T \cdot \text{LogSumExp}(z / T)$。
  - 当 $E(x; T) > \text{ood\_energy\_threshold}$ 或海事领域词覆盖率低于阈值时，状态置为 `OOD_REJECTED`。

## 6. 词典版本控制与下游缓存失效
- SQLite `BEGIN IMMEDIATE` 事务内比对 `expected_version == active_version`，不匹配则返回 `STALE_VERSION_CONFLICT`（HTTP `409`）。
- 发布或回滚成功后生成新 `config_hash = SHA256(canonical_json(rules_payload) + edition_version)`，同步调用 `fiber_alias_tree`、`cryo_sheath_gate` 与 `hawser_receipt_log` 的缓存失效接口。

## 7. 退化原因码表
| 原因码 | 触发模块 | 含义 |
|---|---|---|
| `EMPTY_OR_CONTROL_ONLY` | `hawser_term_lexer` | 空输入或仅含零宽控制字符 |
| `UNRECOGNIZED_UNIT` | `breakload_unit_norm` | 无法解析的力或直径单位 |
| `MBL_DOWNGRADE_FORBIDDEN` | `fiber_alias_tree` | 候选材质最小破断力低于基准下限 |
| `ELONGATION_DOWNGRADE_FORBIDDEN` | `fiber_alias_tree` | 浪涌系泊场景禁用低延展纤维替代 |
| `CRYO_GLASS_TRANSITION` | `cryo_sheath_gate` | 护套工作温区高于环境低温 |
| `CERT_EXPIRED_AT_BOUNDARY` | `cryo_sheath_gate` | 证书时间落在 `[start, end)` 区间外 |
| `CERT_WINDOW_OVERLAP` | `cryo_sheath_gate` | 同船级社同护套存在重叠有效区间 |
| `OOD_REJECTED` | `mooring_rank_cal` | 自由能或领域覆盖度超限触发拒识 |
| `STALE_VERSION_CONFLICT` | `rope_lexicon_hub` | 乐观锁版本号过期拒绝覆盖 |
| `DEGRADED_EMPTY_HITS` | `rope_recall_probe` | 评测查询无正例或无召回命中 |
