> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 远洋系泊缆绳破断力英公制查询改写与耐磨词典换版引擎 (`marine_rope_query`)

面向远洋大副、海务机务与船舶物料检索系统的纯 Python 3.11 标准库后端引擎，提供系泊缆绳英公制破断力词法对齐、编织材质归一化、无环受限改写树生成、极地低温护套船级社有效期拦截、自由能 OOD 拒识、词典原子换版回滚以及凭证审计导出能力。

## 快速运行

```bash
# 运行标准库单元测试（54+ 条用例）
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# 运行常规与极地系泊检索改写演示
PYTHONPATH=src python3 -m marine_rope_query.cli demo

# 运行脏输入、边界超时、版本冲突与 OOD 退化演示
PYTHONPATH=src python3 -m marine_rope_query.cli degraded

# 启动标准库 HTTP JSON 服务（默认监听 8000，Compose 映射 19404:8000）
PYTHONPATH=src python3 -m marine_rope_query.cli serve --host 0.0.0.0 --port 8000
```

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
