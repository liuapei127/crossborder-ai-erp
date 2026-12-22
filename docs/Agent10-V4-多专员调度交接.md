# Agent 10 V4 阶段 4 · 多专员只读调度交接说明（窗口 A）

## 一、变更文件清单
1. `backend/app/ai/copilot/intent_ir.py`
   - `DomainKind` 新增 `"supplier"` 与 `"listing"`（完整 12 域）。
   - `IntentIR.domains` 的 `max_length` 由 `4` 放宽至 `5`。
   - `SYSTEM_PROMPT` 紧凑补充单域深度诊断/评估/洞察/优化规则，保持单行 JSON 约束及阶段 1–3 既有分类（普通简单查数仍为 `fact_query`）。
2. `backend/app/ai/copilot/specialist_hub.py`（新建）
   - 定义 `SpecialistSpec`、`SPECIALIST_SPECS`（8 个严格只读专员）、`BoundSpecialistRequest`、`bind_specialist_ir`、`run_specialist`。
   - 严格无环：仅依赖叶子/运行时模块，未导入 `orchestrator.py` 或 `v4_router.py`。
   - 实际调用入口：适配 `app.ai.registry.agent_registry.get(scenario_key).handler(db=db, user=user, params=params)`（核实 `AgentRegistry` 无 `.invoke()` 方法），同时支持 `invoker` 参数注入供单测使用。
3. `backend/app/ai/copilot/v4_router.py`
   - 新增 `_apply_v4_specialist_ir(...)`，在 `apply_v4_ir` 中挂载于 `_apply_v4_diagnostic_ir` 之后作为第 5 级分流。
   - 支持可选 `specialist_runner=None` 注入（`apply_v4_ir` 与 `try_handle` 均向后兼容）。
   - 专员自身已完成综合研判，`_apply_v4_specialist_ir` 不重复调用 `answer_modes.review`。
   - 追踪链顺序：`v4_intent_ir` → `specialist:Agent XX` → 专员自身原始 `graph_trace`。
4. `backend/tests/test_agent10_v4_specialist.py`（新建）
   - 7 组纯确定性、零模型、零网络、内存 SQLite 测试，覆盖 IntentIR 扩展、单域绑定与澄清、不抢既有路径、403 越权守卫、只读安全不变量与预算耗尽、`v4_router` 端到端路由追踪链、调用后 `verify_user_scope` 与 AST 无环校验。
5. `docs/Agent10-V4-多专员调度交接.md`（本文件）

## 二、8 个只读专员权限与参数映射（已逐一核对源码）

| 域 (`domain`) | `scenario_key` | 专员 | 模块与特殊权限 | SKU/仓库要求 | 透传只读参数（显式白名单） |
|---|---|---|---|---|---|
| `supplier` | `supplier_evaluation` | Agent 02 供应商评估 | `procurement`；角色限 `admin/buyer/approver`；需 `money` + `cost` + 至少 1 授权仓 | 可无 SKU；支持 `warehouse_id` | `question`(<=400), `sku_code`, `store_id`, `warehouse_id`, `sales_window_days`(7/14/30), `period_days`(7..730) |
| `listing` | `listing_optimization` | Agent 03 Listing 优化 | `catalog` | 必选唯一 SKU + 唯一站点（单刊登自动补店铺，多站点澄清） | `question`, `sku_code`, `store_id` |
| `sales` | `sales_anomaly` | Agent 04 销售异常诊断 | `sales` | 可无 SKU；不支持 `warehouse_id` | `question`, `sku_code`, `store_id`, `sales_window_days`(1..30) |
| `ads` | `ad_diagnosis` | Agent 05 广告投放诊断 | `ads`（且 `UserContext.require_scenario` 强校验 `inventory`，除非 `cross_domain` 放行）+ `money` | 可无 SKU；不支持 `warehouse_id` | `question`(<=600), `sku_code`, `store_id`, `sales_window_days`(1..30) |
| `stock` | `inventory_health` | Agent 06 库存健康与风险 | `inventory` + 至少 1 授权仓 | 可无 SKU；支持 `warehouse_id` | `sku_code`, `store_id`, `warehouse_id`, `sales_window_days`(7/14/30) |
| `logistics` | `logistics_eta_risk` | Agent 07 物流 ETA 与履约风险 | **`logistics`**（已核实 `security.py` 与 `eta_investigation/contracts.py`）+ 至少 1 授权仓 | 可无 SKU；支持 `warehouse_id` | `question`(<=240), `sku_code`, `store_id`, `warehouse_id`, `sales_window_days`(7/14/30) |
| `profit` | `profit_attribution` | Agent 08 利润分析与归因 | `finance`（兼容 `pm` + `ai_workbench`）+ `money` + `cost` | 可无 SKU；不支持 `warehouse_id` | `question`, `sku_code`, `store_id`, `sales_window_days`(1..30) |
| `returns` | `return_insights` | Agent 09 售后与退货洞察 | `rma` | 可无 SKU；不支持 `warehouse_id` | `sku_code`, `store_id`, `days`(1..90；已适配 `feedback.Scope(extra="forbid")`，不传 `question`/`sales_window_days`) |

