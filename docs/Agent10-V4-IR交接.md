# Agent 10 V4 切片 1 交接（窗口 A：ToolCapability + IntentIR + 灰度开关）

2026-12-22 · 基线 `work/liupeiyang` / `5bd981b` · 设计蓝图：[Agent10-V4-Intent-IR与工具契约架构设计.md](../../02-汇报与资料/Agent10-V4-Intent-IR与工具契约架构设计.md)

> **未实测声明**：本切片仅完成代码编写、无 Mock 确定性单元测试补齐与 Python `ast.parse` 静态语法检查（`AST_OK: 7`）。**未运行 pytest、构建、接口、数据库、服务或真实百炼模型调用，未执行任何 Git 写操作。**

---

## 1. 交付文件清单与精确位置

| 文件 | 类型 | 变更摘要与精确行号 |
| --- | --- | --- |
| [backend/app/core/config.py](../backend/app/core/config.py) | 修改 | L110 新增灰度开关 `copilot_v4_ir_enabled: bool = False`（默认关闭，确保 V3 零回归） |
| [backend/app/ai/registry.py](../backend/app/ai/registry.py) | 修改 | L20 新增 `@dataclass(frozen=True) class ToolCapability`（含 `to_metadata()`）；L51 新增 `BUILTIN_TOOL_CAPABILITIES`（4 个核心只读工具权威契约）；`RegisteredTool` 增加可选 `capability`；`register(..., capability=None)` 与 `invoke(...)` 100% 向后兼容；L129 新增 `get_capability(name)`；L135 新增 `validate_parameters(...) -> int \| None`；L214 `list_metadata()` 暴露脱敏能力元数据。零 `copilot.*` / `goals.py` 导入，依赖严格无环 |
| [backend/app/ai/agents/procurement/tools.py](../backend/app/ai/agents/procurement/tools.py) | 修改 | L14 导入、L91 为 `get_replenishment_calculation` 绑定 `capability=BUILTIN_TOOL_CAPABILITIES["get_replenishment_calculation"]`（未改计算逻辑） |
| [backend/app/ai/agents/inventory/tools.py](../backend/app/ai/agents/inventory/tools.py) | 修改 | L10 导入、L21 为 `get_sku_inventory` 绑定 `capability=BUILTIN_TOOL_CAPABILITIES["get_sku_inventory"]`（未改计算逻辑） |
| [backend/app/ai/agents/sales_ads/tools.py](../backend/app/ai/agents/sales_ads/tools.py) | 修改 | L15 导入、L26 与 L67 分别为 `get_sku_sales_metrics`、`get_ad_metrics` 绑定对应 `BUILTIN_TOOL_CAPABILITIES`（未改计算逻辑） |
| [backend/app/ai/copilot/intent_ir.py](../backend/app/ai/copilot/intent_ir.py) | 新增 | 定义 `TaskKind`、`DomainKind`、`FilterSpec`（L55）、`IntentIR`（L63，Pydantic v2 `extra="forbid"`）、`validate_intent_ir_json()`（L148）与预算受控的 `parse_intent_ir()`（L183） |
| [backend/tests/test_agent10_v4_ir.py](../backend/tests/test_agent10_v4_ir.py) | 新增 | 纯确定性无 Mock 单元测试（灰度开关默认 `False`、4 工具契约与参数校验、6 种 `task_kind`、参数分离与 SKU 规范化、`extra="forbid"` / 非法 JSON 拒绝、`parse_intent_ir` 预算耗尽 0 次模型调用返回 `budget_exhausted`） |
| [docs/Agent10-V4-IR交接.md](./Agent10-V4-IR交接.md) | 新增 | 本交接文档 |

---

## 2. 供窗口 B 消费的固定公共契约

### 2.1 灰度开关

```python
from app.core.config import settings
settings.copilot_v4_ir_enabled  # bool, 默认 False (环境变量 COPILOT_V4_IR_ENABLED)
```

### 2.2 统一工具能力契约（`app.ai.registry`）

