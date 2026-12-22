# Agent 10 运行框架与双窗口集成交接

2026-12-21 · 窗口 A（运行框架与唯一集成负责人） · 基线 `work/liupeiyang` / `551e814`

**状态说明**：窗口 A 的 Agent Harness 运行框架已实现，并已完成对窗口 B（`B_READY_FOR_INTEGRATION`）全部三个上下文与证据接口的真实接线。当前仅完成静态源码审阅、导入依赖核对与差异检查，**所有测试、构建、模型调用、接口验证与服务启动均尚未运行（待验证）**。

---

## 1. 交付文件与职责清单

### 窗口 A 新增/修改文件（严格遵循文件所有权）

| 文件 | 类型 | 职责说明 |
|---|---|---|
| [backend/app/ai/runtime/\_\_init\_\_.py](../backend/app/ai/runtime/__init__.py) | 新增 | 导出 Agent Harness 运行框架公共组件 |
| [backend/app/ai/runtime/runner.py](../backend/app/ai/runtime/runner.py) | 新增 | 请求级 `ExecutionBudget`、`ReadDeduplicator`、`build_read_signature`、`verify_user_scope`、`is_fixed_condition_plan` 与 `HarnessRunner` |
| [backend/app/ai/copilot/orchestrator.py](../backend/app/ai/copilot/orchestrator.py) | 修改 | 接入 `HarnessRunner` 统一控制普通多步与 `_planned` 计划执行；真实接入窗口 B 三个接口并移除重复的 `_history` / `_observations` 实现 |
| [backend/tests/test_agent10_harness.py](../backend/tests/test_agent10_harness.py) | 新增 | Harness 预算、去重、白名单、固定条件推进、seed 升级、异常/超时与部分结果保留单元测试（尚未运行） |
| [backend/tests/test_agent10_context_integration.py](../backend/tests/test_agent10_context_integration.py) | 新增 | 双窗口联合集成测试：主场景单轮条件分支、三轮库存追问与换站、提议单次消费、懒加载复用、权限/歧义/兼容路径验证（尚未运行） |
| [docs/Agent10-Harness交接.md](./Agent10-Harness交接.md) | 新增 | 本交接与集成报告文档 |

### 窗口 B 已接入模块（原样保留，A 未改动）

- [backend/app/ai/copilot/context_builder.py](../backend/app/ai/copilot/context_builder.py)：`build_planner_payload`、`resolve_stock_context`
- [backend/app/ai/copilot/observations.py](../backend/app/ai/copilot/observations.py)：`project_observations`
- 交接基准：[docs/Agent10-上下文交接.md](./Agent10-上下文交接.md)（已核对 `B_READY_FOR_INTEGRATION` 与三个函数签名及约束）

---

## 2. Agent 10 三条执行路径与接线映射

1. **规则直达 / 确定性路径**（`gateway._execute_scenario` → `copilot_graph.run_agent_10` → `orchestrator._dispatch` 前置守卫与 `_execute`）：
   - 保持显式 NL2SQL、脏会话检查、唯一一次 `offers.take` 与 `_confirm`、显式菜单、执行记录 `_trace`、称呼与长期记忆管理、手册直达、`business_analysis`、`stock_followup` 多商品清单追问、`site_summary`、`answer_modes.direct_reader` / 单聚合 SQL、离线回退与跨币种拒答，不被新路径截获。
   - **单品库存追问接入点**：在 `business_analysis`、`parse_rule` 与 `stock_followup` 之后、旧 Redis 单品直达之前，对存在会话历史、短期状态或页面筛选的短库存追问调用 `resolve_stock_context`；对全新会话无历史/无页面筛选的裸指代（如 `查一下这个商品的库存`），保留规划路由并在 `action.tool == "stock"` 执行前再次校验 `resolve_stock_context`，兼顾已有回归测试与防误查约束。
   - **服务端业务校验（`_validate_stock_bindings`）**：绝不直接信任 `bindings`。依次执行 `permission_error`、库存模块与授权仓库校验、`user.require_store_access` / `user.require_warehouse_access`、`SKU` 存在性、`CatalogScope.require_sku`、目标站点 `Listing` 存在性以及 `markets.serves` 仓库服务范围校验；换站时不回填旧仓库，且显式使用分仓问法防止旧短期状态二次带入失效仓库。
2. **普通多步 / 单步模型循环**（`orchestrator._dispatch` 主循环）：
   - 通过单一懒加载函数 `load_turns()` 读取一次 `chat_history.recent_context`，复用至 `stock_followup`、`resolve_stock_context` 和 `build_planner_payload`。
   - 调用 `build_planner_payload` 组装首次规划输入，移除原 `_history` 与手工 payload 拼接代码。
   - 为请求创建唯一的 `HarnessRunner(budget=ExecutionBudget(seconds=32.0, max_reads=MAX_READS), allowed_readers=READERS)`，复用 `perf_runtime.TimeBudget` 与当前 `meter.active`（不重建 `meter.Request`），通过 `runner.execute_read` 统一执行白名单、身份字段拦截、请求级去重、步数预算、异常回滚与权限复核。
   - 观察投影统一调用 `project_observations(result, len(results))`，移除原 `_observations`。
   - 单读结果经 `replan` 升级为计划时，复用同一个 `runner`、`seed_args` 并传入 `seed_recorded=True`，不重跑首步、不重复扣减 `reads_used`。
3. **计划图执行路径**（`orchestrator._planned` → `HarnessRunner.run_planned` + `task_plan.Plan`）：
   - 直接复用 `Plan` 负责 DAG 依赖、原文引用校验与 `conditions.Rule` 三态条件评估（条件引擎继续直接读取 `plan.outputs[t.gate].stock_levels`，绝不解析投影文本或展示摘要）。
   - `seed` 首步观察与所有任务观察统一调用 `project_observations`。
   - **跳过多余模型调用的严格等价边界**：仅在 `is_fixed_condition_plan(plan)` 成立（`plan.condition` 非空、`plan.tasks` 已通过校验、无 `uncovered` 目标、单一库存门控任务且所有其余任务均为仅依赖该库存任务的完整分支）时：
     - `can_auto_advance`：库存步骤为 `answered` 且无 `missing_items`、条件已得出确定真假（非 `None`）、唯一就绪门控分支且无其他 `pending` 任务时，跳过多余的下一步 `next` 模型调用；推进前仍强制执行 `verify_user_scope`、时间/步数预算、`Plan.arguments`、去重与完整工具验权。
     - `can_auto_finish`：纯固定条件计划已无就绪与未决任务、无 `uncovered`、且所有已执行分支均为 `answered` 无缺项（或因条件不成立/未知/受阻未触发分支）时，跳过多余的收尾 `finish` 模型调用；结束前仍强制执行 `verify_user_scope`。
     - 凡非条件计划、存在 `uncovered`、库存或分支返回 `partial` / 缺项、或包含条件外独立任务时，均**保留原 `_ask` 调用**，并在代码原因字符串中明确标注。

---

## 3. 静态审阅核对清单

| 检查项 | 核对结果 | 说明 |
|---|---|---|
| 新代码真实接入 | 已核对 | `ExecutionBudget`、`ReadDeduplicator`、`verify_user_scope`、`is_fixed_condition_plan`、`HarnessRunner` 与窗口 B 的 `build_planner_payload`、`resolve_stock_context`、`project_observations` 均已接入真实执行链路，无死代码或占位实现 |
| 重复逻辑与循环导入 | 已核对 | 已删除 `orchestrator.py` 中的 `_history` 与 `_observations`；`runtime/runner.py`、`copilot/observations.py`、`copilot/context_builder.py` 均不导入 `orchestrator`，依赖为无环 DAG |
| 一次性提议消费 | 已核对 | `_dispatch` 入口仅调用一次 `offers.take`；`_confirm` 直接调 `execute` 不重入 `_dispatch`；B 模块与 `runner.py` 均不接触 `offers.take` 或 Redis |
| 去重粒度与重复调用 | 已核对 | `build_read_signature` 包含 `scope_key(user)`、`tool`、规范化 `question`、`sku_code`、`store_id`、`warehouse_id`、`sales_window_days`、`query_mode` 及全部非空扩展筛选字段，不同仓/站/窗口/筛选不会误判重复；单轮主场景库存仅查 1 次、纯固定条件计划模型调用由 3 次收敛为 1 次（待实测确认） |
| 异常处理与部分结果保留 | 已核对 | `PermissionError` 与 `denied` 响应立即上抛/返回，绝不吞掉或伪装为 0；工具超时/连接/运行异常时回滚会话并复核 `verify_user_scope`，仅在当前授权仍有效时保留已完成证据并标 `partial` |
| 接口与业务兼容性 | 已核对 | 未改数据库结构、依赖、前端、API 路径、`AIScenarioResponse` 字段结构、`【演示数据】` 标识及 `stock_levels` 序列化排除；未改其他业务域模块及窗口 B 文件 |

---

## 4. 未验证项与已知风险

1. **所有测试均尚未运行**：按共享约定，本轮未运行 `pytest`、前端构建、模型调用、数据库操作或服务启停，上述行为均为静态审阅结论，状态保持“待验证”。
2. **`cover_days` 取整口径争议（沿用现状未单方修改）**：`domains/inventory/operations.py` 中 `balance_row` 对 `cover_days` 保留 1 位小数（如实际 `6.99` 天展示为 `7.0` 天），`conditions.py` 直接比较传入字段。本轮未修改库存计算与条件比较口径，需在业务确认原值/展示值口径后再决定是否统一调整。
3. **固定条件计划跳过的 `copilot_highlights` 差异**：纯固定条件计划在 `can_auto_finish` 生效时跳过收尾 `finish` 模型调用，`copilot_highlights` 为空列表（前端 `ExecutionDetails.tsx` 按可选字段渲染，主体摘要与 `copilot_plan` 完整保留）。若后续业务要求固定条件计划也必须输出模型提炼高亮，可仅保留 `can_auto_advance` 而关闭 `can_auto_finish`。
4. **跨轮换站目标 SKU 在目标站点无库存记录的行为**：演示数据中 `SKU-A100` 仅在美国站刊登（换英国在 `_validate_stock_bindings` 明确澄清无英国站刊登）；`SKU-A300` 在英美双站有刊登但初始无英国仓库存行（换英国后 `get_sku_inventory` 按 `markets.serves` 排除美西仓，返回 `partial` 并提示“未查到可用的库存记录”，不返回美西仓也不伪造 0 件）。待实测核对页面展示文案是否满足演示预期。
5. **全新会话裸指代短语的边界**：对 `turns`、`last` 与页面筛选全空的新会话，如 `查一下这个商品的库存` 为保持既有回归用例 `test_copilot_inventory_phrasing.py::test_uncertain_name_never_lists_everything` 兼容，仍先经规划器再由 `resolve_stock_context` 拦截澄清；这意味着该极少数冷启动场景仍会触发一次规划调用，随后零工具调用返回澄清。

---

## 5. 推荐验收命令（获明确测试授权后由窗口 A 统一执行）

```powershell
cd D:\Projects\crossborder-ecom\group_liupeiyang_cross_border\backend

# 1. 本轮新增的 Harness、上下文与集成测试
uv run pytest -v tests/test_agent10_harness.py tests/test_agent10_context_builder.py tests/test_agent10_observations.py tests/test_agent10_context_integration.py

# 2. Agent 10 核心回归（调度器、条件分支、库存口语追问、提议确认、历史与路由）
uv run pytest -v tests/test_copilot_orchestrator.py tests/test_copilot_conditions.py tests/test_copilot_inventory_phrasing.py tests/test_copilot_demo_router.py tests/test_copilot_answer_modes.py tests/test_inventory_followup.py tests/test_chat_history.py tests/test_agent10_nl2sql.py

# 3. 静态检查差异与代码格式（不改文件）
git status --short
git diff --stat
git diff --check
```

---

## 6. V3.0 代码审查修复专章（2026-12-21）

依据 [04-代码审查与回归用例.md](../../02-汇报与资料/Agent10-双窗口/04-代码审查与回归用例.md) 对实际源码进行了逐行独立核实，确认窗口 A 侧三项审查问题（P1-01、P1-02、P2-03）及一处关联焦点词问题均成立，已完成修复与回归测试代码补齐（**仍未执行任何测试、构建、模型调用、数据库或服务操作**）。

### 6.1 P1-01：固定条件计划完整性与语义匹配修复

- **核实根因**：
  1. [task_plan.py](../backend/app/ai/copilot/task_plan.py) 原 `Plan.uncovered()` 仅检查 6 个关键词且按全计划工具集合消除缺项，无法识别 `restock`/`ads`/`profit`/`returns`/`logistics` 等遗漏目标，也会被另一分支的同类工具掩盖（如 `yes`/`no` 均为 `sales`）。
  2. `_grounded()` 为支持诊断取证允许 `sales`/`stock` 引用“补货”，原 `is_fixed_condition_plan()` 未区分“直接目标匹配”与“诊断前置借用”，且将 `uncovered() == []` 直接当成完整性证明，导致“查销量并测算补货”漏掉补货、工具误选 `sales` 或“否则”分支丢弃 `近 14 天` 时间范围时仍可能触发自动推进/自动收尾并误报 `answered`。
- **修复方案**：
  - 在 [task_plan.py](../backend/app/ai/copilot/task_plan.py) 新增 `extract_periods()`、`direct_tool_match()`、`clause_domains()` 与 `_benign_residual()`，基于既有 `SIGNALS`/`TOOLS` 升级 `Plan.uncovered()` 为按 `scope`/`yes`/`no` 分条款独立校验（不再跨分支相互掩盖，同时识别 SQL 聚合对子句域的合法覆盖与工具-目标语义错配）。
  - 新增封闭式证明 `Plan.condition_integrity()`，由 [runner.py](../backend/app/ai/runtime/runner.py) 的 `is_fixed_condition_plan()` 调用。仅在同时满足以下条件时才允许固定条件确定性推进/收尾：
    1. 条件门控来源唯一（唯一 `stock` 无前置依赖，其余任务仅依赖该 `stock` 且每非空分支严格 1:1 原子任务）；
    2. 全条款（含 `include_all_branches=True`）无遗漏目标；
    3. `scope`、`yes`、`no` 均不含复合连接词、不存在实质性原文残余；
    4. 每条分支仅对应单一业务域，工具与目标直接匹配（排除诊断借用）；
    5. 原文引用未丢失 SKU、仓库、店铺及时间窗口（如 `近 14 天`）。
  - 凡无法证明等价者均保留原 `_ask` 补查；若最终仍有未解决目标，统一返回 `answer_status="partial"`、`missing_items` 与 `stop_code="partial_completed"`，绝不误报 `answered`/`completed`。