## 三、架构边界与安全不变量
- **不抢既有路径**：仅承接单域 `task_kind="diagnostic"`；排除多 SKU、`group_by`/`top_n`/`sort_dir`/`agg`/`singular_extreme`/`filters`/`has_condition`/`condition_threshold_days`/`query_mode`/`assumptions`、命中 `GUIDANCE` 的手册联合问答；`sales`/`ads`/`stock`/`profit` 额外要求包含深度诊断/分析/评估/归因/健康/优化意图且非简单查数。
- **严格 403 越权上抛**：前置调用 `require_roles`、`require_scenario`、模块权、`can_view_money`/`can_view_cost`、授权仓/店铺及 `ir_sql_binder._scope`；任何越权原样抛出 `PermissionError`，在 `v4_router` 转为 `answer_status="denied"`。
- **硬性只读自检**：
  - `ir.is_write_request` 在绑定阶段直接返回 `clarify` 拒绝；
  - 仅通过白名单构造 `specialist_params`，彻底剥离 `mode`/`create_draft`/`action`/`adoption`/`strategy`/`extra`/`user*`/`role`/`allowed_*`；
  - `run_specialist` 在预算校验通过后消耗 1 次读取额度，调用前后均执行 `verify_user_scope(db, user, load_user=scheduled_user)`；
  - 调用结束检查 `db.new/dirty/deleted`，若非空立即 `db.rollback()` 并抛出 `RuntimeError` 安全阻断；
  - 若专员意外返回非空 `draft_ref`，记录 `readonly_guard` 告警、清空 `draft_ref=None`、降为 `answer_status="partial"`。

## 四、静态审查与需协调事项
- 本窗口严格遵守红线，**未运行** `pytest`、构建、数据库或真实模型调用，**未修改**窗口 B 文件（`diagnostic.py`、`test_agent10_v4_diagnostic.py`、`docs/Agent10-V4-综合诊断交接.md`），**未执行**任何 Git 写操作。
- **实测提示**：协调者获授权后可运行 `pytest backend/tests/test_agent10_v4_specialist.py` 及既有 `test_agent10_v4_*.py` 回归验证，重点关注：
  1. `Agent 07` 模块权已按实际代码校准为 `logistics`；
  2. `Agent 09` 参数已按 `feedback.Scope(extra="forbid")` 校准为 `days` 且不传 `question`；
  3. 若需为 `approver` 开放无 `procurement` 模块但有 `ai_workbench` 的 `Agent 02` 调度，请与 `security.py` 的 `cross_domain` 配置对齐。
  4. 本轮 `try_handle` 未改 `orchestrator.py` 的调用签名，新参数 `specialist_runner=None` 保持默认向后兼容；同时注意 `orchestrator.py` / `v4_router.py` 中的 `permission_error` 前置检查如对单域专员问题有预拦截，需结合实测用例核对。

A_V4_STAGE4_READY
