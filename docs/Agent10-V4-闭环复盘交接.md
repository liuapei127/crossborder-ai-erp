# Agent 10 V4 阶段 5 · 诊断、人工核对与执行后复盘

2026-12-22 · `work/liupeiyang` · 基线 `547295d` · 窗口 B · 仅静态核查

## 四区诊断载荷

[schemas.py](../backend/app/ai/schemas.py) 第 169 行在 `AIScenarioResponse` 增加可空的 `diagnostic_view`，默认 `None`。[diagnostic.py](../backend/app/ai/copilot/diagnostic.py) 第 552、672–675、852–882、937 行复用本轮已核实的数据。既有摘要、发现、建议、证据编号与工具调用路径保留。前端仍应结合 `answer_status` 和 `missing_items` 区分完整、部分及待澄清结果。

| 区域 | 数据及用途 |
|---|---|
| 对象与判断 | `kind` 为 `comprehensive` 或 `what_if`。`subject` 给出 SKU、店仓、周期及证据日期。`verdict` 给出标题、优先级、断货暂停放量、预算利用不足和退款拖累信号。P0 先于 P1。 |
| 核实依据 | 原 `evidence`、`findings`、`recommendations` 保留。`specialists_triggered` 记录自动追查专员、域、`ok` 或 `skipped` 及原因。 |
| 情景试算 | `what_if` 包含预算变动、仓库、可用库存、四位基准日销、档位及限制。每行有 `label`、`daily`、`cover_days`、`delta_days`、`evidence_id`，用未取整日销计算后保留两位。 |
| 人工核对 | `handoff` 提供方案指纹、建议量、预计金额、币种、店仓、7 天销量与 30 天目标覆盖、`can_verify_restock`。有其他证据但缺补货快照时，缺失数值保留空值。服务端每次重新验权。 |

[v4_router.py](../backend/app/ai/copilot/v4_router.py) 第 407 行调用 [answer_modes.review](../backend/app/ai/copilot/answer_modes.py) 第 195–265 行。成功和回退分支均返回原响应对象，复核可前置摘要文字，保留结构化载荷。只更新摘要的 `model_copy` 同样保留该字段。此处只描述实时响应，历史记录沿用网关现有脱敏逻辑。

## 人工确认前核对

`POST /api/ai/copilot/handoff/verify` 由 [gateway.py](../backend/app/ai/gateway.py) 第 117、561 行和 [effect_review.py](../backend/app/ai/copilot/effect_review.py) 第 46 行实现。请求只接受以下字段。传入指纹和数量用于比较，不作为下单参数。

| 字段 | 约束 |
|---|---|
| `sku_code`、`store_id`、`warehouse_id` | SKU 必填，店仓可空。沿用采购模块、智能补货场景、管理员或采购或审批岗位、金额成本权限及授权刊登和店仓校验。 |
| `expected_plan_hash`、`expected_qty` | 分别来自 `handoff.plan_hash`、`handoff.recommended_qty`，均可空。数量须为非负整数。 |
| `sales_window_days`、`target_cover_days`、`transit_days` | 默认 7、30、15。窗口支持 7、14、30 天，目标覆盖 1–180 天，头程 0–90 天。 |

通过 `decision.resolve_inputs` 与 `decision.prepare` 重算。返回原请求范围与参数、`read_only=true`、原值、`live_plan_hash`、`live_qty`、`qty_delta`（最新减原建议）、`hash_changed`、`qty_changed`、`changed`、`requires_reconfirm`、`blocks`、`diff_notes`、`estimated_amount`、`currency`、`data_as_of`、`decision_date`。没有可比参数时不声称快照相同。任一可比字段变动或有阻塞项都要求重新确认。接口不创建草稿、不批准、不下单，正式提交仍须走原审批流程。

## 执行后效果复盘

`GET /api/ai/copilot/effect-reviews` 由网关第 572 行和 `effect_review.py` 第 124–282 行实现。查询参数为可选的 `sku_code`、`store_id` 与 `limit`（默认 20，范围 1–50）。显式店铺越权或受限账号查询未授权 SKU 时拒绝。各模块按权限独立汇入，仅纳入 `executed`。按 `effective_date` 降序合并再截断，`counts.total/ads/procurement` 统计实际返回条目。空结果保留 `as_of` 和 `caveats`。

- 广告需要广告模块和金额权限。Agent 05 的 [collect_post_approval_reviews](../backend/app/ai/agents/sales_ads/ad_optimization/rules_and_options.py) 第 762 行没有 `limit` 入参，固定先取最近 30 笔已执行广告草稿，再按店铺与 SKU 筛选。保留其前后窗口、归因口径和观察状态，补充大盘、竞价、促销及归因滞后干扰说明。更早的广告记录可能不在样本中，即使请求上限为 50。
- 采购需要采购模块及金额、成本权限。兼容 `create_po` 与当前网关的 `create_purchase_order`，执行引用可为采购单 ID 或单号。核对实际收货仓、原始店仓范围、SKU、来源草稿和成功的审批执行审计记录。受限账号无法确认店铺归属时不返回该单。按审批日志 UTC 日期计算观察天数。生效不足 3 天为 `observing`，满 3 天未收货为 `pending_receipt`，已收货为 `comparable`。
- `items` 逐项提供 `domain`、草稿、操作、店铺、SKU、审批人、生效日期、`status`、`change_summary`、`before_metrics`、`after_metrics`、`delta_notes`、`observation_note` 和 `confounders`。采购无历史库存基线时前期指标为空，后期指标按订单明细独立汇总订购量，按同仓已过账收货明细统计实收及合格量，仅获库存模块权限者可见当前可用量。库存改善不能直接归因于单次补货。

## 验证边界

两条读路径均使用 `db.no_autoflush` 并检查会话新增、修改及删除集合，不进入场景执行、写审计或审批流程。核心函数保留权限异常，网关映射为 HTTP 403，业务参数错误为 400，请求结构错误为 422。

[test_agent10_v4_closed_loop.py](../backend/tests/test_agent10_v4_closed_loop.py) 第 91–298 行覆盖真实注册工具、内存 SQLite、方案比较、权限、分批收货、广告与采购排序、空结果及 FastAPI 依赖覆盖。测试同时检查 SQLite 累计变更数和会话状态。五份 Python 文件通过 `ast.parse`，结果为 `AST_OK: 5`。未运行 pytest、构建、接口、数据库、服务或模型。R10、R11、H05 和闭环端点均待协调者授权实测。

静态检查时共享工作区尚未出现窗口 A 的前端类型声明。联调时应确认方案核对接口的 `live_qty`、`live_plan_hash` 与 `estimated_amount`，以及复盘条目的 `before_metrics`、`after_metrics` 和字符串数组 `confounders`。

B_V4_STAGE5_READY