### 6.2 P1-02：统一绝对时间预算与全边界复核修复

- **核实根因**：
  1. [runner.py](../backend/app/ai/runtime/runner.py) 的 `execute_read()` 仅校验读步数与去重，未在工具启动前复核绝对截止时间；`_ask` 返回后、参数绑定与权限核对后、非法计划单读恢复前也缺少截止时间复核。
  2. [orchestrator.py](../backend/app/ai/copilot/orchestrator.py) 中 `_dispatch` 在无已完成结果且时间预算耗尽时，仍会进入原问题 `execute(...)` 兜底路径，可能触发新的工具或模型调用。
- **修复方案**：
  - `_dispatch` 入口通过 `_create_budget()` 创建唯一 `ExecutionBudget` 绝对截止时间，贯穿 `_dispatch` 与 `_planned`，子步骤绝不重建总预算。
  - 在模型调用前、模型返回后、参数绑定与权限核对后、每次新工具启动前（`execute_read` 硬守卫）、非法计划恢复前以及普通路径无结果兜底前均复核 `budget.time_exhausted()`；一旦超时立即停止，禁止启动新读取、新模型调用或兜底执行；已完成结果仅在 `verify_user_scope` 通过后以 `partial` 保留。
  - 显式区分停止码：`time_budget`、`model_budget`、`read_budget`、`tool_timeout`、`tool_error`、`model_unavailable`；继续向支持超时的下游调用（`_ask`）传递剩余超时上限。
  - **边界说明**：协作式边界检查用于阻止超时后继续发起新调用，不伪装成能够强行抢占中断已进入阻塞态的同步进程内工具。

### 6.3 P2-03：异常停止状态一致性与脱敏审计修复

- **核实根因**：
  1. 原 `can_auto_finish()` 放行了 `stock_step.status == "blocked"` 且只检查 `tid in plan.outputs` 的分支；命中分支超时未产出输出时被误判为可自动收尾，覆盖内部停止码为 `completed` 并在轨迹写出“已完成”，而响应却是 `partial`。
  2. `HarnessRunner` 的停止原因、步骤数、实际工具调用次数、去重次数、自动推进次数和耗时仅停留在 `PlannedOutcome`，未写入对外的脱敏轨迹。
- **修复方案**：
  - 收紧 `can_auto_finish()`：仅当库存步骤为 `answered` 无缺项、条件结论明确（`True`/`False`）、且所有分支均处于 `answered`（无缺项）或条件不成立的正常 `skipped` 时才返回 `True`；单独以 `_is_condition_unknown()` 处理条件未知状态（`condition_unknown` + `partial`）。
  - 新增 `_resolve_final_stop()` 统一收敛最终 `StopCode`，确保存在任何失败、阻塞、超时、预算耗尽、条件未知或未覆盖目标时绝不会记为 `completed`；条件不成立的正常跳过仍准确记为 `completed` + `answered`。
  - 新增脱敏结构 `HarnessAudit`（[runner.py](../backend/app/ai/runtime/runner.py)）并导出于 [\_\_init\_\_.py](../backend/app/ai/runtime/__init__.py)，在 `PlannedOutcome.audit` 与 `graph_trace`（`node="harness_summary"`）中记录：停止原因、步骤记录数、实际工具调用次数、去重跳过次数、确定性自动推进/收尾次数（明确区分实际观测模型调用与实际发生的确定性跳过，不虚构节省量）与框架耗时；禁止输出内部签名、用户权限、敏感参数或原始输入。

### 6.4 关联小修与窗口 B 协作状态

- **A 侧库存追问覆盖焦点词修正**：审查发现 [orchestrator.py](../backend/app/ai/copilot/orchestrator.py) 中 `_stock_context_question()` 原拼接的 `可售库存和现货覆盖天数` 未命中 [facts.py](../backend/app/ai/copilot/facts.py) 的 `focus="cover"` 判断，已修正为 `可售库存还够卖几天`（保留后续接入窗口 B 结构化指标字段的清晰入口）。
- **窗口 B 状态核对**：本次收口前核查 [Agent10-上下文交接.md](./Agent10-上下文交接.md)，尚未出现 `B_FIX_READY_FOR_INTEGRATION` 标记（窗口 B 正在修改其负责文件）。按约定未修改窗口 B 任何文件，也未引入不存在的接口或假实现；待窗口 B 交付 `B_FIX_READY_FOR_INTEGRATION` 后，由窗口 A 核对新指标/时间窗口字段并在 `_execute_stock_context` / `_stock_context_question` 完成最终接线。

### 6.5 本次修复修改文件与新增回归用例

| 文件 | 变更内容 |
|---|---|
| [backend/app/ai/copilot/task_plan.py](../backend/app/ai/copilot/task_plan.py) | 新增 `extract_periods`/`direct_tool_match`/`clause_domains`/`_benign_residual`、`Plan.condition_integrity()`，升级分条款 `Plan.uncovered()` |
| [backend/app/ai/runtime/runner.py](../backend/app/ai/runtime/runner.py) | `is_fixed_condition_plan` 接入完整性证明；全边界 `time_budget` 守卫；扩展 `StopCode`（区分 `tool_timeout`/`tool_error`/`partial_completed`/`time_budget`/`model_budget`/`read_budget`）；收紧 `can_auto_finish` 与 `_resolve_final_stop`；新增 `HarnessAudit` 与脱敏 `harness_summary` 轨迹 |
| [backend/app/ai/runtime/\_\_init\_\_.py](../backend/app/ai/runtime/__init__.py) | 导出 `HarnessAudit` |
| [backend/app/ai/copilot/orchestrator.py](../backend/app/ai/copilot/orchestrator.py) | `_dispatch` 共享单一 `_create_budget()` 绝对截止时间；模型返回后与参数核对后复核截止时间；超时禁走原问题兜底；多步/单步路径统一附加脱敏 `harness_summary` 轨迹；修正 `_stock_context_question` 覆盖焦点短语 |
| [backend/tests/test_agent10_harness.py](../backend/tests/test_agent10_harness.py) | 新增 P1-01（复合分支漏补货/补查恢复、错工具、丢时间窗口、同工具双分支）、P1-02（模型返回后超时、执行前超时、首轮超时禁恢复）、P2-03（命中分支超时、库存受阻、审计脱敏）单元测试 |
| [backend/tests/test_agent10_context_integration.py](../backend/tests/test_agent10_context_integration.py) | 新增 P1-01/P1-02/P2-03 端到端 `/api/ai/chat` 回归用例（均尚未运行） |

### 6.6 仍需验证项与剩余风险

1. **所有测试均尚未执行**：上述新增单元测试与端到端回归用例、既有 Agent 10 全套回归均需获测试授权后运行核验。
2. **窗口 B 二轮修复待接线**：窗口 B 完成指标/时间窗口继承与库存投影修复并写入 `B_FIX_READY_FOR_INTEGRATION` 后，仍需窗口 A 在 `orchestrator.py` 接入新字段并补齐“双站点可比较库存（如构造英国仓实有余额）”的指标继承集成测试。
3. **同步工具不可抢占边界**：若单个同步数据库/业务工具自身阻塞耗时超过总预算，框架仅能在该同步调用返回后的下一个边界阻止后续调用，无法从外部强杀正在执行的同步函数。
4. **`cover_days` 取整口径**：继续按主窗口安排保持原状，未在本轮修改。

---

## 7. V3.0 最终双窗口集成收口（2026-12-21）

已核实窗口 B 最新 [docs/Agent10-上下文交接.md](./Agent10-上下文交接.md) 末尾存在 `B_FIX_READY_FOR_INTEGRATION` 标记，并结合双窗口全部实际改动完成 V3.0 最终接线与静态代码审阅。**本次仍未执行测试、构建、模型调用、数据库操作或服务启动，未提交、未推送、未修改任何窗口 B 负责的文件。**

### 7.1 窗口 A 本轮最终接线变更

| 文件 | 变更说明 |
|---|---|
| [backend/app/ai/copilot/orchestrator.py](../backend/app/ai/copilot/orchestrator.py) | 1. 切换单品库存追问入口至 `resolve_stock_request` 与 `StockMetric`；<br>2. `_execute_stock_context` 校验 `isinstance(active_metric, StockMetric)`，通过 `_validate_stock_bindings` 复核权限、SKU、`CatalogScope`、目标店 `Listing` 与仓库服务关系，新增**目标站点对应多个海外履约仓时明确澄清**（不取首仓代替用户选择），并在执行前复核 `request_budget.time_exhausted()`；<br>3. 清理 `active_metric`/`_stock_metric`/`sales_window_days` 后向 `copilot_graph._execute` 透传进程内原始 `StockMetric` 枚举实例（避免重新加载旧 Redis 短期筛选），仅在 `sales_window_days is not None` 时透传覆盖窗口；<br>4. `_stock_context_question` 改为依据 `active_metric` 枚举直接生成路由文案（含 `AVERAGE_AGE` → `"库存和平均库龄"` 避免落入 `movements`），不再从“换英国呢？”反向猜测指标；<br>5. `_clarify_stock_context` 补齐 `sales_window_days` 与 `active_metric` 澄清文案；`has_page_scope` 纳入 `sales_window_days` 与 `active_metric`；<br>6. 单请求内最多调用一次 `resolve_stock_request`（对冷启动无上下文裸指代通过 `deferred_stock_candidate` 复用同一解析结果），并在 `resolve_stock_context` 轨迹中记录脱敏后的指标/窗口来源及失效字段名 |
| [backend/tests/test_agent10_context_integration.py](../backend/tests/test_agent10_context_integration.py) | 新增 4 组 V3.0 双窗口联合集成回归用例（未运行）：<br>- `test_v3_three_turn_metric_and_window_inheritance_across_site_switch_with_uk_balance`（A300 美西仓 → 近 14 天覆盖 → 换英国继承 `COVERAGE_DAYS`+14 天并清美西仓 → 切换 `AVERAGE_AGE` 丢弃 14 天窗口 → 换美国继承 `AVERAGE_AGE` 并清英国仓）；<br>- `test_v3_inbound_sku_switch_and_window_conflict_clarification`（在途指标跨 SKU 切换保留、页面与问题窗口冲突澄清、不支持 21 天窗口澄清）；<br>- `test_v3_domestic_stock_pool_and_inspection_structured_observations`（深圳国内仓 `A_LOCAL` 投影“现货覆盖不适用”、待检查询 `inventory_balances` 结构化 `待检/次品/预留` 投影及 `stock_levels` 不外泄、待检后“哪些还有次品或预留？”保仓追问）；<br>- `test_v3_no_duplicate_stock_context_resolution_in_single_request`（验证冷启动与常规路径单请求最多调用一次 `resolve_stock_request`） |

### 7.2 十项重点核查结论（静态源码逐行核实）

| # | 核查项 | 静态结论 | 代码核实位置 |
|---|---|---|---|
| 1 | 新增业务指标上下文字段是否真实接入查询执行 | **已接通** | `orchestrator.py`（`_execute_stock_context` / `_stock_context_question` / `_clarify_stock_context`）→ `copilot_graph.py`（`_execute` / `run_erp_tools`）→ `facts.py`（`_STOCK_FOCUS` / `stock_display`） |
| 2 | 换站点时是否保留有效指标并清除旧仓库 | **已接通** | `context_builder.py`（`_previous` 清除 `warehouse_id` 并记入 `invalidated`）+ `orchestrator.py`（`_validate_stock_bindings` 核验目标店 `Listing` 与海外仓唯一性，`_execute_stock_context` 透传 `StockMetric` 屏蔽旧 Redis 筛选） |
| 3 | 时间窗口是否正确继承与失效 | **已接通**（附 1 项 B 侧轻观察） | `context_builder.py`（仅 `COVERAGE_DAYS` 允许 7/14/30 天，冲突澄清，换 SKU/换指标失效）+ `orchestrator.py`（仅非 `None` 透传 `sales_window_days`）+ `copilot_graph.py`（仅 `COVERAGE_DAYS` 传给 `get_sku_inventory`） |
| 4 | 国内中转仓和海外仓是否正确区分 | **已接通** | `observations.py`（`stock_level` 保留 `stock_pool`，`A_LOCAL` 投影“国内中转，现货覆盖不适用”）+ `facts.py`（`stock_lead` 区分 `A_LOCAL`/`B_FBA`）+ `orchestrator.py`（`_validate_stock_bindings` 排除 `local_cn` 计算海外仓数量） |
| 5 | 待检、预留、次品库存是否进入结构化证据 | **已接通**（附 1 项 B 侧轻观察） | `operations.py`（`Query.record(..., balance=row)` 组装 `stock_level(balance, inspection=True)`）+ `observations.py`（优先投影 `待检/次品/预留` 并保留固定来源）+ `schemas.py`（`stock_levels` 保持 `exclude=True`） |
| 6 | 执行预算耗尽后是否停止新的查询 | **已接通** | `orchestrator.py`（`_create_budget()` 单一绝对截止时间贯穿 `_dispatch`、`_execute_stock_context` 与 `_planned`）+ `runner.py`（模型调用前后、参数绑定后、`execute_read`、非法计划恢复前与无结果兜底前全边界拦截） |
| 7 | 自动推进是否会遗漏用户业务目标 | **已防护** | `task_plan.py`（`Plan.condition_integrity()` + 分条款 `Plan.uncovered()` + `direct_tool_match()` + `extract_periods()`）+ `runner.py`（无法证明完整原子等价时保留模型补查，缺项返回 `partial`） |
| 8 | 部分完成、失败和预算耗尽的状态是否一致 | **已一致** | `runner.py`（收紧 `can_auto_finish`、独立 `_is_condition_unknown`、`_resolve_final_stop` 统一收敛 `StopCode` 与 `answer_status`，输出脱敏 `HarnessAudit` / `harness_summary`） |
| 9 | 是否保留原有权限、隐私及审批边界 | **已保留** | 全链路保留 RBAC、`CatalogScope`、`markets.serves`、`verify_user_scope`、敏感文本过滤、`stock_levels` `exclude=True`、脱敏审计与人工审批边界；只读补货不生草稿；未改 DB/API/前端 |
| 10 | 是否存在重复上下文构建、重复执行和重复消费提议 | **已消除** | `offers.take` 仅 `_dispatch` 入口调用 1 次；`chat_history.recent_context` 经 `load_turns()` 单次懒加载；`resolve_stock_request` 单请求最多调用 1 次（冷启动借 `deferred_stock_candidate` 复用）；`ReadDeduplicator` 拦截请求内重复读取；`seed_recorded=True` 避免首步重算 |

### 7.3 窗口 B 模块静态协同观察（仅记录，A 未修改 B 文件）

经只读审阅窗口 B 代码，两窗口整体契约兼容、无阻塞性缺陷，记录两处边界行为供 B / 评审参考：

