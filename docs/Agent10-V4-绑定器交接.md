# Agent 10 V4 切片 1 绑定器交接

2026-12-22 · `work/liupeiyang` · 基线 `5bd981b` · 窗口 B · **仅静态检查，未实测**

## 1. 接入边界

[绑定入口](../backend/app/ai/copilot/ir_binder.py) 为 `bind_stock_or_restock_ir(db, user, ir, *, question, params, turns)`。它只读取授权目录和校验参数，不调用业务工具，也不生成草稿。调用方提供服务端身份、原问题、页面选择及 `chat_history.recent_context(db, user, session_id)` 返回的同会话同授权历史，按最新在前排列。不要使用模型生成的历史、权限或用户身份。

| 结果 | 调用方处理 |
|---|---|
| `ready` | 仅将验过的工具名及非空参数传给原 Harness。继续执行预算、去重、执行前后验权、证据与审计流程。 |
| `clarify` | 展示 `clarify_message`，本轮停止。没有工具名或可执行的部分绑定，禁止绕回宽范围查询。 |
| `fallback` | 交回原链路。方法、题设、闲聊、诊断、条件、多域、多商品、列表筛选、分组聚合、排名和显式查询模式均不由本切片执行。 |
| `PermissionError` | 由现有权限拒绝链路处理，保留 403 语义。 |

写请求优先拦截并明确只读边界。对存在歧义的单项查询给出本地提示，不回显模型提供的自由文本。窗口 B 未改动 `orchestrator.py`，未启用灰度开关。

## 2. 参数与权限

- [ir_binder.py](../backend/app/ai/copilot/ir_binder.py) 第 25–107 行定义结果和候选合并。US、UK 映射到项目店铺，仓库用完整别名、仓码或名称定位，随后查库复核。先校验页面和 IR 指定的全部店仓权限，冲突时要求明确。品名通过 `demo.product` 在授权目录唯一匹配，与已选 SKU 不一致时停止。
- 第 110–150 行重新验证 SKU、`CatalogScope.require_sku`、目标店铺 Listing 及 `markets.serves`。未指定店铺时，显式仓库必须服务该 SKU 的可见刊登范围。目标店铺没有授权履约仓时拒绝访问，有多个授权海外仓且未指定仓库时澄清。没有指定仓库时不自动填首仓。
- 第 153–180 行仅为库存续问调用 `context_builder.resolve_stock_request`。上轮仅提供对象和指标引用，不沿用库存数值。换站后旧仓失效，重新检查目标刊登、仓库与权限。模型复述旧 SKU 不会被当成新页面选择。若附带会话或权限标记，标记冲突即停止。生产历史对象通常不含这些标记，调用方仍须使用上述受限历史入口。
- 第 183–248 行执行范围守卫和能力校验。补货要求采购模块和 `smart_replenishment` 场景，并对齐 `procurement.decision.resolve_inputs` 的岗位限制。库存要求库存模块。显式品名解析另需商品目录权限。补货不继承库存续问的历史对象。
- `sources` 按结果字段记录 `ir`、`page` 或 `previous_turn`。页面与候选一致时标记为 `page`。普通库存未指定指标时使用 `StockMetric.AVAILABLE`，默认值不虚标来源。库存指标供展示和上下文使用，不能把 `stock_metric`、`sources` 或整个绑定对象直接传入工具。

## 3. 窗口 A 接口核对

已静态核对[窗口 A 交接](Agent10-V4-IR交接.md)、[IntentIR](../backend/app/ai/copilot/intent_ir.py) 字段与 SKU 规范化、[注册表](../backend/app/ai/registry.py) 的内置能力和 `validate_parameters` 以及两个工具的能力登记。内置能力在工具装饰器执行前也可查询，绑定器和补货守卫无需导入网关或手动注册工具。

| 工具 | 参数处理 |
|---|---|
| `get_replenishment_calculation` | 校验销量窗口与目标覆盖天数。当前仅支持 7 天销量与 30 天目标。未指定则返回 `None`，执行时省略相应参数，保留工具默认值。 |
| `get_sku_inventory` | 校验最终销量窗口和指标。当前窗口为 7、14、30 天，指标为可用、覆盖、在途、平均库龄。 |

[restock_guard.py](../backend/app/ai/copilot/restock_guard.py) 第 16–45 行保留 V3 关键字签名及显式目标或 `None` 的返回约定。继续用 `runtime.goals` 分别提取引文与原句，保序去重后将所有额外值及不可解析标记传给注册表。不同引文与原句的冲突不会被第一个数字掩盖。按原顺序先判断目标，再判断销量窗口。此委托在灰度关闭时也生效。

## 4. 验证与后续

[确定性测试](../backend/tests/test_agent10_v4_binder.py) 使用隔离的 SQLite 内存目录、真实 IR、权限对象和注册表，借助 `tool_tracker_scope` 断言业务工具调用数为零。覆盖正反例、跨会话、授权变更、换站、缺刊登、多仓、错误 SKU、页面冲突以及 V3 补货错误文案一致性。仓库既有 pytest 会话夹具仍要求项目测试库环境。

本次仅对 3 个改动的 Python 文件执行 `ast.parse`，全部通过。未运行测试、构建、接口、数据库、服务或模型，未执行 Git 写操作。下一步由协调者或窗口 A 在 `settings.copilot_v4_ir_enabled` 下挂载入口，获授权后执行绑定器与注册表测试、V3 关闭开关回归及真实千问同题对照。尚无运行时通过率或端到端结论。

B_V4_SLICE1_READY
