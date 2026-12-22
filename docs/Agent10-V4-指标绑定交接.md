# Agent 10 V4 切片 3 · 单品销量与广告指标绑定

2026-12-22 · `work/liupeiyang` · 基线 `9198fed` · 窗口 B · **仅静态检查，未实测**

## 接入契约

调用 [bind_metric_ir](../backend/app/ai/copilot/ir_metric_binder.py) 时传入服务端会话、当前用户、已解析的 `IntentIR`，以及关键字参数 `question` 和 `params`。绑定器只核对授权目录与参数，不查询销量或广告事实，不调用业务工具或模型。

| 结果 | 路由处理 |
|---|---|
| `ready` | 读取 `domain`、`sku_code`、非空的 `store_id` 和 `sales_window_days`。保留 `bound.question` 原文，按既有预算和验权流程执行。 |
| `clarify` | 展示 `clarify_message` 后停止。写请求优先拦截，路由可按 `ir.is_write_request` 标为拒绝。 |
| `fallback` | 不携带执行参数，交回原有专用链路。 |
| `PermissionError` | 保留原始权限拒绝，不能转为空结果、澄清或宽范围查询。 |

已核对窗口 A 当前的 [v4_router.py](../backend/app/ai/copilot/v4_router.py)。库存补货及 SQL 分支回落后，`_apply_v4_metric_ir` 先绑定，只有 `ready` 才消耗读取预算并把原问题与已验证的非空字段交给 `execute`。`tool` 标明预期工具，`sources` 标明各字段来自页面、IR 或原问句，分别记作 `page`、`ir` 和 `question`。

## 权限与回落边界

- 只接管单一销量或广告域的单品事实请求。方法、题设、诊断、续问、显式查询模式、条件、多商品、分组、排名、聚合、筛选、联合手册、投放决策、关键词、趋势与绝对日期等保留原路由。模型歧义文本不回显。
- 先检查对应模块、广告金额权限和授权店铺。仓库限定即使不支持，也要先逐一验权。无权店仓原样抛出 `PermissionError`，已授权的仓库限定提示改按店铺查询。
- 复用 [ir_sql_binder.py](../backend/app/ai/copilot/ir_sql_binder.py) 第 78–138 行的 `_scope`、`_check_sku` 与 `_window`，经[切片 1 实体合并](../backend/app/ai/copilot/ir_binder.py)核对页面、IR 和原文，执行 `CatalogScope.require_sku` 与授权刊登校验。指定店铺需存在对应刊登。无 SKU 时回落，全店概览不会自动挑选商品。
- 页面天数须为整数，布尔值与数字字符串都不接受。按原有日期归一化和 `PERIOD` 区分统计周期与广告归因窗口。多个周期或来源冲突先澄清。显式窗口交给注册表对相应工具校验 1 至 30 天。未指定时保留 `None`，下游省略该参数。
- 销量可在未指定店铺时按授权店铺分列。广告必须有店铺才能进入 `ready`。缺店铺时，未指定周期或明确 7 天回落，其他合法周期先澄清。即使仅有一个可见刊登也不自动选店。原问句供 [metric_plan](../backend/app/ai/copilot/metrics.py) 保留 SB、SP、活动编号和点击归因窗口。

## 验证与待办

[确定性测试](../backend/tests/test_agent10_v4_metric_binder.py) 使用独立 SQLite 内存目录、真实权限对象及 `tool_tracker_scope`，对业务工具调用数断言为零。覆盖授权和冲突并存、品名歧义、缺刊登、默认与边界周期、原问题补齐、专有场景回落，以及 14 天广告报表与 7 天点击归因共存。

两个新增 Python 文件均通过 `ast.parse`（`AST_OK: 2`）。未运行 pytest、构建、接口、数据库、服务或模型，未执行 Git 写操作。待统一授权后复核真实目录、灰度路由、下游工具实参、调用次数与 V3 回落行为。

B_V4_SLICE3_READY