```python
from app.ai.registry import BUILTIN_TOOL_CAPABILITIES, ToolCapability, tool_registry

cap: ToolCapability | None = tool_registry.get_capability("get_replenishment_calculation")

target_days: int | None = tool_registry.validate_parameters(
    "get_replenishment_calculation",
    sales_window_days=7,
    target_cover_days=30,
    metric=None,
    agg=None,
    extra_windows=(),
    extra_targets=(),
    unparseable_target=False,
)
```

已登记的 4 个内置权威契约（即使独立单测未导入 `agents/*/tools.py` 也可通过 `get_capability` / `validate_parameters` 命中）：

| 工具名 | 销量窗口约束 | 目标覆盖约束 | 指标 / 聚合 / 必填范围 | 只读 / 草稿 |
| --- | --- | --- | --- | --- |
| `get_replenishment_calculation` | `supported_sales_windows={7}` | `supported_target_days={30}` | `required_scopes={"sku"}` | `read_only=True`, `creates_draft=False` |
| `get_sku_inventory` | `supported_sales_windows={7, 14, 30}` | `None` | `supported_metrics={"available","coverage_days","inbound","average_age"}`；`supported_aggs={"sum","avg","min","max"}` | `read_only=True`, `creates_draft=False` |
| `get_sku_sales_metrics` | `sales_window_range=(1, 30)` | `None` | — | `read_only=True`, `creates_draft=False` |
| `get_ad_metrics` | `sales_window_range=(1, 30)` | `None` | — | `read_only=True`, `creates_draft=False` |

校验文案兼容说明：对 `get_replenishment_calculation` 的冲突/不可解析/不支持目标或销量窗口异常文案，严格保留既有关键词（`"冲突"`、`"目标覆盖天数"`、`"仅支持目标覆盖 30 天"`、`"7 天销量"`），供 `restock_guard.py` 与 `ir_binder.py` 无缝复用且兼容 V3 全部单测。

### 2.3 `IntentIR` 模型与解析器（`app.ai.copilot.intent_ir`）

```python
from app.ai.copilot.intent_ir import (
    DomainKind,
    FilterSpec,
    IntentIR,
    TaskKind,
    parse_intent_ir,
    validate_intent_ir_json,
)

# 1. 纯校验（剥离可选 markdown 代码围栏，严格 extra="forbid"，A100 -> SKU-A100，保序去重）
ir = validate_intent_ir_json(raw_json_str)

# 2. 真实千问解析（受 get_active_budget() 约束，使用 fast=True + meter.phase="结构化意图解析"）
ir, model_used, error_code = parse_intent_ir(
    question,
    turns_summary=(),      # 仅抽取每轮 question/reply 截断文本
    page_filters=None,     # 仅透传 sku_code/store_id/warehouse_id/sales_window_days/active_metric
    timeout=8.0,
)
```

`error_code` 取值：`None`（成功）、`"empty_question"`、`"budget_exhausted"`（0 次模型调用）、`"channel_disabled"`、`"model_unavailable"`、`"invalid_ir"`（输出未通过 Pydantic 校验，绝不伪造参数）。

### 2.4 示例 `IntentIR` JSON

```json
{
  "task_kind": "fact_query",
  "domains": ["stock", "restock"],
  "sku_codes": ["SKU-A100"],
  "sites": ["US"],
  "warehouses": ["美西仓"],
  "sales_window_days": 14,
  "condition_threshold_days": 7,
  "target_cover_days": 30,
  "stock_metric": "coverage_days",
  "has_condition": true,
  "is_write_request": false,
  "needs_decision_review": false,
  "confidence": 0.92
}
```

---

## 3. 安全边界与待联调项