1. **[backend/app/ai/copilot/context_builder.py](../backend/app/ai/copilot/context_builder.py)（约 L194、L392）**：`_prior_goal()` 会从上轮 `CopilotStock.window` 收集 `prior_windows`，无论上轮 `active_metric` 是否为 `COVERAGE_DAYS`（例如首轮问可用库存“查 SKU-A100 在美西仓的库存”默认记录了 `window=7`）。当次轮问“它还够卖几天？”未显式指定天数时，`resolve_stock_request` 会返回 `sales_window_days=7, window_source="previous_turn"` 而非 `(None, None)`。在默认 7 天口径下工具结果等价，但语义上首轮并未指定覆盖窗口；建议后续若需更严格区分，可在 `_prior_goal()` 中仅当上轮主指标为 `COVERAGE_DAYS`（或旧记录回退）时才导出 `prior_windows`。
2. **[backend/app/ai/copilot/operations.py](../backend/app/ai/copilot/operations.py)（约 L194、L207）**：待检组合追问 `_INSPECTION_FOLLOW` 使用 `re.fullmatch`，可准确匹配“哪些还有次品和预留？”“哪几款还有次品或预留？”等短句，但带显式名词或前缀的变体（如“哪些商品还有次品和预留？”“其中哪些还有次品和预留？”）不会命中该追问快捷复用。建议后续按需放宽主体可选词，同时维持现有 `Query.validate` 复核边界。

### 7.4 全量变更文件清单（双窗口总览）

- **窗口 A 修改/新增（7 个文件，均在 A 所有权内）**：
  - `backend/app/ai/runtime/__init__.py`（新增）
  - `backend/app/ai/runtime/runner.py`（新增）
  - `backend/app/ai/copilot/orchestrator.py`（修改）
  - `backend/app/ai/copilot/task_plan.py`（修改）
  - `backend/tests/test_agent10_harness.py`（新增）
  - `backend/tests/test_agent10_context_integration.py`（新增）
  - `docs/Agent10-Harness交接.md`（新增/更新）
- **窗口 B 修改/新增（9 个文件，A 全程只读未改动）**：
  - `backend/app/ai/copilot/context_builder.py`（新增）
  - `backend/app/ai/copilot/observations.py`（新增）
  - `backend/app/ai/copilot/facts.py`（修改）
  - `backend/app/ai/copilot/operations.py`（修改）
  - `backend/app/ai/graphs/copilot_graph.py`（修改）
  - `backend/app/ai/schemas.py`（修改）
  - `backend/tests/test_agent10_context_builder.py`（新增）
  - `backend/tests/test_agent10_observations.py`（新增）
  - `docs/Agent10-上下文交接.md`（新增/更新）

### 7.5 未验证风险与建议测试范围

#### 未验证风险

1. **全量测试尚未运行**：双窗口全部新增单元测试、联合集成测试与既有 Agent 10 回归套件均尚未执行，所有结论基于静态代码追踪，需在获得测试授权后实测确认。
2. **同步工具不可抢占中断**：`ExecutionBudget` 属于协作式全边界守卫，可在时间预算耗尽后禁止启动新模型调用、新工具查询与兜底读取，但无法强行中止已阻塞在单次同步数据库/工具调用内部的线程。
3. **`cover_days` 取整口径**：按主窗口分工未在本轮修改（保留 1 位小数展示与现有比较口径）。
4. **纯固定条件计划确定性收尾的 `copilot_highlights`**：`can_auto_finish` 跳过收尾模型调用时 `copilot_highlights` 为空列表（前端可选展示，不影响 `summary`、`evidence`、`copilot_plan`）；若产品要求固定条件计划也必须输出模型提炼高亮，可仅保留 `can_auto_advance`。
5. **换站无余额与多海外仓边界**：演示库中 `SKU-A300` 虽有英国站刊登但默认无英国仓余额（实查返回 `partial` 不漏美西仓、不造 0）；当目标站点存在多个授权海外履约仓时，`_validate_stock_bindings` 将主动澄清要求指定具体仓库，需在实测时确认多仓测试数据下的提示文案符合预期。

#### 建议测试范围（获授权后按序执行）

```powershell
cd D:\Projects\crossborder-ecom\group_liupeiyang_cross_border\backend

# 1. V3.0 双窗口新增测试（Harness、上下文构建、结构化证据、全链路集成）
uv run pytest -v tests/test_agent10_harness.py tests/test_agent10_context_builder.py tests/test_agent10_observations.py tests/test_agent10_context_integration.py

# 2. Agent 10 核心历史回归（调度、条件、库存口语、路由、回答模式、追问、历史、NL2SQL）
uv run pytest -v tests/test_copilot_orchestrator.py tests/test_copilot_conditions.py tests/test_copilot_inventory_phrasing.py tests/test_copilot_demo_router.py tests/test_copilot_answer_modes.py tests/test_inventory_followup.py tests/test_chat_history.py tests/test_agent10_nl2sql.py

# 3. 库存、权限与提议相关回归
uv run pytest -v tests/test_inventory*.py tests/test_ai_security*.py
```

V3_FIX_INTEGRATION_READY

---

## 8. V3.0 第三轮架构修复专章（2026-12-21）

依据 [05-双窗口修复后二次审查.md](../../02-汇报与资料/Agent10-双窗口/05-双窗口修复后二次审查.md) 对实际代码逐行独立复核，确认窗口 A 侧四项核心根因（任务一至四）与架构拆分需求（任务五）均成立，现已完成窗口 A 第三轮独立修复与回归测试补齐。**本次仍未运行测试、构建、模型调用、接口、数据库操作或服务启动，未提交、未推送、未触碰任何窗口 B 文件。**

### 8.1 架构拆分（`backend/app/ai/runtime/` 职责收敛）

为避免 `orchestrator.py` 与 `runner.py` 持续膨胀并杜绝重复预算/校验逻辑，将运行框架拆分为四个无环子模块：

| 模块 | 职责与依赖边界 |
|---|---|
| [runtime/budget.py](../backend/app/ai/runtime/budget.py) | 请求级 `ExecutionBudget`、`active_budget`（`ContextVar`）、`budget_scope`（`finally` 保证清理）与 `clamp_remaining_seconds`；仅依赖 `meter`/`perf_runtime`/`config`/`.audit`，零 `copilot`/`registry` 导入 |
| [runtime/audit.py](../backend/app/ai/runtime/audit.py) | `StopCode`、`StopRecord`、`StepRecord`、线程安全且请求隔离的 `ToolCallTracker`（`active_tool_tracker` `ContextVar`）与脱敏 `HarnessAudit`；仅依赖 `schemas`，严格叶节点 |
| [runtime/goals.py](../backend/app/ai/runtime/goals.py) | 结构化业务目标 `BusinessGoal`、`GoalEvaluation`、时间参数分离提取（`extract_sales_windows`/`extract_restock_target_days`/`extract_stock_metric`）与 `evaluate_plan_goals`；由 `task_plan.py` 与测试显式导入（不在 `runtime/__init__.py` 急切导入，确保 `registry.py -> runtime.audit` 严格无环） |
| [runtime/runner.py](../backend/app/ai/runtime/runner.py) | 精简为纯只读调度执行器（由 1043 行收拢至 ~590 行），统一复用 `budget.py`/`audit.py` 并集成 `finish` 终态结构化完整性核查 |

### 8.2 四项核心根因与修复方案

#### 任务一：P1 条件计划时间窗口与目标天数丢失

- **核实根因**：
  1. [task_plan.py](../backend/app/ai/copilot/task_plan.py) 原 `Plan.arguments()` 将条件库存门控步骤强制重写为 `f"{code} 库存"`，将条件补货分支强制重写为 `f"{code} 补货测算"`，直接丢弃 `按近14天销量` 与 `14天补货量`；且在销量分支中用 `self.condition.scope + " " + branch` 混合提取时间窗口，可能导致库存作用域污染销量分支。
  2. [copilot_graph.py](../backend/app/ai/graphs/copilot_graph.py) 在 `classify_intent` 调用 `stock_read_goal()` 时，若口语变体（如含“算”字）返回 `(None, None)`，会静默清掉 `sales_window_days`，导致 `get_sku_inventory` 回落至默认 7 天。
- **修复方案**：
  - 在 `runtime/goals.py` 与 `task_plan.py` 中严格区分 `sales_window_days`（历史销量回看窗口）、`condition_threshold`（仅由 `conditions.Rule` 持有）、`target_cover_days`（补货目标覆盖天数）及各分支独立窗口，并通过 `_bind_stock_parameters`、`_bind_restock_parameters`、`_bind_sales_like_window` 结构化绑定至 `args` 与 `plan.bound_args[t.id]`：
    - 库存门控步骤仅从 `condition.scope`（及页面锁定值）提取并校验 `7/14/30` 天窗口，冲突或不支持（如 21 天）显式报错澄清；有效窗口同步绑定 `args["sales_window_days"]` 与 `args["_stock_metric"] = StockMetric.COVERAGE_DAYS`，不再靠自然语言重拼丢失参数。
    - 补货分支仅从补货子句提取 `target_cover_days`，不继承条件阈值或库存销量窗口；对非 30 天目标（如 `测算14天的补货量`）或非 7 天自定义补货销量窗口显式抛出澄清异常，绝不静默按 30 天代算。
    - 销量/广告/利润分支仅从自身 `quote`/分支子句提取窗口，杜绝库存前提 14 天污染销量分支。
  - 在 [copilot_graph.py](../backend/app/ai/graphs/copilot_graph.py) 的 `classify_intent` 中保留优先调用窗口 B `stock_read_goal(...)`，当其返回 `(None, None)` 时兜底核验覆盖窗口并拦截非法/冲突窗口（待窗口 B 三轮更新 `stock_read_goal` 后仍完全兼容）。
  - 保留既有补货数量公式与库存覆盖天数取整口径不变。

#### 任务二：P1 同一业务工具多个目标遗漏

- **核实根因**：原 `Plan.uncovered()` 按工具名集合去重，同一分支出现多个同类工具目标（如“查近7天销量和近14天销量”或同工具多商品/多仓/多店）时，只要存在一个 `sales` 任务即被误判为无遗漏；且 `finish` 收尾路径未基于真实绑定参数复核每个结构化目标。
- **修复方案**：
  - 在 [runtime/goals.py](../backend/app/ai/runtime/goals.py) 建立结构化 `BusinessGoal`（覆盖分支、业务域、SKU、店铺、仓库、销量窗口、补货目标天数、查询指标、筛选条件、分组/排序）与 `GoalEvaluation` 五态状态（`completed` / `not_triggered` / `failed_or_blocked` / `partial_evidence` / `missing`）。
  - `task_matches_goal()` 同时核对模型 `quote` 与已执行的真实 `bound_args`（例如 7 天销量绝不能替代 14 天销量，美西仓绝不能替代深圳仓）。
  - `Plan.uncovered()` 与 `Plan.condition_integrity()` 全面切换至结构化目标评估；`HarnessRunner.run_planned()` 在模型返回 `finish` 时仍强制执行 `plan.evaluate_goals(require_completed=True)`，无法证明全部触发目标完整完成时绝不返回虚假 `answered`/`completed`，并将缺失目标（如 `近14天销量`）写入 `missing_items` 与 `partial_completed`。补查时依托 `ReadDeduplicator` 阻止重跑已完成的 7 天销量。

#### 任务三：P1 统一执行预算仍存在旁路

- **核实根因**：`orchestrator.run()` 未持有根预算；`_confirm`（“全部都查”）、`_comparison`（多商品对比）、`answer_modes.review`、`checked_json.generate` 及 `copilot_graph._execute`（独立 `perf_counter() + copilot_joint_budget_seconds`）均绕过了共享时间与只读上限。
- **修复方案**：
  - 在 [orchestrator.py](../backend/app/ai/copilot/orchestrator.py) 的 `run()` 入口创建唯一可信后端根 `ExecutionBudget` 与 `ToolCallTracker`，经 `with budget_scope(root_budget), tool_tracker_scope(tracker):` 向全链路传播（`finally` 必清理，跨请求/并发隔离，绝不接受用户或模型传入预算参数）。
  - `_confirm` 与 `_comparison` 循环每项启动前均复核 `time_exhausted()` 与 `reads_exhausted()` 并消费读预算；耗尽后立即停步、复核 `verify_user_scope`，按权限保留已完成项并标 `partial`、`missing_items` 与 `harness_summary`。
  - `orchestrator.run()`、`answer_modes.review()` 与 `checked_json.generate()` 在每次模型调用及重试前复核 `active_budget.can_ask(mark_blocked=True)`，并将单次调用超时夹紧至 `budget.call_timeout(cap=timeout)`。
  - `copilot_graph._execute()` 通过 `clamp_remaining_seconds()` 将局部 `perf_counter()` 截止时间夹紧至不超过根预算剩余时间，并在 `run_erp_tools`、`joint_facts`、`synthesize_answer` 各节点前复核根预算；普通兜底路径同时检查时间与读步数上限。
  - 严格维持协作式边界语义，不声称可强杀已进入阻塞态的同步工具。

#### 任务四：P2 审计统计口径不准确

- **核实根因**：原 `runner.actual_tool_calls` 在调用 `execute_fn` 前累加，既会把提前澄清记成 1 次工具调用，也会把一次 `execute` 内调用多个业务工具少算为 1 次，还漏计普通兜底路径。
- **修复方案**：
  - 在 [registry.py](../backend/app/ai/registry.py) 的 `ToolRegistry.invoke()` 接入轻量级、线程安全、请求隔离的 `active_tool_tracker` 钩子（无活跃 tracker 时零行为变化，100% 兼容其他 11 个 Agent）；真实统计成功、失败、超时与权限拒绝的业务工具调用次数。
  - 在 `HarnessAudit` 与 `harness_summary` 轨迹中清晰区分 8 项指标：`scheduled_steps`（调度步骤）、`read_attempts`（读取尝试）、`tool_calls`（`ToolRegistry.invoke` 实际业务工具调用）、`model_calls_observed`（模型调用）、`deduped_reads`（去重拦截）、`auto_advances`（自动推进）、`auto_finishes`（自动收尾）、`failed_attempts`/`timeout_attempts`（失败/超时），全字段脱敏不含签名、权限或敏感参数。

### 8.3 本轮修改文件清单（严格限定窗口 A 所有权）

