# Audit-C｜多轮模型调用、首屏延迟与晨报批量查询优化与验收

2026-12-16 · 窗口 C（性能与成本优化专项）· 独立副本 `parallel-dev/audit-performance`

## 1. 优化背景与根因核实

基于 `work/liupeiyang`（HEAD `8606bc8` + 三轮未提交集成，开工快照树 `e45e4d723b2985b6d540bf22995112003d18caee`），按现有代码在隔离 SQLite 与本机 OpenAI 兼容模拟模型服务上复现审查发现后，确认核心瓶颈如下：

1. **Agent 02 / 05 / 07 规划轮次过多与串行取证**：
   - 三个规划图此前均通过 Pydantic `checks: list[...] = Field(max_length=2)` 限制每轮最多选择 2 个只读工具，提示词引导模型分 2–3 轮串行补证再调用 `finish`，导致常规请求固定产生 3–4 次串行模型调用（历史演示库中位分别约 11.10s、11.68s、11.49s，23 次请求产生 86 次模型调用）。
   - Agent 02 与 Agent 07 的多数工具本质是对 `baseline` 阶段已计算结果的内存投影，但旧规划器缺少基线摘要与提前收口指引，仍反复发起模型轮次并逐项重建数据库 `Session`。
   - Agent 05 的 `baseline_node` 与 `finalize_node` 调用 `snapshot_fingerprint` 时再次执行完整 `collect_ad_baseline`，造成同快照重复查库；图外补算未调用维度亦为串行执行。
2. **Agent 11 经营晨报 N+1 查询风暴**：
   - `morning_brief_graph.py` 四个并行分支内部按 `(store_id, sku_code) × tool` 逐项打开 `Session` 并调用 `facts.read`，在 6 / 26 / 81 组站点-SKU 组合下分别触发 **206 / 806 / 2,456** 次 `SELECT`（与 `AI-audit-20261216/scale.json` 完全吻合）；22 组多站点实销库存组合触发 **753** 次 `SELECT`。
   - `investigate` 节点在无待补查反证项（`options` 为空）的首轮仍会发起一次无效模型调用，且多路补证串行执行。

---

## 2. 改造内容与文件范围（严守窗口 C 分工边界）

本窗口未修改任何窗口 A（业务口径 / `executive_brief/facts.py` / 领域计算）或窗口 B（`core/security.py`、`core/config.py`、`ai/llm.py`、`ai/gateway.py`、`main.py`）负责的公共文件。