- **安全与隔离**：`IntentIR` 永不含 `user_id`、`role`、权限清单或 SQL；`parse_intent_ir` 对 `turns_summary` 与 `page_filters` 做字段白名单与长度截断；`list_metadata()` 仅暴露脱敏布尔/数组能力元数据，不暴露内部提示模板。
- **待窗口 B 交付后统一挂载**：
  1. 本切片按分工未修改 `orchestrator.py`；待窗口 B 交付 `ir_binder.py`、`restock_guard.py` 与 `B_V4_SLICE1_READY` 后，再统一在 `orchestrator.py` 挂载 `settings.copilot_v4_ir_enabled` 灰度入口。
  2. 获测试授权后先执行 `test_agent10_v4_ir.py`、`test_agent10_v4_binder.py` 及既有 V3 无模型回归（开关关闭零回归），再在 `bailian_demo` 下开启开关开展 V3 vs V4 真实千问同题对照评测。

---

## 4. 静态检查结果

- `python ast.parse`：全部 7 个新增/修改 `.py` 文件通过（`AST_OK: 7`）。
- 明确未运行 pytest、构建、接口、数据库、服务或真实模型调用，未执行任何 Git 写操作。

A_V4_SLICE1_READY

---

## 5. 切片 2 增量交付（IntentIR 驱动 SQL 语义校验与报错去内部名）

2026-12-22 · 基线 `work/liupeiyang` / `3cb2ba6` · 仅编辑允许的 5 个文件，零重叠窗口 B 文件。

### 5.1 改动文件与精确行号

| 文件 | 精确行号 | 改动摘要 |
| --- | --- | --- |
| [backend/app/ai/registry.py](../backend/app/ai/registry.py) | L77-L82, L155 | 新增 `_TOOL_DISPLAY_NAMES`（库存查询/补货测算/销量查询/广告查询），`validate_parameters(...)` 面向用户的 `ValueError` 文案改为中文业务名称（不再暴露 `get_sku_inventory` 等内部工具名），修复 `S1-S02`；`get_replenishment_calculation` 既有报错关键词（`"冲突"`、`"目标覆盖天数"`、`"仅支持目标覆盖 30 天"`、`"7 天销量"`）100% 保留。 |
| [backend/app/ai/copilot/intent_ir.py](../backend/app/ai/copilot/intent_ir.py) | L35-L40, L62-L72, L95-L96, L127, L156-L160 | 新增 `SqlMetricKind`（18 个指标）；扩展 `FilterSpec.field` 至 20 项；`IntentIR` 新增带默认值的 `sql_metrics`（保序去重）与 `singular_extreme: bool = False`（保持 `extra="forbid"` 与切片 1 向后兼容）；校准 `SYSTEM_PROMPT` 补充 `sql_metrics`、`group_by`、`singular_extreme` vs `top_n` 及 `filters` 引导（保持单行紧凑 JSON）。 |
| [backend/app/ai/runtime/goals.py](../backend/app/ai/runtime/goals.py) | L735-L798, L804-L855 | 新增 `_SQL_DOMAIN_TO_VIEW`、`_SQL_VIEW_MEASURES`（直接复用 `SALES/INVENTORY/ADS/FINANCE` 视图单一事实源）与纯函数 `sql_spec_from_ir(ir, *, view_override=None)`（零文本正则、鸭子类型零循环导入）；扩展 `validate_sql_against_goal(..., ir=None)`：当 `goal is None and ir is not None` 时直接消费 `sql_spec_from_ir`（含 `allow_limit_one`），不跑 `_is_singular_extreme_query` 正则；`ir is None` 时 100% 保持 V3 原行为。 |
| [backend/tests/test_agent10_v4_ir.py](../backend/tests/test_agent10_v4_ir.py) | L230, L266, L296, L339, L385 | 新增 5 组纯确定性无 Mock 测试：`test_v4_s2_registry_errors_use_display_names_without_internal_tool_ids`、`test_v4_s2_intent_ir_sql_metrics_singular_extreme_and_extended_filters`、`test_v4_s2_sql_spec_from_ir_and_validate_top_n_matrix`、`test_v4_s2_ir_inventory_agg_and_having_validation`、`test_v4_s2_ir_singular_extreme_vs_full_summary_a05`。 |

### 5.2 供窗口 B 消费的切片 2 接口契约

