# Agent 10 V4 切片 2 · SQL 绑定器交接

2026-12-22 · `work/liupeiyang` · 基线 `3cb2ba6` · 窗口 B · **未实测**

## 1. 灰度接入

在原有身份、只读和预算守卫内，复用本轮已解析的 [IntentIR](../backend/app/ai/copilot/intent_ir.py)。由协调者在编排器调用 [bind_sql_ir](../backend/app/ai/copilot/ir_sql_binder.py)，分组库存先尝试 SQL 绑定，普通单品查询继续由切片 1 或 V3 处理。保留原问题、服务端身份和当前页面选择。绑定器不调用模型或业务工具，不读取业务事实表。

```python
bound = bind_sql_ir(db, user, ir, question=question, params=params)
if bound.status == "clarify":
    return intent.local(bound.clarify_message)
if bound.status == "ready":
    scoped = dict(params)
    for key in ("store_id", "warehouse_id", "sku_code", "sales_window_days"):
        value = getattr(bound, key)
        if value is not None:
            scoped[key] = value
    return nl2sql.answer(db, user, scoped, bound.question, logical=bound.logical_sql, ir=ir)
# fallback 继续既有分流
```

- `ready` 必须同时传入逻辑 SQL 和同一份 IR。只把非空范围字段并入页面参数，保留会话等既有信息。逻辑 SQL 仅交给白名单编译器，禁止直接执行字符串。
- `clarify` 停止本轮取数。`PermissionError` 原样交给既有 403 处理。两种情况都不能继续执行其他统计路径。
- `fallback` 不带查询结构。方法、题设、诊断、续问、多域、条件计划、多商品、OR 筛选、覆盖与库龄、比率和对比等交回原入口。写入请求优先返回只读澄清。
- 示例仅展示调用参数。接线时仍由编排器负责预算、审计和既有 SQL 续问上下文保存。直接调用 `nl2sql.answer` 不会自动执行 `intent.sql_result` 中的 `remember`。本次未修改编排器或开关。

## 2. 范围与 SQL 契约

| 检查点 | 静态核对结果 |
|---|---|
| 权限与目录 | 复用 [View](../backend/app/ai/copilot/sql_views.py) 和[切片 1 的实体合并](../backend/app/ai/copilot/ir_binder.py)。先校验模块、成本、金额、店仓权限，再合并授权范围。显式 SKU 和品名核验商品可见性与所选店铺刊登。授权冲突不降级为普通澄清。 |
| 统计周期 | 页面与 IR 必须一致。按原执行路径归一化问题日期，拒绝矛盾周期。来源包含 `ir`、`page` 和原问题补足的 `question`。销量和广告用注册表限制，财务限 1 至 30 天，库存快照不接受历史窗口。 |
| 逻辑查询 | 仅使用所属视图的维度和显式指标。非库存仅允许 SUM，库存按能力契约支持 SUM、AVG、MIN、MAX。数值条件用 HAVING 和 AND。首个指标为排序依据，默认降序，未指定条数的单数极值限制为 1。 |
| 编译与执行 | 绑定时仅用虚拟列预编译。执行时 [nl2sql.answer](../backend/app/ai/copilot/nl2sql.py) 使用原问题重新判定视图，在授权数据源上重新编译，再向 [validate_sql_against_goal](../backend/app/ai/runtime/goals.py) 透传 IR。币种、广告店铺及归因窗口的强制分区仍由编译器附加。只读事务、执行前身份复核、明细和超时策略保留。 |
| 审计 | 成功和语义不匹配分支的 `nl2sql` 节点均区分“按结构化意图 IR 编译只读统计查询”和“重新编译已校验的统计结构”。未提供逻辑 SQL 的 V3 生成路径保留原摘要。 |

**已知限制**　IR 可表示 `!=`，但 [sql_compiler.py](../backend/app/ai/copilot/sql_compiler.py) 第 16–18 行的比较白名单和 `goals.py` 的 `_SQL_OP_NORM` 均不含 NEQ。此类条件在预编译时返回澄清，不丢弃筛选，不改写为其他运算。HAVING 引用的指标也必须在投影中。超过编译器数值精度或复杂度上限时同样停止。未修改编译器或语义校验器。

## 3. 验证范围

[测试文件](../backend/tests/test_agent10_v4_sql_binder.py) 使用隔离 SQLite 内存目录和 `tool_tracker_scope`。每个就绪用例都写有真实编译器与 IR 语义一致性断言，涵盖销量前三、按仓平均可用、多维汇总、阈值、广告前五、财务单数极值及负小数筛选。反例涵盖越权优先、缺刊登、非法维度与窗口、写入、缺失指标和单品回退。

本轮只做源码核对和 `ast.parse` 语法检查，三个 Python 文件均通过（`AST_OK: 3`）。未运行 pytest、编译器用例、构建、接口、数据库、服务或模型。接线后仍需授权验证 V3 回归、真实编译器断言、四域授权范围、事件摘要和是否避免二次模型调用。

B_V4_SLICE2_READY