| 文件 | 类型 | 改动摘要 |
|---|---|---|
| `backend/app/ai/graphs/perf_runtime.py` | 新增 | 统一 `TimeBudget` 时间预算、严格请求级按 `UserContext` 权限与快照指纹隔离的 `RequestSnapshotCache`、安全并行只读工具调度器 `run_tools_parallel`（MySQL/PG 多线程独立短 `Session` 并发 + 只读脏写校验；SQLite 避免 `NullPool` 文件锁抖动）、扩展规划图层多工具批选 Schema（`checks` 放宽至 4–5 且完全兼容旧单测 Mock）、Agent 05 复用基线的轻量指纹函数 `compute_ad_fingerprint_from_baseline`。 |
| `backend/app/ai/graphs/supplier_evaluation_graph.py` | 修改 | 接入 `TimeBudget` / `RequestSnapshotCache` / `run_tools_parallel` 与 `SupplierBatchPlannerDecision`（单轮最多 5 项独立核查）；补充 `baseline_summary` 支持证据充分时 1 次调用提前收口；纯内存快照投影免建冗余 DB 会话并在 `graph_trace` 显式标注 `[复用同快照]` / `提前收口`；保留最终 `snapshot_recheck` 与所有约束拦截。 |
| `backend/app/ai/graphs/ad_optimization_graph.py` | 修改 | 接入 `AdBatchPlannerDecision`（单轮最多 4 项并行）与 `AdPlannerFinish`；`baseline_node` 与 `finalize_node` 改用 `compute_ad_fingerprint_from_baseline` 消除重复 `collect_ad_baseline` 扫描（漂移时直接复用已查最新基线）；图内与图外补齐维度均经 `run_tools_parallel` 安全调度；保留利润权限隔离、否词小样本保护与漂移重算。 |
| `backend/app/ai/graphs/shipment_eta_graph.py` | 修改 | 接入 `LogisticsBatchPlannerDecision`（单轮最多 5 项并行）与 `baseline_summary` 提前收口；仅对真正查库的 `inspect_transfer_and_replenishment_options` 开启独立只读 `Session`，其余 4 项直接复用已授权同请求快照；补齐 `inspect_node` 的统一 `TimeBudget` 超时截断；保留 `snapshot_recheck`、仓库岗金额脱敏与多票时间线约束。 |
| `backend/app/ai/agents/executive_brief/batch_reader.py` | 新增 | 晨报按域批量预取与权限分组适配层（`sales`、`ads`、`stock`、`eta`、`profit`、`quality`、`progress`），每个并行分支使用独立短只读 `Session`。复用现有领域服务（`sales_diagnosis.metrics`、`AdFacts`、`get_sku_inventory`、`inv_ops.shipments/eta_chart`、`compute_profit_breakdown`），不复制窗口 A 正在修复的业务公式；对零归因销售广告行（`acos_pct is None`，窗口 A 问题 05）与非空售后质量对（窗口 A 问题 07）直接委派给 `facts.read`。 |
| `backend/app/ai/graphs/morning_brief_graph.py` | 修改 | 在 `facts.read` 未被单测 Monkeypatch 时通过 `batch_reader.scan_branch_batch` 按域批量扫描，保留 4 个真实分支名与工具语义；`investigate` 节点在 `options` 为空时直接提前收口跳过无效模型调用，并对多路独立补证使用独立会话并发执行与统一超时控制。 |
| `scripts/benchmark_audit_performance.py` | 新增 | 可重复执行的隔离 SQLite + 本机环回 OpenAI 兼容模拟服务基准脚本（支持快速 `0ms` 与固定延迟 `150ms` 两档、常规 20 轮采样、8 类样本矩阵、6/26/81 空白扩容与 22 组多站点实销库存对照、业务语义逐项一致校验）。 |
| `backend/tests/test_audit_performance_graphs_and_brief.py` | 新增 | 覆盖权限隔离缓存、并行独立会话与超时预算、02/05/07 单轮批选与提前收口、05 去重扫描与漂移复核、07 仓库岗金额隔离、11 批量路径与 `facts.read` 全边缘逐项一致、81 组合降 50%+ SELECT、单分支故障隔离。 |

---

## 3. 优化前后性能基准对照（同机、同数据、隔离 SQLite + 本机模拟 LLM）

> [!NOTE]
> **口径说明**：本轮严格遵守安全要求，未通过百炼 Token Plan 通道发起任何外部模型自动测试。下列延迟与调用次数数据来自隔离 SQLite 与本机环回 OpenAI 兼容模拟服务（完整走通 LangChain `with_structured_output(..., method="function_calling")`、真实提示词、Schema 校验与 HTTP 往返），**不标为真实 Qwen 在线实测**。

### 3.1 Agent 02 / 05 / 07 常规六组基准（每组热身 1 次后连续 20 次请求，共 120 请求/档）

#### 固定延迟档（模拟每次模型往返 150ms，`fixed_150ms`）