```python
from app.ai.copilot.intent_ir import IntentIR, SqlMetricKind, FilterSpec
from app.ai.runtime.goals import sql_spec_from_ir, validate_sql_against_goal

spec = sql_spec_from_ir(ir, view_override=view_name)
# keys: view, metrics, metric_aggs, dimensions, sort, limit, order_expr, having, allow_limit_one

ok, reasons = validate_sql_against_goal(question, canonical_sql, view_name=view_name, ir=ir)
```

### 5.3 静态检查与未实测声明

- `python ast.parse`：全部 4 个修改的 `.py` 文件通过（`AST_OK: 4`）；无循环导入（`goals.py` 仅使用鸭子类型读取 `ir`，未导入 `intent_ir.py`）。
- 明确**未运行 pytest、构建、接口、数据库、服务或真实模型调用**，未执行任何 Git 写操作；待窗口 B 切片 2 完成后由协调者统一挂载与实测。

A_V4_SLICE2_READY

---

## 6. 切片 3 增量交付（V4 统一路由器下沉、SQL 续问零模型短路与单品销量/广告接线）

2026-12-22 · 基线 `work/liupeiyang` / `9198fed` · 仅编辑/新增允许的 4 个文件，零重叠窗口 B 文件。

### 6.1 改动文件与精确行号

| 文件 | 精确行号 | 改动摘要 |
| --- | --- | --- |
| [backend/app/ai/copilot/v4_router.py](../backend/app/ai/copilot/v4_router.py) | 新增（515 行）：`_try_sql_followup_short_circuit`（L140）、`_apply_v4_sql_ir`（L196）、`_apply_v4_metric_ir`（L279）、`apply_v4_ir`（L340）、`try_handle`（L455） | 抽离并内聚全部 V4 路由辅助函数，严格无环（绝不导入 `orchestrator.py`）。`try_handle` 在 `parse_intent_ir` 前新增 SQL 续问零模型短路（沿用 `intent.continue_sql` -> 复核权限/仓库 -> 预算守卫 -> `intent.sql_result` -> 头部插入 `v4_intent_ir` 轨迹，修复 `S2-Q03` 多走一次 IR 解析）；`apply_v4_ir` 按顺序串联切片 1（`bind_stock_or_restock_ir`）→ 切片 2（`bind_sql_ir`）→ 切片 3（`bind_metric_ir`）。 |
| [backend/app/ai/copilot/orchestrator.py](../backend/app/ai/copilot/orchestrator.py) | 净减 277 行（1894 → 1617 行）；L921 兼容别名、L1127 调用 `v4_router.try_handle` | 移除已抽离的 `_v4_turns_summary`、`_v4_restock_question`、`_apply_v4_sql_ir`、`_apply_v4_ir`、`_try_v4_ir_slice1` 实现并瘦身；保留 `_apply_v4_ir = v4_router.apply_v4_ir` 与 `_try_v4_ir_slice1 = v4_router.try_handle` 兼容别名，`_dispatch` 原有守卫（开关、`acknowledgement`、`parse_rule`、`stock_followup.requested`、`_comparison`）保持不变并透传 `last=last`。 |
| [backend/tests/test_agent10_v4_canary.py](../backend/tests/test_agent10_v4_canary.py) | L419, L471, L539 | 保留既有 8 组切片 1/2 单测，新增 3 组纯确定性无 Mock 测试：`test_slice3_sql_followup_short_circuits_without_model_call`、`test_slice3_single_sku_ads_and_sales_route_directly`、`test_slice3_metric_ir_denies_unauthorized_site_and_module`。 |

### 6.2 对齐窗口 B 契约

- 直接导入并调用窗口 B 约定的 `from .ir_metric_binder import BoundMetricQuery, bind_metric_ir`，处理 `PermissionError`（转 403 `denied`）、`fallback`（返回 `None` 交回 V3）、`clarify`（拒绝写操作或澄清并写入 `v4_intent_ir` 轨迹）与 `ready`（预算扣减、清理旧参数后仅透传非空 `sku_code`/`store_id`/`sales_window_days` 与 `bound.question`，调用 `execute(db, user, clean_args, (bound.domain, None))`）。

### 6.3 静态检查与未实测声明