| 文件 | 变更类型 | 职责摘要 |
|---|---|---|
| [backend/app/ai/runtime/budget.py](../backend/app/ai/runtime/budget.py) | 新增 | 统一请求级 `ExecutionBudget`、`ContextVar` 传播与下游时限夹紧 |
| [backend/app/ai/runtime/audit.py](../backend/app/ai/runtime/audit.py) | 新增 | 停止码、线程安全 `ToolCallTracker` 与 8 维脱敏 `HarnessAudit` |
| [backend/app/ai/runtime/goals.py](../backend/app/ai/runtime/goals.py) | 新增 | 结构化 `BusinessGoal`、时间参数分离提取与终态完整性评估 |
| [backend/app/ai/runtime/runner.py](../backend/app/ai/runtime/runner.py) | 修改 | 收拢复用新子模块、区分 `read_attempts` 与真实 `tool_calls`、`finish` 终态目标核查 |
| [backend/app/ai/runtime/\_\_init\_\_.py](../backend/app/ai/runtime/__init__.py) | 修改 | 导出运行框架无环公共接口 |
| [backend/app/ai/registry.py](../backend/app/ai/registry.py) | 修改 | `ToolRegistry.invoke` 接入请求级 `active_tool_tracker`（兼容全部其他 Agent） |
| [backend/app/ai/copilot/task_plan.py](../backend/app/ai/copilot/task_plan.py) | 修改 | 结构化绑定库存窗口/补货目标/销量分支窗口；接入 `BusinessGoal` 完整性与 `bound_args` |
| [backend/app/ai/graphs/copilot_graph.py](../backend/app/ai/graphs/copilot_graph.py) | 修改 | 透传并夹紧根预算至 `deadline`/`run_erp_tools`/`joint_facts`/`synthesize_answer`；兜底保留覆盖窗口并校验冲突 |
| [backend/app/ai/copilot/orchestrator.py](../backend/app/ai/copilot/orchestrator.py) | 修改 | `run()` 统一根预算与工具追踪作用域；补齐 `_confirm`/`_comparison`/直达/兜底/复核预算控制与审计 |
| [backend/app/ai/copilot/answer_modes.py](../backend/app/ai/copilot/answer_modes.py) | 修改 | `review()` 前复核活跃根预算并处理 `budget_exhausted` |
| [backend/app/ai/copilot/checked_json.py](../backend/app/ai/copilot/checked_json.py) | 修改 | 每次尝试与重试前复核活跃根预算并夹紧单次超时 |
| [backend/tests/test_agent10_harness.py](../backend/tests/test_agent10_harness.py) | 修改 | 更新 `read_attempts`/`tool_calls` 断言，新增任务一至四单元测试 |
| [backend/tests/test_agent10_context_integration.py](../backend/tests/test_agent10_context_integration.py) | 修改 | 新增 5 组端到端 `/api/ai/chat` 回归用例（断言真实工具参数、顺序、预算阻断与三类审计对照） |
| [docs/Agent10-Harness交接.md](./Agent10-Harness交接.md) | 修改 | 增补本第三轮修复专章 |

### 8.4 窗口 B 第三轮协作状态与待接线事项

- 核对 [docs/Agent10-上下文交接.md](./Agent10-上下文交接.md) 末尾仍为第二轮标记 `B_FIX_READY_FOR_INTEGRATION`，窗口 B 尚未写入 `B_V3_ROUND3_READY`（工作区可见 B 正在并行修改 `intent.py`/`operations.py`/`product_context.py`/`stock_followup.py`）。
- 窗口 A 已保持全部 6 个既有兼容接口调用不变（`resolve_stock_request`、`resolve_stock_context`、`stock_read_goal`、`build_planner_payload`、`project_observations`、`stock_level`），未引入任何不存在的接口或假实现。
- **待窗口 B 写入 `B_V3_ROUND3_READY` 后，窗口 A 需核对并完成最终接线**：
  1. 核对 B 在 `context_builder.py` 对口语窗口变体（如“按最近 14 天销量算还够卖几天”）与多任务历史后完整新问题的解析行为，与 `copilot_graph.py` 兜底窗口校验对齐无冲突；
  2. 核对 B 对待检结果集追问（如“只看有待检库存的商品”→“哪些还有次品和预留？”）和逐仓 `sales_through`/`sales_window_days` 投影的新增约定，补齐对应端到端双窗口集成回归；
  3. 确认全部兼容后再写入 `V3_ROUND3_INTEGRATION_READY`。

### 8.5 未验证事项与剩余风险

1. **所有测试均尚未运行**：本轮全部新增单测、端到端集成测试及既有 Agent 10 全套回归均仅通过静态代码追踪检查，未执行 `pytest`、构建、模型调用、数据库或服务启动，处于“待验证”状态。
2. **同步进程内工具不可抢占**：统一 `ExecutionBudget` 仅在协作式边界阻止启动新模型、新工具或新重试，不能强行中断正在阻塞执行的单个同步数据库或 HTTP 调用。
3. **非 `ToolRegistry` 直调统计边界**：`ToolCallTracker` 精确统计全部经 `ToolRegistry.invoke` 的注册业务工具调用；对于不经 `ToolRegistry` 的少量本地只读入口（如 `nl2sql` 与 `system.todos` 内存路由），仍通过 `read_attempts` 与 `graph_trace` 可观测。
4. **`cover_days` 取整口径**：继续保持原状未调整。

A_V3_ROUND3_READY

---

## 9. V3.0 第三轮最终双窗口集成收口（2026-12-21）

已重新核对 [docs/Agent10-上下文交接.md](./Agent10-上下文交接.md)（末尾确认存在 `B_V3_ROUND3_READY`）、[05-双窗口修复后二次审查.md](../../02-汇报与资料/Agent10-双窗口/05-双窗口修复后二次审查.md) 以及双窗口全部实际代码，完成第三轮最终接线、跨模块集成测试补齐与全链路静态核验。**本次仍未运行测试、构建、接口、模型调用、数据库操作或服务启动，未提交、未推送、未修改任何窗口 B 文件。**

### 9.1 本轮最终接线改动（窗口 A 所有权内）

| 文件 | 接线内容 |
|---|---|
| [backend/app/ai/runtime/goals.py](../backend/app/ai/runtime/goals.py) | 接入窗口 B 的 `parse_stock_window`，扩展 `extract_sales_windows` 支持周/日表达（如“过去两周”“近1周”），使库存目标提取、条件计划完整性证明与执行绑定采用完全一致的时间窗口语义 |
| [backend/app/ai/copilot/task_plan.py](../backend/app/ai/copilot/task_plan.py) | `Plan._bind_stock_parameters` 在重写 `question` 前对完整 `stock_clause`（门控用 `self.condition.scope`）调用 `parse_stock_window`，校验引文与原问题时间冲突、清理外来 `_stock_window_source`，并透传服务端受信的 `_stock_window_source` 与 `_stock_metric` / `sales_window_days` |
| [backend/app/ai/copilot/orchestrator.py](../backend/app/ai/copilot/orchestrator.py) | `run()` 入口清理外来 `_stock_metric` / `_stock_window_source` 防止外部伪造；`_execute_stock_context` 清理外来字段后将 `candidate["window_source"]` 透传至 `stock_args["_stock_window_source"]` |
| [backend/app/ai/graphs/copilot_graph.py](../backend/app/ai/graphs/copilot_graph.py) | `CopilotState` 新增可选 `stock_window_source: str | None`；`_execute` 仅在进程内 `StockMetric` 枚举校验通过后映射受信 `_stock_window_source`；`classify_intent` 直接调用窗口 B `parse_stock_window` + `stock_read_goal`（移除过渡期兜底正则，歧义即停止不兜底）并将 `stock_window_source` 透传至 `facts.bounded_summary`（不传入库存业务工具实参） |
| [backend/tests/test_agent10_harness.py](../backend/tests/test_agent10_harness.py) | 补充“过去两周”与 `_stock_window_source` 单元测试断言，对齐 `parse_stock_window` 澄清文案 |
| [backend/tests/test_agent10_context_integration.py](../backend/tests/test_agent10_context_integration.py) | 扩展循环依赖检查覆盖全部 `runtime/` 子模块；新增三角色时间窗口（库存 14d / 阈值 7d / 否则销量 30d）、多任务历史后完整新问题放行与显式 7d `window_source="page"` vs `"default"` 区分、待检固定结果集保配对排除 A200、逐仓不同销量截止日（`2026-12-09` vs `2026-12-10`）与 14d 窗口观察投影跨模块集成回归 |

### 9.2 十项重点核查总表（静态源码逐行核实）

| # | 重点检查项 | 结论 | 实际执行链路核实位置 |
|---|---|---|---|
| 1 | 时间参数从上下文解析、任务规划、参数绑定到最终工具调用的完整传递 | **已贯通** | `context_builder.parse_stock_window` / `resolve_stock_request` → `task_plan._bind_stock_parameters` / `orchestrator._execute_stock_context` → `copilot_graph._execute` / `classify_intent` / `run_erp_tools` → `get_sku_inventory(sales_window_days=...)` + `facts.bounded_summary(window_source=...)` |
| 2 | 库存日销窗口、条件判断阈值、销量统计周期、补货目标覆盖天数相互独立 | **已隔离** | `runtime/goals.py` + `task_plan.py`（`_bind_stock_parameters` / `_bind_restock_parameters` / `_bind_sales_like_window`）+ `conditions.Rule`；14 天补货目标显式澄清不按 30 天代算；条件阈值 7 天不进入销量或补货实参 |
| 3 | 多时间窗口、多商品、多仓库同类业务目标不遗漏 | **已防护** | `runtime/goals.py::BusinessGoal` / `evaluate_plan_goals` + `task_plan.Plan.uncovered` / `condition_integrity` + `runner.run_planned`（含 `finish` 终态强制核查，缺失项进 `missing_items` 与 `partial_completed`） |
| 4 | 统一执行预算覆盖规划、直接读取、提议确认、多商品比较、最终复核与异常兜底 | **已全覆盖** | `orchestrator.run`（`budget_scope`）→ `_confirm` / `_comparison` / `_execute_budgeted` / `_execute_stock_context` / `HarnessRunner` / `copilot_graph._execute`（`clamp_remaining_seconds` + 节点守卫）/ `answer_modes.review` / `checked_json.generate` / `operations.inspection` |
| 5 | 完整新问题不被无关历史歧义阻断 | **已核实** | `context_builder.resolve_stock_request`（`independent` 分支跳过无关多任务历史）；纯指代追问（如多任务后“那英国呢”）仍澄清 `missing=["task"]` |
| 6 | 待检库存追问保持上轮结果集范围 | **已核实** | `intent.operation` 保存 `inspection_pairs` 与 `inspection_rule`；`stock_followup.answer` 将 `INSPECTION_FOLLOW` 交回专用待检读取；`product_context.inspection_groups` + `operations.inspection` 仅重查原授权配对（排除 `inspection_hold=0` 的 `SKU-A200`）并接入 `get_active_budget()` |
| 7 | 每条库存业务证据保留真实统计周期与截止日期 | **已核实** | `observations.stock_level` 保留逐行 `sales_window_days` 与 `sales_through`；`observations._stock_line` 逐行展示（国内 `A_LOCAL` 标不适用、缺键标缺失、空值标未知，不跨仓混用总体 `data_as_of`） |
| 8 | 调度尝试次数、实际业务工具调用次数、模型调用次数准确区分 | **已对齐** | `registry.py::ToolRegistry.invoke` 接入线程安全 `active_tool_tracker`；`HarnessAudit` / `harness_summary` 独立记录 `scheduled_steps`、`read_attempts`、`tool_calls`、`model_calls_observed`、`deduped_reads`、`auto_advances`、`auto_finishes`、`failed_attempts`/`timeout_attempts` |
| 9 | 保留原有 NL2SQL、RAG、多轮对话、权限、审计、一次性确认与只读安全边界 | **已保留** | `offers.take` 单次入口消费；全链路 RBAC / `CatalogScope` / `markets.serves` / `verify_user_scope`；`stock_levels` `exclude=True`；`HarnessAudit` 零敏感字段；只读补货不生草稿；未改数据库、前端与外部接口 |
| 10 | 新模块与函数全部进入真实执行链路，无死代码或循环导入 | **已核实** | 经静态引用追踪，`budget.py`/`audit.py`/`goals.py`/`runner.py`/`parse_stock_window`/`stock_window_source` 均已在主链路实调；`runtime/audit.py` 与 `runtime/budget.py` 为叶模块，`registry.py -> runtime.audit` 严格无环 |

### 9.3 窗口 B 模块只读审阅记录（未修改 B 文件）

整体接口高度一致、无阻塞性缺陷。记录 1 处非阻塞异常收敛建议供窗口 B 后续参考：

- **[backend/app/ai/copilot/operations.py](../backend/app/ai/copilot/operations.py)（约 L309–L311）**：`inspection()` 在多仓配对循环中接入了窗口 A 的 `get_active_budget()`，超时时抛出 `TimeoutError("待检清单复核超时，未启动下一项读取。")`。经 `HarnessRunner.execute_read` 调用时会被稳健捕获并记为 `tool_timeout`；若未来有不经 `HarnessRunner` 的直达路径通过 `intent.safe_decide` 触发多仓待检超时，因 `intent.safe_decide` 当前仅捕获 `PermissionError`/`HTTPException`/`ValueError`，建议后续在 `intent.safe_decide` 补充 `TimeoutError` 捕获或在 `operations.inspection` 中调用 `c.missing(...)` 后 `break` 以返回局部授权结果。

### 9.4 未验证风险与建议测试范围

#### 未验证风险

1. **所有测试均尚未运行**：三轮累计的 4 个新增测试文件及既有 Agent 10 全套回归均尚未执行 `pytest`，也未运行前端构建、模型调用、数据库读写或服务启动，全部结论为静态源码推导，需获测试授权后实测确认。
2. **同步工具不可外部强杀**：共享 `ExecutionBudget` 属于协作式全边界控制，超时后阻止启动新模型、新读取、新对比项、新确认项、决策复核与兜底，但不强行中断已阻塞在单次同步工具内部的调用。
3. **非 `ToolRegistry` 本地只读路径计数口径**：不经 `ToolRegistry.invoke` 的极少数本地路径（如 `nl2sql`、`system.todos`）通过 `read_attempts` 与 `graph_trace` 反映，不计入 `ToolCallTracker.total_calls`。
4. **`cover_days` 取整口径**：按分工保持原状未改动。

#### 建议测试范围（获明确测试授权后由窗口 A 统一执行）

```powershell
cd D:\Projects\crossborder-ecom\group_liupeiyang_cross_border\backend

# 1. V3.0 双窗口全部新增单测与跨模块集成回归（核心验收）
uv run pytest -v tests/test_agent10_harness.py tests/test_agent10_context_builder.py tests/test_agent10_observations.py tests/test_agent10_context_integration.py

# 2. Agent 10 原有调度、条件、库存口语、路由、回答模式、追问、历史与 NL2SQL 回归
uv run pytest -v tests/test_copilot_orchestrator.py tests/test_copilot_conditions.py tests/test_copilot_inventory_phrasing.py tests/test_copilot_demo_router.py tests/test_copilot_answer_modes.py tests/test_inventory_followup.py tests/test_chat_history.py tests/test_agent10_nl2sql.py

# 3. 库存、权限安全与注册表兼容性回归（确认 registry.py 改动零影响其他 Agent）
uv run pytest -v tests/test_inventory*.py tests/test_ai_security*.py
```