| 场景样本 | 请求数 | 均次调用（前→后） | 调用降幅 | 中位耗时 ms（前→后） | 中位降幅 | P95 ms（前→后） | 中位 SQL（前→后） | 错误率 / 回退率 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `agent02_normal`（供应商概览） | 20 | 3.0 → **1.0** | **-66.7%** | 573.8 → **212.5** | **-63.0%** | 662.4 → 250.2 | 28 → 28 | 0% / 0% |
| `agent02_comparison`（3000件/30天三家比选） | 20 | 4.0 → **2.0** | **-50.0%** | 780.8 → **419.0** | **-46.3%** | 871.1 → 444.4 | 59 → 59 | 0% / 0% |
| `agent05_normal`（美国站 SP 浪费与断货） | 20 | 3.0 → **2.0** | **-33.3%** | 576.1 → **392.8** | **-31.8%** | 666.3 → 409.3 | 31 → **26** | 0% / 0% |
| `agent05_overview`（美国站 SP 汇总概览） | 20 | 3.0 → **1.0** | **-66.7%** | 588.2 → **225.2** | **-61.7%** | 620.2 → 258.4 | 31 → **25** | 0% / 0% |
| `agent07_normal`（英国仓常规巡检） | 20 | 4.0 → **1.0** | **-75.0%** | 766.3 → **232.9** | **-69.6%** | 803.8 → 250.9 | 58 → **39** | 0% / 0% |
| `agent07_complex`（A400 补救/运费/A12 对账） | 20 | 4.0 → **2.0** | **-50.0%** | 779.0 → **420.2** | **-46.0%** | 817.4 → 485.1 | 58 → 58 | 0% / 0% |
| **02/05/07 汇总** | **120** | **3.50 → 1.50** | **-57.1%**（目标 ≥30%） | **677.29 → 312.84** | **-53.8%**（目标 ≥25%） | — | — | **0% / 0%** |

#### 快速响应档（模拟模型延迟 `0ms`，剥离网络等待，观察图调度与数据库/序列化开销）

| 场景样本 | 均次调用（前→后） | 中位耗时 ms（前→后） | 降幅 | 中位 DB 耗时 ms（前→后） | 中位 SQL（前→后） |
|---|---:|---:|---:|---:|---:|
| `agent02_normal` | 3.0 → 1.0 | 159.9 → **71.9** | -55.0% | 10.1 → 4.7 | 28 → 28 |
| `agent02_comparison` | 4.0 → 2.0 | 212.7 → **103.8** | -51.2% | 18.4 → 9.4 | 59 → 59 |
| `agent05_normal` | 3.0 → 2.0 | 126.0 → **98.0** | -22.2% | 8.3 → 7.3 | 31 → 26 |
| `agent05_overview` | 3.0 → 1.0 | 128.0 → **65.2** | -49.1% | 8.1 → 5.2 | 31 → 25 |
| `agent07_normal` | 4.0 → 1.0 | 175.3 → **76.1** | -56.6% | 12.1 → 6.8 | 58 → 39 |
| `agent07_complex` | 4.0 → 2.0 | 167.4 → **103.4** | -38.2% | 11.9 → 8.9 | 58 → 58 |
| **02/05/07 汇总** | **3.50 → 1.50** | **163.63 → 87.05** | **-46.8%** | — | — |

### 3.2 Agent 11 经营晨报扩容与多站点实销库存对照

| 样本类型 | 站点×SKU 组合 | SELECT（前→后） | SELECT 降幅 | 中位耗时 ms（前→后） | 证据行数（前/后） | 风险项数（前/后） | 逐项语义一致 |
|---|---:|---:|---:|---:|---:|---:|:---:|
| 空白刊登扩容（5 SKU，含 37 差评高峰） | 6 | 206 → **62** | **-69.9%** | 340.19 → **125.02** | 25 / 25 | 5 / 5 | 完全一致 |
| 空白刊登扩容（25 SKU） | 26 | 806 → **62** | **-92.3%** | 677.24 → **62.22** | 45 / 45 | 5 / 5 | 完全一致 |
| 空白刊登扩容（80 SKU） | 81 | 2,456 → **62** | **-97.5%**（目标 ≥50%） | 2,714.75 → **77.31** | 100 / 100 | 5 / 5 | 完全一致 |
| **多站点实销库存**（US+UK，含真实订单/广告/库存/货件/财务） | **22** | **753 → 69** | **-90.8%** | **766.30 → 84.10** | **96 / 96** | **47 / 47** | **完全一致** |