- `python ast.parse`：3 个新增/修改 `.py` 文件全部通过（`AST_OK: 3`）；依赖严格无环（`v4_router.py` 不导入 `orchestrator.py`）。
- 明确**未运行 pytest、构建、接口、数据库、服务或真实模型调用**，未执行任何 Git 写操作；待窗口 B `ir_metric_binder.py` 就绪后由协调者统一实测。

A_V4_SLICE3_READY

---

## 7. 阶段 2 增量交付（跨专员综合经营诊断与情景推演接线）

2026-12-22 · 基线 `work/liupeiyang` / `d42cc08` · 仅编辑允许的 5 个文件，零重叠窗口 B 文件。

### 7.1 改动文件与精确行号

| 文件 | 精确行号 | 改动摘要 |
| --- | --- | --- |
| [backend/app/ai/copilot/intent_ir.py](../backend/app/ai/copilot/intent_ir.py) | L143-L144 | 在 `SYSTEM_PROMPT` 补充两条简洁规则（不破坏单行紧凑 JSON 与阶段 1 解析）：① 围绕具体商品同时询问 2 个及以上经营维度时填 `task_kind="diagnostic"`、`domains` 按顺序填齐、`needs_decision_review=true`、`group_by=[]`、`assumptions=[]`；② 承接上一轮综合诊断提出情景追问（如“如果预算增加 20% 呢？”、“如果日销涨 15% 呢？”）时填 `task_kind="followup"`、`assumptions` 仅填极简短语。 |
| [backend/app/ai/copilot/v4_router.py](../backend/app/ai/copilot/v4_router.py) | L29, L342-L418, L421-L483, L610 | 导入 `answer_modes` 与 `.diagnostic`（`BoundDiagnosticRequest`、`bind_diagnostic_ir`、`run_diagnostic`）；新增 `_apply_v4_diagnostic_ir(...)`（不重复 `consume_read()`，`comprehensive` 且 `answered`、有证据、未注入 `diagnostic_runner` 且通道开启时受预算守卫按需调用 `answer_modes.review`，预算不足保留确定性事实并记录 `decision_review` fallback，头部插入 `v4_intent_ir` 轨迹）；`apply_v4_ir` 新增可选 `last`/`diagnostic_runner` 参数并在三级绑定均 `fallback` 后调用 `_apply_v4_diagnostic_ir`；`try_handle` 透传 `last=last`。 |
| [backend/app/ai/copilot/answer_modes.py](../backend/app/ai/copilot/answer_modes.py) | L60, L85 | `classify(result)` 对 `result.route == "diagnostic"` 返回 `"decision"`；`DIAGNOSTIC_SOURCES` 新增 `"what_if_simulation"`。 |
| [backend/tests/test_agent10_v4_canary.py](../backend/tests/test_agent10_v4_canary.py) | L605, L646, L691 | 新增 3 组纯确定性无 Mock 测试：`test_stage2_comprehensive_diagnostic_routes_to_runner`、`test_stage2_what_if_followup_inherits_diagnostic_scope`、`test_stage2_diagnostic_denies_unauthorized_store_or_domains`。 |

### 7.2 兼容性与静态核对

- **`conditions.parse_rule` 兼容检查**：核对 `backend/app/ai/copilot/conditions.py` 第 52–65 行 `condition_in(q)`，要求命中 `r"库存|可用|可售|覆盖|补货|在途|库龄|待检|预留|日均销量"`；`"如果预算增加 20% 呢？"` 不含这些库存词，安全返回 `False`（不会被 `orchestrator.py` 的 `parse_rule` 守卫误拦）。
- **静态检查**：4 个修改的 `.py` 文件均通过 Python `ast.parse`（`AST_OK: 4`）；依赖严格无环（`v4_router.py` 不导入 `orchestrator.py`）。
- **未实测声明**：明确**未运行 pytest、构建、接口、数据库、服务或真实模型调用**，未执行任何 Git 写操作；待窗口 B `diagnostic.py` 交付后由协调者统筹实测。

A_V4_STAGE2_READY