V3_ROUND3_INTEGRATION_READY

---

## 十、V3.0 第四轮架构修复（基于第三轮实测报告）

> 本专章记录窗口 A 基于第三轮实测结果（`Agent10-V3-第三轮实测-20261221-2245/`：`new.xml` 188 项 5 败、`legacy.xml` 603 项 3 败 1 跳过、26 项专项核验 `#01`–`#26`）完成的全部根因修复与回归用例补齐。所有修改严格限定在窗口 A 文件所有权范围内；**本轮未运行测试、构建、模型调用、数据库读写或服务，未提交、未推送。**

### 10.1 问题根因与修复对照表（按第三轮实测编号）

| 实测编号 / 用例 | 第三轮实测现象与根因 | 本轮窗口 A 修复方案 | 修改文件 |
| --- | --- | --- | --- |
| **#01** `test_mix_14_and_restock` | `"查A100美西仓库存，如果覆盖不足7天就查近14天销量并测算补货。"` 误报“补货不支持自定义销量窗口”。根因：`task_plan.py` 把整条 `branch_clause`（含兄弟销量子句 `"查近14天销量"`）传给 `_bind_restock_parameters`。 | 新增 `runtime/goals.py::isolate_task_clause`，按目标子句边界隔离同分支兄弟任务：销量子任务仅绑定 `14天`，补货子任务仅看到 `"测算补货"`（不串用销量周期，按默认 30 天/近 7 天执行）。 | `runtime/goals.py`<br>`copilot/task_plan.py` |
| **#02–#04** `test_target[explicit\|is14\|cover14]` | 1）`extract_restock_target_days` 未覆盖 `"目标是14天"` / `"目标覆盖天数为14天"` / `"两周"` 等表述，且直连 `demo.resolve` 未识别 `测算补货` 目标天数，导致静默按 30 天执行；2）`"目标覆盖天数为14天"` 中的 `"覆盖"` 在 `clause_domains()` 中被误判为独立 `"库存覆盖"` 目标。 | 1）扩展 `extract_restock_target_days`（支持中文数字/周、`"目标是/为/定为/设为"`），新增 `has_unparseable_restock_target` 将无法解析的目标天数一律按歧义澄清而非静默默认 30 天；2）`isolate_task_clause` 保留挂在补货后的修饰短句（即使模型将 `quote` 缩为 `"测算补货"` 也不丢 14 天限制）；3）`clause_domains` 剥离补货目标短语后再匹配 `PURE_STOCK` 消除伪 `"库存覆盖"` 目标；4）`demo.resolve` 同步校验补货目标天数，阻止 0 次静默误算。 | `runtime/goals.py`<br>`copilot/task_plan.py`<br>`copilot/demo.py` |
| **#05** `test_sql_distinct` | `"美国站近7天按SKU汇总销量，取前3名；美国站近7天按SKU汇总广告花费，取前3名"` 被 `extract_clause_goals` 合并为 1 个 `domain="sql"` 目标，仅执行第 1 条后提前 `finish` 误判 `answered`。 | `BusinessGoal` 新增 `sql_view / sql_metrics / sql_dimensions / sql_sort / sql_limit`；新增 `extract_sql_spec`（自然语言解析）与 `extract_compiled_sql_spec`（核验实际编译执行的 `sql_result.sql`）；同工具不同视图/指标/维度/排序/Top N 独立建标、禁止合并，真重复目标正常去重；`evaluate_plan_goals(require_completed=True)` 在提前 `finish` 时检出缺失的第二条 SQL，返回 `partial` + `missing_items` + `partial_completed`。 | `runtime/goals.py`<br>`runtime/runner.py` |
| **#12** `test_expired_midtools` | `"核对美国站 SKU-A100 广告 ACOS 与美西仓库存"` 在首工具 `get_sku_inventory` 后预算耗尽跳过 `get_ad_metrics`，但 `synthesize_answer` 调用 `facts.bounded_summary` 将 `answer_status="partial"` 覆盖回了 `"answered"`。 | 1）`copilot_graph.run_erp_tools` 记录被预算跳过的授权业务项中文名写入 `missing_items`、`limitations` 和 `answer_status="partial"`；2）`synthesize_answer` 增加 `_preserve_partial_state` 单调保护，无论 `facts.bounded_summary` 或兜底路径返回何值，均保留 `partial`、合并去重 `missing_items`/`limitations` 与超时轨迹（与窗口 B `facts.py` 改造双向兼容）。 | `graphs/copilot_graph.py` |
| **#13–#14** `test_expired_sql[invalid_retry\|valid_read]` | `nl2sql.generate_sql` 硬编码 `timeout=12`，且 `nl2sql.answer` 在非法 SQL 重试前、合法 SQL 执行 `reader.execute(stmt)` 前及 `_details` 前均未检查活跃 `ExecutionBudget`。 | 在 `nl2sql.py` 接入 `get_active_budget()`：1）`generate_sql` 检查 `can_ask(mark_blocked=True)` 并以 `call_timeout(cap=12.0)` 截断超时；2）`answer` 在生成前、非法 SQL 重试前（`attempt=0 -> 1`）、打开只读会话前、权限复核后执行 `SELECT` 前以及 `_details` 前均检查剩余预算；未查库前超时返回 `clarify` + `sql_result=None` + `budget_guard`（HTTP 200、0 次重试、0 次 `SELECT`）；主查询后明细前超时保留已授权汇总并标 `partial`。 | `copilot/nl2sql.py` |
| **#15** `test_compare_budget_route` + 旧测 `test_bi_comparison_is_scoped_to_each_product` | `"对比美国站 A100 和 A300 近7天的广告效率与库存覆盖天数"` 在 `_dispatch` 中先于 `_comparison` 进入 `resolve_stock_request`，被单品上下文歧义截断。 | `orchestrator._dispatch` 在进入 `resolve_stock_request` 前增加 `and not _comparison(q)` 守卫，确保双 SKU 对比稳定走 `_comparison` 预算化循环（正常双 SKU 执行 + 首项超时截断均生效）。 | `copilot/orchestrator.py` |
| **#16** `test_direct_nl2sql_rag_and_chat_paths_remain_unintercepted` | `manual["model_audit"]["calls"] == 0` 失败（实际 2 次）：直达手册路径未调规划器，但 `synthesize_answer` 执行了“筛选知识库引用”模型调用。 | 修正测试用例断言：明确校验 `prompts == []` 且 `model_audit.steps` 中无 `"理解问题与选择工具"` 规划调用，避免把 RAG 引用筛选与规划器调用混淆，不削弱拒答/回退校验。 | `tests/test_agent10_context_integration.py` |
| **#17** `test_site_consistency` | 直问 `"查英国站 A100 库存"` 返回深圳中转仓 `SZ-CN`，而 `"查 A100 美西仓库存"` -> `"换英国呢？"` 澄清英国站无刊登，口径不一致。 | `copilot_graph.classify_intent` 在单 SKU + 单站点库存查询且未显式指定国内中转仓（非 `wh-sz-cn`、非 `深圳/国内/中转仓`）时核对 `(SKU, store_id)` 刊登记录，无刊登时统一澄清返回 `clarify`、不返回 `SZ-CN`；显式查询 `"深圳仓"` 保持不变。 | `graphs/copilot_graph.py` |
| **#19** `test_missing_parent` + 旧测 `test_unresolved_parent_does_not_block_independent_reads` | `"补货测算，再查它的库存和我的待办"` 返回 `['blocked', 'blocked', 'answered']` 而非 `['clarify', 'blocked', 'answered']`。根因：`_bind_restock_parameters` 对无 `gate` 且缺 SKU 的补货提前抛 `ValueError` 被 `runner` 置为 `blocked`。 | `_bind_restock_parameters` 仅在 `t.gate` 存在时强制要求 `code`，无 `gate` 且无非法目标天数时允许返回 `"补货测算"` 由只读执行返回 `clarify`（0 次真实补货计算），依赖步骤置 `blocked`，独立待办正常 `answered`，完整恢复 `['clarify', 'blocked', 'answered']`。 | `copilot/task_plan.py` |
| **#20–#21** `test_sql_chat_after_rag[short]` | `"SQL: 按仓库汇总可用库存"` 因 `nl2sql.PREFIX` 不匹配 `SQL:` 落入商品名解析报 400 `"未匹配可见商品"`。 | 扩展 `nl2sql.PREFIX` 支持 `^SQL\s*[：:]\s*` 自然语言问数简写（要求冒号，不误伤普通文本，且 `sql_views.domain` 与 `compile_query` 仍严格拒绝任何原生 SQL 如 `SQL: SELECT * FROM users`）。 | `copilot/nl2sql.py` |
| **#22–#23** `test_confirm_budget_alone[full]` | `"全部都查"` 未命中 `offers.ALL`（原正则 `全部` 与 `都` 互斥）。 | 修正 `offers.ALL` 为 `全部都?`，使 `"全部都查"` 与 `"都查一下"` 在有效一次性提议下完全同构，无有效提议时绝不执行工具。 | `copilot/offers.py` |
| **#24** 审计统一刷新 | 规划循环外（如 `answer_modes.review` 复核后、直达路径、NL2SQL 超时路径）缺少统一最外层 `harness_summary` 刷新，或存在多条摘要。 | 在 `ExecutionBudget` 记录 `last_audit` 并在 `orchestrator.run()` 最外层出口调用 `_finalize_audit_trace`：统一去重并刷新唯一 `harness_summary`（同步 `read_attempts`、真实 `tool_calls`、含复核的 `model_calls_observed`、最新 `elapsed_ms` 与一致的 `stop_code`），同时跳过纯非业务闲聊/菜单回复，保持旧测试 `graph_trace` 兼容。 | `runtime/budget.py`<br>`runtime/runner.py`<br>`copilot/orchestrator.py` |
| **#25** + `new.xml` 其余 2 项失败 | 1）`runner.py` 在 `cond_unknown_stop` 分支与循环后重复调用 `_verify_scope` 致 `scope_checks == 2`（`test_agent10_harness.py:281`）；2）`condition_integrity` 先返回泛型 `uncovered` 提示遮蔽 `"时间范围"` 原因（`test_agent10_harness.py:567`）；3）`test_agent10_harness.py:917` 使用缺 `"库存"` 的无效 `quote="SKU-A100美西仓"`。 | 1）`runner.py` 新增 `scope_verified_on_stop` 消除重复权限核验；2）`task_plan.condition_integrity` 将具体分支时间/目标/工具校验提前至泛型 `uncovered` 兜底之前；3）`test_agent10_harness.py:917` 改用有效原话 `quote="SKU-A100 美西仓库存"`（不削弱 `_grounded`）。 | `runtime/runner.py`<br>`copilot/task_plan.py`<br>`tests/test_agent10_harness.py` |
| 环境项 `test_redis_status_and_fallback` | `legacy.xml` 中 `'memory-fallback' == 'redis'` 失败，系实测环境未启动本地 Redis 服务所致。 | 仅记录为测试环境前置项，未改动生产降级逻辑，也未跳过测试。 | 无代码改动 |

### 10.2 第四轮新增回归测试用例

- **[backend/tests/test_agent10_harness.py](../backend/tests/test_agent10_harness.py)**：
  - `test_r4_01_to_04_sales_window_and_restock_target_isolation`：覆盖 `#01` 混查近 14 天销量 + 补货、`#02–#04` 三种 14 天补货目标（含缩短 quote `"测算补货"` 与 `"两周"`）、不可解析目标 `"半个月"` 澄清、合法 30 天目标、以及 `"目标覆盖天数为14天"` 不产生伪库存目标。
  - `test_r4_05_multi_goal_sql_disambiguation_and_early_finish_verification`：覆盖同口径不同指标（销量 vs 广告花费）、同指标不同维度（SKU vs 日期）、同指标不同 Top N（前 3 vs 前 10）、提前 `finish` 校验与真重复 SQL 去重。
  - `test_r4_19_missing_sku_parent_clarifies_without_blocking_independent_todos`：覆盖 `"补货测算，再查它的库存和我的待办"` 恢复 `['clarify', 'blocked', 'answered']`。
  - `test_r4_20_to_23_nl2sql_prefix_and_offers_all_patterns`：覆盖 `SQL:` 简写与原生 SQL 拒绝、`"全部都查"` 与 `"都查一下"` 匹配一致性。
- **[backend/tests/test_agent10_context_integration.py](../backend/tests/test_agent10_context_integration.py)**：
  - `test_r4_e2e_01_to_04_mix_14d_sales_restock_and_three_14d_targets`（含 `tool_registry.invoke` 间谍核验实参 `sales_window_days=14` 与 0 次 `get_replenishment_calculation` 误调）
  - `test_r4_e2e_05_multi_goal_sql_early_finish_marks_partial`
  - `test_r4_e2e_12_mid_tool_timeout_keeps_partial_not_answered`
  - `test_r4_e2e_13_14_nl2sql_budget_blocks_retry_and_db_select`
  - `test_r4_e2e_15_17_20_22_24_comparison_uk_consistency_sql_confirm_and_audit`

### 10.3 待与窗口 B 最终收口核对的跨模块检查项

当前读取 `docs/Agent10-上下文交接.md` 末尾仍为 `B_V3_ROUND3_READY`，窗口 B 尚未写入 `B_V3_ROUND4_READY`。待窗口 B 完成第四轮交接并写入 `B_V3_ROUND4_READY` 后，窗口 A 需执行以下最终接线复核：

1. **#06–#09（窗口与指标稳健解析）**：核对 `context_builder.parse_stock_window` / `resolve_stock_request` 新返回值结构（如 `"10天"`、`"两周"`、`"上个月"`、多窗口冲突、单工具多仓与追问窗口），确认 `task_plan._bind_stock_parameters`、`copilot_graph.classify_intent` 与 `orchestrator._execute_stock_context` 消费字段完全对齐。
2. **#10–#11 & #18（待检追问与多仓选择）**：核对 `stock_followup.answer` 与 `operations.inspection` 的签名、授权校验、空结果和待检结果集范围保持逻辑，补充跨模块集成回归用例。
3. **#12（`facts.bounded_summary` 联动）**：核对窗口 B 对 `facts.bounded_summary` 读取 `state["answer_status"]` / `missing_items` / `limitations` 的最终实现，确认与 `copilot_graph.py::_preserve_partial_state` 无重复文案或状态冲突。
4. **#15 & #17（比较与站点一致性联动）**：核对 `context_builder.resolve_stock_request` 对双 SKU 对比返回 `not_applicable` 以及对英国站无刊登的统一澄清口径，确认与 `orchestrator._dispatch` 及 `copilot_graph.classify_intent` 完全一致。