### 3.3 八类样本验证矩阵与逐项业务语义核对

- **9 组语义对照（02 常规/比选、05 常规/概览、07 常规/复杂、11 6/81 组合与 22 组多站点实销）**：全部 **EXACT_MATCH = True**（数值、可行方案、ACOS/盈亏平衡/覆盖天数、延误新增缺口、证据条数、晨报 `row_ids` 与 `issue_keys` 逐项一致）。
- **八类样本全部达标**：正常、复杂、缺证据（`02` 缺数量返回 `partial`，`05` 无 SB 日报、`07` 深圳仓无活跃货件）、数据变化（`02`/`05`/`07` 并发修改均触发 `snapshot_changed=True` 重核）、非法工具拦截（均安全降级为 `deterministic-fallback` 且 0 写库）、超时与本地 HTTP 503 降级（02/05/07/11 均安全返回降级结果，无无限排队，0 自动草稿）、受限账号（越权 403、`u-us-ads` 隐藏利润与 `inspect_ad_profit_breakeven`、`u-warehouse` 隐藏运价与成本）。

---

## 4. 自动化测试、构建与浏览器验收记录

| 验证项目 | 环境 | 实测结果 |
|---|---|---|
| 隔离基准脚本前后对照 | 独立 SQLite + 本机环回模拟 LLM | **通过**（02/05/07 调用 -57.1%，150ms 中位 -53.8%，0ms 中位 -46.8%；11 81 组合 SELECT -97.5%、多站点实销 22 组合 SELECT -90.8%；9/9 语义完全一致） |
| 隔离 SQLite 专项单测（5 项） | `pytest --noconftest` + 临时 SQLite | **5 passed, 0 failed**（缓存隔离、并行独立会话与超时、11 边缘逐项一致、81 组合降 50%+、单分支故障隔离） |
| 专用 MySQL 专项回归（63 项） | 专用 MySQL 测试库（排队取锁，84.93s） | **60 passed, 3 skipped, 0 failed**（`test_audit_performance_graphs_and_brief.py` 8/8 通过，02/05/07/11/跨模块集成全过；3 项跳过均为在线 Qwen 专项） |
| 专用 MySQL 全量回归（898 项） | `uv run --extra dev --extra milvus pytest -v`（586.86s） | **876 passed, 22 skipped, 0 failed**（22 项跳过均为关闭外部模型/Milvus/配对评估的 opt-in 用例：02/05/07/08 真实 Qwen 6 项、12 场景真实 Qwen 13 项、Milvus 检索评测 2 项、Copilot 配对评测 1 项） |
| 前端构建 | `frontend/` `pnpm.cmd run build` | **通过**（`tsc -b && vite build`，1671 modules，0 错误） |
| 依赖锁校验 | `backend/` `uv lock --offline --check` | **通过**（125 packages） |
| 隔离浏览器验收（Edge 1440 / 390） | 后端 `8143`（独立 SQLite）+ 前端 `5243`（`VITE_API_TARGET=http://127.0.0.1:8143`） | **通过**：1440 与 390 双屏 0 报错、0 水平溢出；覆盖驾驶舱、采购、广告、物流 07（UK A400 缺口 28 件）、AI 工作台 02/05/07/11；11 个 `trace_id` 全部从 `8143` 回查验证；`u-warehouse`/`u-us-ads` 角色菜单隔离与 `403 → 200` 错误恢复通过；52/53 核心业务表指纹完全一致（仅采购页首访自动同步 `handoff_todos`，AI 草稿数维持 0） |

---

## 5. 接口依赖、回退方法与跨窗口合并注意项

