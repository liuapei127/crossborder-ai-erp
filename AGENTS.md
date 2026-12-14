# 跨境电商 AI ERP 开发指南

刘培阳单人开发，五天内交付模拟数据 MVP。开发范围包括全部业务域、12 个 AI 场景、公共组件、数据模型、前后端、测试与文档。系统中的管理员、运营、采购、仓库、财务是演示业务角色，店铺和仓库权限、人工审批、审计要求保持不变。

## 0. 开始工作

修改文件或执行 Git 操作前，先读 [Git 安全规范](./AI_GIT_RULES.md) 和 [单人五天交付计划](./docs/单人五天交付计划.md)。如有 `.local-member.md`，核对本机分支。使用 `work/liupeiyang`，通过 Gitea Pull Request 合入 `main`。先检查工作区，保留未提交改动。禁止直推主干、强推、破坏性重置和提交敏感信息。

## 1. 项目基线与技术栈

- **业务范围**：Amazon 优先｜传统自营卖家｜采购成品、不制造（无 BOM/工单）｜模拟数据 MVP（所有页面与 AI 回答必须标识 `演示数据`）。
- **后端**：Python 3.11+ / FastAPI / SQLAlchemy 2.0 / Pydantic v2 / **LangChain + LangGraph + Hybrid RAG (BM25 + 向量)** / 默认 SQLite（一行 `.env` 切 PostgreSQL）。
- **大模型**：默认对接 **通义千问 Qwen**（阿里云 DashScope OpenAI 兼容协议 `https://dashscope.aliyuncs.com/compatible-mode/v1`，默认模型 `qwen-plus`）。未配置 Key 或超时时自动降级为确定性规则 + 模板解释，绝不阻断开发与演示。
- **前端**：React 19 / Vite / TypeScript / Tailwind CSS / shadcn/ui 风格组件。

---

## 2. 按业务域定位代码

同一业务功能的 API、页面、只读工具、Agent 和测试一起维护，全部目录均按业务域命名。

| 业务域 | 关联 Agent（12 个） | 后端目录 | 前端目录 |
|---|---|---|---|
| 总体架构底座、经营决策（驾驶舱/晨报/AI工作台）、采购供应链全闭环（Supplier/PO/Receipt/补货） | `02` 供应商评估、`10` 全局 Copilot（P0）、`11` 经营诊断晨报（P0）、`12` 智能补货（P0） | `backend/app/core/`<br>`backend/app/models/`<br>`backend/app/domains/procurement/`<br>`backend/app/ai/`<br>`backend/app/ai/agents/procurement/` | `frontend/src/layouts/`<br>`frontend/src/components/`<br>`frontend/src/modules/core/` |
| 商品中心与多平台 Listing（Product/SKU/Platform/Store/Listing 映射） | `01` 商品资料生成、`03` Listing 优化 | `backend/app/domains/catalog/`<br>`backend/app/ai/agents/catalog/` | `frontend/src/modules/catalog/` |
| 销售订单与广告投放（SalesOrder/Item/导入去重/AdCampaign/AdDailyFact） | `04` 销售异常诊断、`05` 广告投放诊断 | `backend/app/domains/sales_ads/`<br>`backend/app/ai/agents/sales_ads/` | `frontend/src/modules/sales_ads/` |
| 库存仓储与物流履约（Warehouse/InventoryBalance/Txn/Shipment/FBA模拟） | `06` 库存健康与风险（P0）、`07` 物流 ETA 风险 | `backend/app/domains/inventory/`<br>`backend/app/ai/agents/inventory/` | `frontend/src/modules/inventory/` |
| 财务分析与售后逆向（FinancialTransaction/SKU贡献利润/ReturnOrder/Refund） | `08` 利润分析与归因（P0）、`09` 售后退货洞察 | `backend/app/domains/finance_rma/`<br>`backend/app/ai/agents/finance_rma/` | `frontend/src/modules/finance_rma/` |

公共模型、接口、AI 响应、前端组件和依赖由刘培阳统一维护。改动前列清影响范围，改动后同步调用方、测试、文档和必要的锁文件。

## 3. 三大跨模块硬契约（必须遵守）

### 契约 1：主数据与多币种
- 内部 `SKU`（`skus.id` / `skus.sku_code`）是唯一业务粒度；平台 `ASIN` / `MSKU` 通过 `listings` 映射，绝不可替代内部 SKU。
- 所有金额字段必须携带 `currency`；**严禁将不同币种（如 USD 与 GBP）直接相加**。

### 契约 2：统一库存事务服务
- 严禁任何模块直接 `UPDATE inventory_balances`！
- 所有库存变动必须调用 `backend/app/domains/inventory/service.py` 暴露的三个事务接口，并传入唯一幂等键 `request_key`：
  - `post_inbound(...)` — 采购收货过账调用
  - `post_outbound(...)` — 销售订单发货调用
  - `post_return_inbound(...)` — 退货质检入库调用（次品绝不进入可用库存）
- 可用库存全局唯一公式：
  `available = on_hand - reserved - damaged - inspection_hold`

### 契约 3：AI 工具注册与输出契约
- 在 `backend/app/ai/agents/` 对应业务域的 `tools.py` 中使用 `@tool_registry.register(...)` 注册本域**只读查询/指标计算工具**，由 `Agent 10（Copilot）` 和 `Agent 11（晨报）` 跨模块编排。
- **权限透传**：所有工具必须接收 `UserContext`，在服务端按 `allowed_store_ids` / `allowed_warehouse_ids` 过滤；无权访问返回权限拒绝（403/PermissionError），**不可静默当作空数据或 0**。
- **统一返回结构**：所有 AI 场景返回 `AIScenarioResponse`（含 `summary`、`findings`、`recommendations`、`evidence`、`data_as_of`、`confidence`、`requires_approval`、`draft_ref`、`limitations`、`trace_id`、`demo=True`）。
- **只出草稿不直写**：涉及采购下单、退款、调价、广告预算、库存过账等写操作，AI **只能创建 `AIActionDraft`（或经 LangGraph `interrupt()` 挂起）等待人工审批**，审批后由确定性业务接口执行。

---

## 4. 业务与财务口径红线

1. **贡献利润 ≠ 最终净利润**：`贡献利润 = 销售净收入 - COGS - 平台费用 - 广告费用 - 退款`，页面和 AI 输出必须显式展示公式及未计入项（如头程、仓储、人工管理费）。
2. **广告聚合口径**：`ACOS = SUM(spend) / SUM(attributed_sales)`，`ROAS = SUM(attributed_sales) / SUM(spend)`，必须先按同店铺、同币种、同归因窗口聚合分子分母再求比。
3. **无数据 ≠ 0，数据过期须标注**：缺失成本/ETA/币种时明确提示缺失；历史数据超过阈值降低置信度。
4. **单据不可物理删除**：已发生库存或财务影响的单据禁止 `DELETE`，必须通过状态机或冲销流水追溯。

---

## 5. 开发与提交流程

1. **先 Plan 再 Code**：动工前先列出受影响文件、依赖契约与验证用例。
2. **按功能验证**。每次交付前运行以下检查并记录实际结果。
   - 后端：`cd backend && uv run pytest`
   - 前端：`cd frontend && pnpm.cmd run build`
3. **七类反例自测**：正常、边界、缺失数据、数据过期、规则冲突、重复请求（`request_key`）、无权限访问。