### 10.4 静态检查记录与未验证风险

- **已完成静态检查**：
  - `python ast.parse`：窗口 A 本轮修改的全部 11 个 `.py` 文件语法解析通过（`AST_OK: 11`）。
  - `git diff --check`：工作区零空白/冲突标记错误。
  - 文件所有权核查：未改动任何窗口 B 所属文件，未修改数据库结构、前端、公开接口和 `cover_days` 取整口径。
- **未验证风险**：
  - 所有单元测试、集成测试与既有回归（含上述第四轮全部新增用例及第三轮 26 项专项核验）**均尚未运行**，需在窗口 B 写入 `B_V3_ROUND4_READY` 并完成最终收口后，获测试授权统一执行验证。
  - 本地环境测试 `test_redis_status_and_fallback` 需先启动 Redis 服务。

A_V3_ROUND4_WAITING_FOR_B

---

## 十一、V3.0 第五轮架构修复（基于第四轮复审与实测报告）

> 本专章记录窗口 A 基于第四轮复审报告（`09-第四轮复审与实测结论.md`）与 `Agent10-V3-第四轮实测-20261222-0956/` 证据（`E01–E12`、`E25–E34` 及两处仓库集成测试错误）完成的全部底层根因修复、无模拟确定性回归用例补充、旧模拟测试迁移清单与真实千问验收方案。所有修改严格限定在窗口 A 文件所有权范围内；**本轮未运行测试、构建、接口、数据库操作、真实模型调用或服务，未提交、未推送。**

### 11.1 第四轮失败根因与第五轮修复对照表

| 编号 / 位置 | 第四轮实测现象与根因 | 本轮窗口 A 底层修复 | 修改文件 |
| --- | --- | --- | --- |
| **E10** `prefix_basis_before_comma` | `"查A100美西仓库存，如果覆盖不足7天就按近14天销量，测算补货。"`（短引文 `"测算补货"`）错误执行了近 7 天/30 天补货测算并报 `answered`。根因：`isolate_task_clause` 按逗号分段后只向后找修饰语，丢掉了前置销量依据 `"按近14天销量"`。 | 1）新增 `_SALES_BASIS_PHRASE_RE` / `_SALES_BASIS_CHUNK_RE`；`isolate_task_clause` 同步向前收集前置销量依据/修饰语并向后收集目标修饰语，同时继续隔离独立兄弟任务（保留 `#01` `"查近14天销量并测算补货"` 两项独立执行）；2）`task_plan._bind_restock_parameters` 在 gated 分支无非补货兄弟目标时校验整条 `branch_clause`，确保短引文不丢前置/后置限制，0 次调用 `get_replenishment_calculation`。 | `runtime/goals.py`<br>`copilot/task_plan.py` |
| **E11** `target_until_14d` | `"查A100美西仓库存，如果覆盖不足7天就测算补货，补到能卖14天。"` 仍调用了补货工具（算出 310 件、2,852 USD）并把缺项误标为 `"库存覆盖"`。根因：`_RESTOCK_TARGET_PATTERNS` 与 `_RESTOCK_TARGET_PHRASE_RE` 未覆盖 `"补到能卖14天"`。 | 扩展 `_RESTOCK_TARGET_PATTERNS` / `_RESTOCK_TARGET_PHRASE_RE` / `_RESTOCK_TARGET_CUE_RE` 覆盖 `"补/备/进(货)到/至/足/满 (能卖|够卖|能撑|覆盖|维持) N 天/周"`；在 `clause_domains` 剥离销量依据短语与补货目标短语消除伪 `"库存覆盖"` 与伪 `"销量"` 目标；`Plan.arguments` 执行前拦截（0 次工具调用）。 | `runtime/goals.py`<br>`copilot/task_plan.py` |
| **E02–E04, E06–E07** SQL 语义校验与直达核验 | `extract_compiled_sql_spec` 使用正则且忽略排序表达式、HAVING 阈值，并在 SQL 省略 `GROUP BY`/`ORDER BY`/`LIMIT` 时跳过校验；直达 `nl2sql.answer` 未核验编译结果与用户要求是否一致（如按 SKU 排名前三返回 A500 7 件仍报 `answered`）。 | 1）`BusinessGoal` 新增 `sql_order_expr` 与 `sql_having`，纳入 `extract_clause_goals` 去重键（`"低于10件"` 与 `"低于20件"` 独立保留，真重复仍去重）；2）使用 `sqlglot` AST 重写 `extract_compiled_sql_spec`（支持别名解析、聚合表达式、分组维度、排序键与方向、Top N 与标准化 HAVING 十进制阈值）；3）新增统一校验函数 `validate_sql_against_goal`（缺失子句一律判失败，允许服务端强制分区列，允许库存同指标 `MIN/MAX/AVG` 排序，严禁按维度替代指标排序）；4）`task_matches_goal` 与 `nl2sql.answer` 共用该函数：`nl2sql.answer` 在预算允许时纠偏重试 1 次，权限复核（403）优先于语义拒绝，仍不匹配时返回 `answer_status="partial"`、`sql_result=None` 与具体 `missing_items`，绝不展示错误排名，且不阻断其他独立任务。 | `runtime/goals.py`<br>`copilot/nl2sql.py` |
| **E25** `test_second_tool_raises_timeout` | `"核对美国站 SKU-A100 广告 ACOS 与美西仓库存"` 在库存完成后 `get_ad_metrics` 抛出 `TimeoutError`，回答退化为笼统 `clarify`，库存结果丢失。根因：`copilot_graph.run_erp_tools` 未捕获单工具 `(TimeoutError, ConnectionError)`。 | 在 `run_erp_tools` 内逐工具捕获 `(TimeoutError, ConnectionError)`，区分 `timeout_stopped` 与 `budget_stopped`，记录超时及后续未执行授权工具中文名至 `missing_items` 与 `limitations`；保留已授权输出前先调用 `verify_user_scope` 复核权限（授权变化则转 `denied` 并清空证据）；更新 `_preserve_partial_state` 文案避免把工具超时统一写成 `"时间预算"`。 | `graphs/copilot_graph.py` |
| **E26** `test_second_sku_expiry_keeps_top_missing` | 双 SKU 对比中 A300 仅完成库存后预算耗尽，子项 `missing_items` 含广告缺项，但顶层 `missing_items` 为空。根因：`orchestrator._combine` 未合并子项 `missing_items`。 | `orchestrator._combine` 合并并保序去重所有子项的 `missing_items` 与 `limitations`，确保顶层响应与子项状态/缺项严格一致。 | `copilot/orchestrator.py` |
| **E28** `test_direct_sql_read_limit[exhausted]` | 预耗尽 1 次读取额度后，`"SQL: 按仓库汇总可用库存"` 仍生成并执行查询报 `completed`。根因：`orchestrator._dispatch` 入口只判断 `not request_budget.reads_exhausted()` 决定是否扣减，耗尽后未阻止调用。 | 对显式只读 SQL / `query_mode` 入口在 `request_budget.reads_exhausted()` 时直接返回 `read_budget` 拒绝（0 次 `generate_sql`、0 次 DB 读取、`sql_result=None`），正常未耗尽时仅扣减 1 次（无重复扣减）。 | `copilot/orchestrator.py` |
| **E33, E34** 比较与全查授权复核 | 双商品比较在正常完成路径未调用 `verify_user_scope` 复核身份授权变化（预算停止路径有复核）；`_confirm` 同理仅在预算停止分支复核。 | 在 `orchestrator._comparison` 与 `orchestrator._confirm` 中统一为每次后续项读取前（`idx > 0`）及合并返回前（无论正常完成还是预算提前停止）调用 `verify_user_scope(db, user, load_user=scheduled_user)`，授权变化统一抛 `PermissionError`（403）并丢弃全部已收集结果。 | `copilot/orchestrator.py` |
| 仓库测试 #1（`test_agent10_context_integration.py:1175`） | 对 `get_sku_sales_metrics` 误断言库存参数名 `sales_window_days`（真实签名为 `days`）。 | 改为断言 `sales_calls[0].get("days") == 14`。 | `tests/test_agent10_context_integration.py` |
| 仓库测试 #2（`test_agent10_context_integration.py:1383–1388`） | 使用未定义 `USER` 和旧路径 `/api/v1/ai/scenarios/global_copilot`，且无提议/复核测试未对齐接口与计量。 | 改为项目统一入口 `/api/ai/chat` 与 `headers={"X-Demo-User": "admin"}`，校验原始 SQL 返回 400 且无 `sql_result`、无提议不取数、复核模型调用计入统一唯一 `harness_summary`。 | `tests/test_agent10_context_integration.py` |

### 11.2 第五轮新增无模拟确定性回归用例

以下新增用例**不依赖任何模型 Mock、固定规划动作或伪造回答**，仅测试纯逻辑校验、预算边界与非模型边界故障注入：

- **[backend/tests/test_agent10_harness.py](../backend/tests/test_agent10_harness.py)**：
  - `test_r5_e01_to_e07_sql_semantic_validator_catches_order_group_limit_and_having`：直接校验 `extract_sql_spec`、`extract_compiled_sql_spec`、`validate_sql_against_goal` 与 `extract_clause_goals` 对合法 SQL、别名排序、缺失排序/Top N、按 `sku` 替代销量排序、缺少 `GROUP BY sku`、错误指标、不同 HAVING 阈值（`<10` vs `<20`）、真重复去重及广告强制分区列的判定。
  - `test_r5_e08_to_e11_restock_short_quote_leading_basis_and_target_until`：校验 `isolate_task_clause` 前置/后置修饰语保留与 `#01` 兄弟任务隔离、`"补到能卖14天"` 无伪库存目标、`Plan.arguments()` 执行前拦截不支持的 14 天销量依据/目标及合法 30 天对照。
- **[backend/tests/test_agent10_context_integration.py](../backend/tests/test_agent10_context_integration.py)**：
  - `test_r5_e26_combine_merges_missing_items_and_dedupes_limitations`：纯数据结构合并测试。
  - `test_r5_e25_tool_timeout_keeps_authorized_inventory_and_discards_on_scope_change`：非模型 `tool_registry.invoke` 超时注入（含授权不变保留库存标 `partial` + 授权变化丢弃证据转 `denied`）。
  - `test_r5_e28_explicit_sql_respects_exhausted_read_budget`：非模型 `read_budget` 预耗尽边界校验（0 次 SQL 生成与查库）。
  - `test_r5_e33_e34_comparison_and_confirm_recheck_scope_on_complete_and_budget_stop`：非模型 `scheduled_user` 授权变更钩子验证 `_comparison`（正常完成 + 预算停止）与 `_confirm`（正常完成）均触发复核并拒绝泄露已查结果。

### 11.3 旧模拟测试迁移清单与真实千问验收方案（按用户最新要求）

根据用户最新要求“**凡测试涉及模型，必须调用真实千问，禁止 Mock/固定规划动作/预写 SQL/回放历史回答**”，以下既有测试文件仍含历史模拟模型桩（本轮未删除旧断言、未执行模拟路径），后续验收阶段须迁移或由 `bailian_demo` 真实千问专项验收替代：

1. **[backend/tests/test_agent10_context_integration.py](../backend/tests/test_agent10_context_integration.py)**：`scripted_planner` 夹具及依赖它的规划/多步用例、`nl2sql.generate_sql` / `nl2sql.invoke_qwen_text` 替换用例（`test_r4_e2e_01_to_04`、`test_r4_e2e_05`、`test_r4_e2e_12`、`test_r4_e2e_13_14`、`test_r4_e2e_15_17_20_22_24` 中涉及规划或 SQL 生成的部分）。
2. **[backend/tests/test_agent10_harness.py](../backend/tests/test_agent10_harness.py)**：调用 `runner.run_planned(..., ask_fn=...)` 并传入预设 `orchestrator.Action` 的规划调度用例（其中纯 `Plan` 校验、预算、去重、`ToolCallTracker`、SQL 校验函数用例无需模型，保留原状）。
3. **[backend/tests/test_agent10_nl2sql.py](../backend/tests/test_agent10_nl2sql.py)**：使用 `Mock`/`lambda` 替代 `nl2sql.invoke_qwen_text` 的用例（保留纯 `compile_query` 语法/越权拒绝测试）。

**真实千问演示验收方案（`bailian_demo` 隔离演示数据通道，不绕过 `config.py` 环境检查）**：
- 启动前核对合规 `MODEL_CHANNEL=bailian_demo` 与百炼凭据已在环境配置中就绪，不把密钥写入 pytest 或仓库。若通道不可用，直接如实报告不可用原因，不得降级为假模型替代。
- 端到端实测场景覆盖：
  - **补货与销量隔离**：`E08–E11` + `#01`（真实千问规划，核验工具实参 `days=14` 与不支持 14 天时 0 次 `get_replenishment_calculation`）。
  - **SQL 多目标与直达问数**：`E01–E07`（真实千问生成 SQL，核验编译 SQL 的分组/排序依据/Top N/HAVING 与错误不展示语义）。
  - **执行与授权**：`E25–E28`、`E33–E34`（叠加真实千问与非模型超时/预算/授权钩子）及原 26 道保持项（包括直问英国站、显式深圳仓、`SQL:` 前缀、`"全部都查"`、经营复核）。
- 留存脱敏证据字段：`question`、`trace_id`、`model_used`、`model_audit`（调用次数与各阶段结果）、`elapsed_ms`、真实工具名与关键实参、`evidence`、`missing_items`、`limitations`、`answer_status` 与 `harness_summary`。
- 统计口径严格分列：**规则直达零调用** / **真实千问成功** / **真实千问失败** / **降级** / **未验证**。

### 11.4 待与窗口 B 收口核对项（当前 B 仍为 `B_V3_ROUND4_READY`）

当前读取 [Agent10-上下文交接.md](./Agent10-上下文交接.md) 末行为 `B_V3_ROUND4_READY`，窗口 B 尚未写入第五轮标记 `B_V3_ROUND5_READY`。待窗口 B 完成后，窗口 A 将核对并完成静态最终集成：