### 5.1 接口与契约变化
- **外部 HTTP API 与 12 场景契约零破坏性变更**：保留全部 12 场景名、工具名、`AIScenarioResponse` 字段、RBAC 权限、人工审批、幂等与追踪结构。
- **内部扩展点**：
  - `perf_runtime.py` 新增批选规划 Schema，仅在规划图调用模型时放宽单轮 `checks` 数量，同时完全兼容旧单测对 `invoke_planner_model` / `invoke_logistics_planner` 的 Mock 返回值。
  - `batch_reader.py` 通过 `facts.read is _ORIGINAL_FACTS_READ` 自动兼容单测对 `facts.read` 的 Monkeypatch。

### 5.2 与窗口 A、窗口 B 的合并顺序与集成核验
- **文件零重叠**：窗口 C 仅修改 `ai/graphs/{supplier_evaluation,ad_optimization,shipment_eta,morning_brief}_graph.py`，新增 `ai/graphs/perf_runtime.py`、`ai/agents/executive_brief/batch_reader.py`、测试、基准脚本与本文档，与窗口 A、B 无直接文件冲突。
- **推荐合并顺序**：**A → B → C**（或 B → A → C）。
- **合并后最小集成核对**：
  1. 重跑窗口 A 的全部业务口径反例（FBM 混入 FBA、英国销量污染美国仓、正花费零归因销售广告风险、37 条差评高峰、余额缺失 07），确认经窗口 C 批量路径与规划图后全部通过（`batch_reader.py` 已针对零归因广告行与非空质量对直接委派 `facts.read`，并直接调用现有领域服务）。
  2. 如窗口 A 在 `executive_brief/facts.py` 新增了需要批量预取复用的纯风险判断辅助函数，可在合并后将 `batch_reader.py` 中对应 `emit` 逻辑进一步收拢为调用该公共函数。
  3. 核对窗口 B 新增的模型调用计量与审计字段在单轮并选/提前收口/503 降级路径下计数准确、不串账。

### 5.3 回退方法
- 在合并仓库上执行 `git apply -R Audit-C.patch` 即可完整还原 4 个图文件并移除新增性能模块、基准脚本、测试与文档；或在开发副本中使用开工快照树 `e45e4d723b2985b6d540bf22995112003d18caee` 对比恢复。

### 5.4 未验证项与后续上线前实测建议
- 本轮按合规要求未通过百炼 Token Plan 发起真实外部 Qwen 请求，所有延迟数据均基于本机模拟服务。
- 上线前切换到企业正式支持后端调用的模型服务后，需在真实网络与真实 MySQL 并发负载下补测：
  1. 真实 Qwen 模型在 02 / 05 / 07 单轮并选与提前收口下的实际平均调用次数、端到端中位/P95 延迟与 Token 消耗；
  2. 真实 MySQL 并发下 Agent 11 晨报 81+ 组合的长尾查询时延与连接池占用。

---

## 6. 复现命令（独立副本 PowerShell）

```powershell
# 1. 隔离 SQLite + 本机模拟 LLM 基准测试（不触碰外部模型与共享库）
Set-Location D:\Projects\crossborder-ecom\parallel-dev\audit-performance\backend
$env:PYTHONUTF8 = '1'
.\.venv\Scripts\python.exe ..\scripts\benchmark_audit_performance.py --out ..\benchmark-out.json --iters 20 --delay-ms 150

# 2. 前端构建
Set-Location D:\Projects\crossborder-ecom\parallel-dev\audit-performance\frontend
pnpm.cmd run build

# 3. 专用 MySQL 后端全量测试（仅本进程关闭外部模型与定时任务，排队取锁）
Set-Location D:\Projects\crossborder-ecom\parallel-dev\audit-performance\backend
$env:PYTHONUTF8 = '1'
$env:DASHSCOPE_API_KEY = ' '
$env:REDIS_URL = ' '
$env:RAG_BACKEND = 'local'
$env:RAG_WARMUP_ENABLED = 'false'
$env:BRIEF_USER = ''
$env:AI_RATE_LIMIT_PER_MINUTE = '600'
uv run --extra dev --extra milvus pytest -v
```