1. **E13–E15 组合条件**：核对 `stock_selection.py`、`operations.py` 对“有次品且可用库存为0件”、“次品至少2件且没有预留”与在途条件的同 SKU 同仓联合判断及未解析澄清。
2. **E16–E18 清单销量窗口**：核对 `context_builder.parse_stock_window` 与 `stock_followup.answer` 在含“0件”“补货”措辞下逐组实传 `sales_window_days=14`，确认与 `task_plan.py` / `runtime/goals.py` 窗口口径完全一致。
3. **E19–E21 待检追问与独立数值筛选**：核对礼貌后缀保持上轮待检配对不扩大集合，以及 **E21** `"只看次品库存至少3件的商品"` 在进入 `demo.product` 商品名解析前已正确分流到库存数量筛选（不报 HTTP 400）。
4. **E22–E24 范围与授权**：核对显式海外仓排除国内仓后再核算缺失、跨会话隔离及授权变化丢弃旧证据，与 A 侧 `copilot_graph._execute` / `orchestrator._combine` 无状态升格或重复查库。

### 11.5 静态检查与未验证声明

- **已执行静态检查**：本轮修改的 7 个窗口 A Python 文件通过 `ast.parse`；`git diff --check` 零空白/冲突错误；未改动任何窗口 B 所属文件（含本轮归 B 独占的 `demo.py`）、数据库结构、前端、模型配置或公开 API。
- **明确未运行**：按要求本轮**未运行** pytest、构建、接口调用、数据库操作、真实模型调用或服务启动；**未提交、未推送、未切换或重置分支**。

A_V3_ROUND5_WAITING_FOR_B

---

## 十二、V3.0 第六轮 P0 专项修复与双窗口集成收口

> 本专章记录窗口 A 按 [13-第六轮P0-窗口A-SQL校验与集成.md](../../02-汇报与资料/Agent10-双窗口/13-第六轮P0-窗口A-SQL校验与集成.md) 与第五轮复审报告 [12-第五轮复审与真实千问实测.md](../../02-汇报与资料/Agent10-双窗口/12-第五轮复审与真实千问实测.md) 完成的 P0 修复，以及与窗口 B（已写入 `B_V3_ROUND6_P0_READY`）的最终静态集成核对。**本轮严格限定在 P0 范围，未改动无关 P1/P2 模块，未运行测试、构建、接口、数据库操作、服务或模型调用，未提交、未推送。**

### 12.1 共享时间解析与 6 个 SQL 校验器 P0 漏洞修复

仅修改窗口 A 专属文件：[goals.py](../backend/app/ai/runtime/goals.py) 与新增纯确定性测试 [test_agent10_p0_sql.py](../backend/tests/test_agent10_p0_sql.py)。未修改 B 的 `task_plan.py`、`demo.py`、`restock_guard.py` 或任何补货公式；[nl2sql.py](../backend/app/ai/copilot/nl2sql.py) 经核对已对直达、规划和 `logical is not None` 追问统一调用 `validate_sql_against_goal` 并在执行前拦截（权限复核 403 优先，语义不匹配预算内重试 1 次，仍失败返回 `partial` + `sql_result=None`，不展示错误排名/数值/衍生建议）。

| 编号 / 模块 | 根因 | 第六轮 P0 修复 | 预期结果 |
| --- | --- | --- | --- |
| 共享 `extract_sales_windows`（配合 N01/T01/T02/A15） | `_SALES_WINDOW_RE` 要求必须包含 `近/最近/过去`，导致省略“近”字的 `"按14天销量"` 返回 `[]` | 新增 `_SALES_BASIS_WINDOW_RE`（严格限定为 `按/按照/用/以/基于` + 天/周数 + `销量/日均销量/平均销量`），与 `_SALES_WINDOW_RE` 按文本位置合并有序去重；`extract_restock_target_days` 与 `has_unparseable_restock_target` 同步先剥离 `_SALES_BASIS_PHRASE_RE` | `"按14天销量"` / `"按14天日均销量"` / `"按两周销量"` / `"按十四天销量"` → `[14]`；`"覆盖不足7天"` / `"补到能卖14天"` / `"目标覆盖30天"` / `"按14天补货"` / `"按14天归因窗口"` → `[]` |
| **A04**（额外日期分组） | `validate_sql_against_goal` 只校验子集 `req_dims <= compiled["dimensions"]`，未拒绝未要求的额外分组列 | 从 `sql_views.py` 单一事实源读取各视图强制分区列 `_SQL_VIEW_REQUIRED_DIMS`（`sales/finance -> {currency}`，`ads -> {store, currency, attribution_window}`，`inventory -> set()`），拒绝 `compiled["dimensions"] - req_dims - allowed_required_dims` | `"美国站近7天按 SKU 汇总销量，取前3名"` 额外按 `day` 拆分 → **拦截**；服务端自动补充的 `currency`/`store`/`attribution_window` → **放行** |
| **A05**（擅自加 `LIMIT 1`） | 只在 `req_limit is not None` 时比较，未拒绝模型擅自添加的 `LIMIT` | 增加 `elif compiled["limit"] is not None:` 拦截；该检查针对模型逻辑 SQL 生成的 `canonical`（不含服务端 `MAX_ROWS=50` 分页保护） | `"美国站近7天按 SKU 汇总销量"` 返回 `LIMIT 1` → **拦截** |
| **A06, A10**（额外 `HAVING` 过滤 / 剔除零库存） | 只校验 `req_having <= compiled["having"]`，未拒绝模型擅自追加的筛选条件 | 改为精确集合比对 `req_having != compiled["having"]`（保留标准化十进制与别名解析），同时报缺项与额外未要求条件 | 销量前三追加 `HAVING SUM(quantity) > 1000` → **拦截**；低于 10 件追加 `AND SUM(available) > 0` → **拦截**；`< 10.00` 等价小数与别名 `n < 10` → **放行** |
| **A07**（总量被换成 `AVG`） | 只校验指标列名，且第五轮在 `order_expr` 放宽了 `{agg}_{metric}` | 在 `BusinessGoal` 与 `extract_sql_spec` 新增 `sql_metric_aggs`（默认 `sum`，仅库存显式要求 `平均/均值/最小/最大` 时取对应聚合），移除 `order_expr` 聚合放宽，校验 `req_metric_aggs <= compiled["metric_aggs"]` 与精确 `actual_expr == req_order_expr` | `"按 SKU 汇总可用库存总量，取前3名"` 使用 `AVG(available)` → **拦截**；显式 `"按仓库统计平均可用库存"` 使用 `AVG` → **放行**、误用 `SUM` → **拦截** |
| **A11**（`按店铺和 SKU` 漏 `SKU`） | `_SQL_DIM_PATTERNS` 要求每个维度紧跟 `按/分/各`，漏识别并列列表中的 `SKU` | 新增 `_extract_sql_dimensions`（解析 `按/分/按照 ...` 并列子句并以 `fullmatch` 逐项识别维度，避免 `"按近7天销量"` 误标 `day`；同时支持 `"哪个店铺"` / `"哪款商品"` 等提问形态，保护 `"哪个店最赚钱？"` 合法通过） | `"按店铺和 SKU 汇总销量"` 漏掉 `sku` → **拦截**（`缺少分组维度：SKU`）；同时包含 `store, sku` → **放行** |

### 12.2 A01–A12、E01–E07 与新增测试覆盖

新增 [backend/tests/test_agent10_p0_sql.py](../backend/tests/test_agent10_p0_sql.py)（纯确定性测试，零模型 Mock、零数据库、零网络）：

- `test_r6_p0_shared_extract_sales_windows_contract`（19 组正反例）与 `test_r6_p0_sales_basis_and_restock_target_remain_strictly_separated`。
- `test_r6_p0_e01_to_e05_two_goal_sales_and_ads_validation`、`test_r6_p0_e06_distinct_having_thresholds_and_dedupe`、`test_r6_p0_e07_direct_sql_rejects_wrong_sort_key`。
- `test_r6_p0_a01_to_a12_sql_semantic_matrix`（全覆盖 A01 放行、A02 升序拦截、A03 LIMIT 10 拦截、A04 额外 `day` 拦截、A05 擅自 `LIMIT 1` 拦截、A06 额外 `> 1000` 拦截、A07 `AVG` 替代 `SUM` 拦截、A08 `10.00` 放行、A09 `<= 10` 拦截、A10 额外 `> 0` 拦截、A11 漏 `SKU` 拦截、A12 别名 `n < 10` 放行）。
- `test_r6_p0_explicit_avg_and_mandatory_partitions_stay_accepted`（覆盖显式 `AVG` 正反例、广告/销售强制分区列、A11 正例、`"哪个店最赚钱？"` 店铺维度）。

### 12.3 跨窗口静态集成核对（已确认 `B_V3_ROUND6_P0_READY`）

已重新核对 [Agent10-上下文交接.md](./Agent10-上下文交接.md) 末行存在独立标记 `B_V3_ROUND6_P0_READY`，并逐一静态检查窗口 B 的调用路径：

1. **共享函数复用与无环导入**：[restock_guard.py](../backend/app/ai/copilot/restock_guard.py) 直接复用 `app.ai.runtime.goals` 的 `SUPPORTED_RESTOCK_TARGET_DAYS`、`extract_restock_target_days`、`extract_sales_windows`、`has_unparseable_restock_target`，未复制全局时间解析器，模块依赖严格无环（`goals.py` 仅新增依赖 `sql_views.py`，不反向依赖 `restock_guard.py` / `task_plan.py` / `demo.py`）。
2. **计划路径核对**：[task_plan.py](../backend/app/ai/copilot/task_plan.py) 第 311–316 行快速条件校验新增 `extract_sales_windows(branch_text) != extract_sales_windows(task.quote)`；第 450–466 行 `_bind_restock_parameters` 对无兄弟目标的 gated 分支将整条 `own_clause` 传入 `validate_restock_constraints(quote=t.quote, clause=check_clause)`，确保 `"按14天销量，测算补货"`（含短引文 `"测算补货"`）与 `"测算补货，补到能卖14天"` 均在工具调用前抛出 `ValueError`（0 次调用 `get_replenishment_calculation`）。
3. **直达路径核对**：[demo.py](../backend/app/ai/copilot/demo.py) 第 240–242 行 `resolve()` 与第 424–429 行 `report()` 均调用 `validate_restock_constraints(clause=...)`，失败返回澄清、0 次工具调用、无金额无数量无草稿，且修复了此前误拒 `"按近7天销量，测算补货，目标是30天"` 的逻辑。
4. **安全边界确认**：现有角色、店铺、仓库、币种隔离、只读和人工审批逻辑全部保持原状，未引入草稿或写入行为，未发现本窗口链路内确切越权或未授权写入。

### 12.4 仅记录不修改的 P1/P2 项与未验证声明

- **按范围要求仅记录、未修改**：E01/R05/T04（并列排名完成标签）、E06 无匹配与未执行标签细分、N14（站点汇总读取额度）、E31/T11/N15–N16（`@` 误判邮箱导致经营复核跳过）、T06（双商品工具超时归因与同名缺项带 SKU）、B 侧 N06–N12 及联合问答 JA04/JA08/JP05/JP08。
- **静态检查结果**：7 个本轮涉及文件（`goals.py`、`nl2sql.py`、`restock_guard.py`、`task_plan.py`、`demo.py`、`test_agent10_p0_sql.py`、`test_agent10_p0_restock.py`）全部通过 `ast.parse`（`AST_OK: 7`）；`git diff --check` 零空白或冲突错误。
- **明确未实测**：本轮**未运行** pytest、构建、接口、数据库、真实模型调用或服务；**未暂存、未提交、未推送**。后续经用户授权统一验收时，纯函数用例（`test_agent10_p0_sql.py`、`test_agent10_p0_restock.py`）可独立运行；涉及模型的端到端验收必须使用项目 `bailian_demo` 真实百炼千问通道，禁止 Mock、固定模型动作或回放历史回答，并按规则直达/调用成功/调用失败/回退分别统计。

### 12.5 第六轮 P0 补修（窗口 A：`goals.py` 维度提取、补货目标短语与极值 `LIMIT 1`）

依据第六轮 P0 静态复审结果，窗口 A 仅修改自有文件 [goals.py](../backend/app/ai/runtime/goals.py) 与 [test_agent10_p0_sql.py](../backend/tests/test_agent10_p0_sql.py)（未触碰窗口 B 文件、未改动 `nl2sql.py`）：

| 补修项 | 位置 | 根因与修复内容 | 静态核对结论（未实测） |
| --- | --- | --- | --- |
| **1. [P0] SQL 分组维度漏提导致误拦合法问数** | `goals.py:209-277`（`_SQL_POST_DIM_CUE`、`_SQL_POST_DIM_GAP`、`_SQL_DIM_PATTERNS`、`_SQL_DIM_CLAUSE_RE`、`_SQL_DIM_EXACT_TOKENS`） | 补齐三类高频合法问法：① `哪些 / 哪几款 / 哪几个 / 哪几家` + 维度（`SKU(?!-)/商品/产品/店铺/站点/仓库`）；② 排名/筛选后置对象（如 `广告花费 TOP 5 的商品`、`销量前三名的产品`、`贡献利润最高的店铺`、`可用库存最低的仓库`、`可用库存低于10件的店铺`）；③ `各 / 每 / 哪些 / 哪几` 引导的并列多维度（并扩充 `_SQL_DIM_CLAUSE_RE` 指标前瞻词，支持 `各仓库和SKU的可用库存` 及无 `的` 变体）。同时排除 `SKU-` 编码、`店面/店长/店员` 误匹配。 | `"哪些 SKU 可用库存低于20件"` / `"哪些商品的可用库存低于10件？"` → `{"sku"}`；`"广告花费 TOP 5 的商品"` / `"销量前三名的产品"` → `{"sku"}`；`"贡献利润最高的店铺"` → `{"store"}`；`"可用库存最低的仓库"` → `{"warehouse"}`；`"各仓库和SKU的可用库存"` → `{"warehouse", "sku"}`；A04 额外 `day`、A11 漏 `sku` 继续拦截；`"按近7天销量汇总"` / `"最近七天广告总共花了多少"` / `"可用库存"` / `"深圳仓 SKU-A100 的可用库存"` 不误提维度。 |
| **2. [P1] 补货目标短语同步剥离避免绕过拦截** | `goals.py:116-130`（`_RESTOCK_TARGET_PHRASE_RE`、`_RESTOCK_TARGET_CUE_RE`） | 同步扩展第三分支匹配 `(?<![还只])(?:覆盖至\|覆盖到\|能卖\|够卖\|能撑\|维持) + 数量 + 天/日/周/星期/月`（排除 `还/只` 前缀、排除疑问词 `几/多` 与句尾 `吗/呢/么`），避免把 `"覆盖到14天"` 当作独立库存目标丢弃，同时不误伤独立库存覆盖问题。 | `clause_domains("测算补货，覆盖到14天") == {"restock": "补货"}`；`isolate_task_clause("测算补货，覆盖到14天", "测算补货", "restock") == "测算补货，覆盖到14天"`；`extract_restock_target_days("测算补货，覆盖到14天") == [14]`；`"覆盖到1个月"` / `"能卖半个月"` 命中 `has_unparseable_restock_target`；`"查A100还能卖几天"` / `"覆盖不足7天"` / `"可售覆盖不足7天"` / `"A100能卖14天吗"` 均保留 `"stock"` 域且不触发目标提示。 |
| **3. [P1] 单数极值问法允许合理 `LIMIT 1`** | `goals.py:278-283`（`_SQL_SINGULAR_EXTREME_RE`）、`goals.py:735-737`（`_is_singular_extreme_query`）、`goals.py:765,775,805-813`（`validate_sql_against_goal`） | 区分单数极值问法（`哪个/哪家/哪款/哪一? + 单数维度 ... 最[高低多少好差赚挣]` 或 `最[高低多少好差赚挣]的 + 单数维度`）与全量分组汇总，在 `validate_sql_against_goal` 内按 `source_text`（`goal.source_clause` 优先，避免多目标串扰）对单数极值放行 `LIMIT None` 或 `LIMIT 1`；`LIMIT > 1` 与错误排序方向仍拦截，A05 全量汇总继续严格拦截任何擅自 `LIMIT`（含 `LIMIT 1`）。 | `"哪个店最赚钱？"`（规范化 `"哪个店铺贡献利润最高？"`）、`"美国站最近7天哪款商品销量最高"`、`"可用库存最低的仓库"`、`"贡献利润最高的店铺"` 允许无 `LIMIT` 或 `LIMIT 1`，拦截 `LIMIT 3` 与反向排序；A05 `"美国站近7天按 SKU 汇总销量"`、`"哪些商品可用库存最低"`、`"按店铺汇总贡献利润"`、`"销量最高的3款商品"` 继续拦截 `LIMIT 1`。 |

- **补齐测试**：在 [test_agent10_p0_sql.py](../backend/tests/test_agent10_p0_sql.py) 新增 7 组纯函数确定性正反例测试（`test_r6_sup_extract_sql_dimensions_positive_and_negative`、`test_r6_sup_sql_validator_accepts_newly_extracted_dimensions`、`test_r6_sup_restock_target_phrases_not_dropped_as_stock`、`test_r6_sup_restock_unparseable_target_phrases_detected`、`test_r6_sup_independent_stock_coverage_questions_untouched`、`test_r6_sup_singular_extreme_allows_limit_none_or_one_only`、`test_r6_sup_non_singular_queries_still_reject_limit_one`），无 Mock 模型、无 DB、无网络。
- **跨文件观察（未改动 `nl2sql.py`，供协调者参考）**：`test_agent10_nl2sql.py:63` 的 `"美国站最近七天销量前三名"` 经 `nl2sql.normalize_question` 后为 `"美国站近7天销量前3名"`（因含 `"站"` 未自动补齐 `"按SKU汇总"`），文本中无显式 `SKU/商品/产品` 词，若后续真千问返回 `GROUP BY sku`，`_extract_sql_dimensions` 仍可能返回空集而触发 `extra_dims` 拦截；后续可在统一收口时评估是否放宽 `nl2sql.normalize_question` 对含站点但无显式维度词的排名问法处理。
- **静态检查与未实测声明**：本次编辑的 `goals.py` 与 `test_agent10_p0_sql.py` 均通过 Python `ast.parse`（`AST_OK: 2`）；**未运行 pytest、构建、接口、数据库、服务或真实模型调用，未执行任何 Git 写操作**。待窗口 A/B 本轮补修全部完成后由主协调者做最终核对。

V3_ROUND6_P0_INTEGRATION_READY

---

## 十三、V3.0 第七轮 P1 专项修复（窗口 A：诊断拦截、并列排名完成判定、站点汇总额度与超时归因）

依据第五轮复审报告 [12-第五轮复审与真实千问实测.md](../../02-汇报与资料/Agent10-双窗口/12-第五轮复审与真实千问实测.md) 及第七轮分工，窗口 A 已完成全部 5 项 P1 修复与无 Mock 确定性测试补齐。**本次严格限定在窗口 A 允许的文件边界内，未触碰任何窗口 B 文件、前端、数据库或模型配置；未运行测试、构建、接口、数据库、服务或真实模型调用，未执行任何 Git 写操作。**

### 13.1 修复清单与精确位置

| # / 编号 | 文件与精确行号 | 根因与修复方案 | 静态追踪结论（未实测） |
| --- | --- | --- | --- |
| **1. E31 / T11 / N15–N16** | `answer_modes.py:178-191,205` | 新增 `_INTERNAL_METRIC_REF`（豁免无点号受控内部引用 `SKU-xxx@仓码/店码`，以 `(?![\w.-])` 避免吞掉 `SKU-A100@evil.com`）、收紧 `_SENSITIVE_FACT` 邮箱正则要求域名点号，新增 `contains_sensitive_fact()` 并在 `review()` 中调用。 | `SKU-A100@FBA-US-ONT8`、`SKU-A100@store-amz-us`、`SKU-A300@SZ-CN` 不再误拦；`ops@example.com`、`SKU-A100@evil.com`、`13800138000`、手机号/银行卡/身份证/密钥/URL 继续严格拦截。另核对 `orchestrator.py:888` 入口守卫 `case_advice.UNSAFE` 仅检查用户问题 `q`（非证据），未误拦库存证据；E31/T11/T14 查数前澄清涉及上下文/路由侧，已留待实测联查。 |
| **2. E01 / R05 / T04 / N03 & E06** | `goals.py:921,945-955,1035,1305-1340,1447-1479,1538-1543` | 1）`task_matches_goal` 对 `goal.domain == "sql"` 且 `output` 实际经 `nl2sql` 执行（`output.route == "nl2sql"` 且 `output.sql_result.sql` 通过 `validate_sql_against_goal(..., goal=goal)`）的证据直接放行，不再仅因规划器标 `task.tool="ads"` 等而误判缺项；2）`_goal_label` 新增 `sql_having` 阈值展示（如 `（<10）` / `（<20）`）；3）新增 `_is_valid_empty_sql_result()`，`evaluate_plan_goals` 区分“合法 SQL 已执行且 0 行无截断/无预算跳过/无 `missing_items`”与未执行/校验失败/预算截断，合法空集不再误报缺项。 | 双榜规划标 `tool="ads"` 实走 `nl2sql` 通过校验判定为 `completed`（未执行/错路由/错视图仍拦截）；E06 两条目标标签分别为 `按SKU汇总可用库存（<10）` 与 `（<20）`，合法空集判定为 `completed`（备注“已执行合法查询，当前无匹配结果”），预算跳过空集保持 `partial_evidence`，未执行缺项保留对应阈值标签。 |
| **3. N14** | `orchestrator.py:1190-1204`、`site_summary.py:77-187` | 1）`orchestrator._dispatch` 在进入 `site_summary.answer` 前检查 `request_budget.time_exhausted()` / `reads_exhausted()`，耗尽直接返回预算停止响应（0 次工具调用）；2）`site_summary.answer` 在每次 `tool_registry.invoke` 前复核 `get_active_budget()` 并调用 `consume_read()`；若首项 `get_store_order_totals` 完成后预算耗尽，跳过 `get_profit_breakdown`，经 `verify_user_scope` 复核授权后保留订单汇总，标 `answer_status="partial"`、`missing_items=["贡献利润"]` 与明确预算 `limitations` / `budget_guard` 轨迹（不误报“未查到本期财务流水”）。 | 预耗尽读额度 → 0 次工具调用、`stop_code="read_budget"`；仅余 1 次额度 → 仅查 `get_store_order_totals`，跳过利润、复核授权、返回 `partial` + `missing_items=["贡献利润"]`；授权变化抛 `PermissionError` 丢弃已查订单。 |
| **4. E25 / E26 / T06** | `orchestrator.py:287-325,779-862,1263-1284`、`copilot_graph.py:568-577,1058-1065` | 1）新增 `_infer_part_sku()` 并扩展 `_combine(results, *, sku_labels=None)`，为未含 SKU 的子项 `missing_items` 自动补齐 SKU 前缀（如 `SKU-A100 · 广告数据...`），`_comparison` 显式传入 `part_skus`；2）新增 `_classify_guard_stop()` 并在 `_finalize_audit_trace()` 中严格区分 `tool_timeout`、`read_budget`、`model_budget`、`time_budget`，消除把真实工具超时一律覆盖成 `time_budget` 的缺陷；3）`copilot_graph.joint_facts` 同步区分预算耗尽与真实工具超时，`_preserve_partial_state` 支持超时与预算并存文案。 | 两款商品同名缺项均保留各自 SKU 标签不折叠（已有 SKU 的不重复加前缀）；纯 `tool:* status="timeout"` 归因为 `tool_timeout`，显式预算标记归因为 `time_budget` / `read_budget` / `model_budget`。 |
| **5. P0 问号断言** | `test_agent10_p0_sql.py:395` | 将 `test_r6_sup_restock_target_phrases_not_dropped_as_stock` 中 `isolate_task_clause(...) == clause` 修正为 `== clause.rstrip("？")`。 | 仅改动第 395 行（第 413 行保持原样），对齐 `_MAJOR_SPLIT` 去除句末问号的行为。 |

### 13.2 新增测试与静态检查

- 新增确定性无 Mock 测试 [test_agent10_p1_exec.py](../backend/tests/test_agent10_p1_exec.py)（无 Mock 模型、无网络、不依赖外部 DB），覆盖：`answer_modes.contains_sensitive_fact` 与 `review` 邮箱拦截、双榜 `tool="ads"` 实走 `nl2sql` 完成判定与反例、E06 阈值标签与合法空集/预算空集区分、`site_summary` 预耗尽/余 1 次额度/授权变化、`_combine` 多商品 SKU 缺项保留与 `_classify_guard_stop` 超时 vs 预算归因。
- **静态检查**：全部 7 个编辑/新增 `.py` 文件通过 Python `ast.parse`（`AST_OK: 7`，`test_agent10_p1_exec.py` 清理未使用导入后复查通过）。
- **明确未实测**：本轮**未运行 pytest、构建、接口、数据库、服务或真实百炼模型调用**，未执行任何 Git 写操作。待协调者获授权后统一执行实测与窗口 B 联合核对。

A_V3_ROUND7_P1_READY

---

## 十四、阶段 0（V3 最小收口 · 窗口 A：R7-N03 口语 Top N 与 E31/JP05/JP08 规划边界）

按 [Agent10-V3收口与V4架构演进规划.md](../../02-汇报与资料/Agent10-V3收口与V4架构演进规划.md) 完成阶段 0 两项最小收口，**严格限定在 4 个允许文件内**（未触碰窗口 B 文件、`test_agent10_p0_sql.py` 及其他模块；未运行测试、构建、接口、数据库、服务或模型调用，未执行任何 Git 写操作）。

### 14.1 收口改动与精确位置

| 项 | 文件与精确行号 | 改动说明 | 静态追踪结论（未实测） |
| --- | --- | --- | --- |
| **1. R7-N03 口语 Top N** | `goals.py:289-294,600` | `_SQL_LIMIT_RE` 新增第三分支 `(?:最[高低多少好差])\s*的?\s*([\d零一二两三四五六七八九十]+)\s*(?:个\|名\|款\|家\|条)`；`extract_sql_spec` 同步读取 `match.group(3)`。降序/升序继续复用既有 `_SQL_DESC_RE` / `_SQL_ASC_RE`（`高/多/好` → `desc`，`低/少/差` → `asc`）。 | `"美国站最近7天销量最高的三个SKU"` → `view="sales", dim="sku", sort="desc", limit=3, order_expr="sum_quantity"`；`"广告花费最多的三个SKU"` → `view="ads", dim="sku", sort="desc", limit=3, order_expr="sum_spend"`；`"可用库存最低的2个仓库"` → `view="inventory", dim="warehouse", sort="asc", limit=2`；均放行对应 `LIMIT`，拦截 `LIMIT 10` 或无 `LIMIT`。A05（`"美国站近7天按 SKU 汇总销量"`）仍 `limit=None` 并拦截 `LIMIT 1`/`LIMIT 3`；单数极值（`"哪个店铺贡献利润最高？"`、`"美国站最近7天哪款商品销量最高"`）仍 `limit=None` 且保留 `LIMIT None`/`LIMIT 1` 行为。 |
| **2. E31 / JP05 / JP08 规划边界** | `orchestrator.py:85-86` | 经核对 `orchestrator.py`（`_comparison`、`_single_report`、`_joint_goal` 及入口守卫）均未前置拦截 E31/JP05/JP08，故仅在 `SYSTEM` 第 3 条精炼补充 2 句引导：① 单品利润/广告并问口径、公式、审批规则或“哪些费用未计入/头程物流费算进去了吗”直选 `{"tool":"joint"}`（不拆多步、不走物流工具）；② 单品库存风险诊断附“给出经营建议/分析风险”直选 `{"tool":"stock"}`（服务端自动触发经营建议分析，不拆子任务）。 | 不增加冗余规则、不改任何安全与权限边界，未做多余结构改动。 |

### 14.2 补充测试、跨文件提醒与静态检查

- **新增确定性测试**：[test_agent10_p1_exec.py](../backend/tests/test_agent10_p1_exec.py) 新增 `test_stage0_r7_n03_colloquial_top_n_validation`（L444）与 `test_stage0_r7_n03_a05_and_singular_extreme_unchanged`（L473），覆盖三条口语 Top N 正反例、R7-N03 双目标拆分、A05 拦截 `LIMIT 1`/`LIMIT 3` 与单数极值保持 `limit=None`。
- **需协调者同步注意的既有断言（未越权编辑 `test_agent10_p0_sql.py`）**：[test_agent10_p0_sql.py](../backend/tests/test_agent10_p0_sql.py) 第 496–503 行 `test_r6_sup_non_singular_queries_still_reject_limit_one` 中 `"销量最高的3款商品"` 此前因 `_SQL_LIMIT_RE` 未识别而断言拒绝理由包含 `"未要求条数限制"`；本次按要求识别出 `limit=3` 后，传入 `LIMIT 1` 仍会被拦截，但理由将变为 `"条数限制应为前 3 名，实际为 1"`。后续获授权编辑/运行测试时需同步更新该条用例断言（或移至口语 Top N 用例）。
- **静态检查**：3 个编辑过的 `.py` 文件（`goals.py`、`orchestrator.py`、`test_agent10_p1_exec.py`）均通过 Python `ast.parse`（`AST_OK: 3`）。
- **明确未实测**：本轮**未运行 pytest、构建、接口、数据库、服务或真实模型调用**，未执行任何 Git 写操作。

A_V3_STAGE0_WRAPUP_READY
