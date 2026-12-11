# AGENTS.md — 跨境电商 AI ERP（4 天 MVP · 5 人垂直分工宪法）

> **致所有 AI 编程助手（Codex / Claude / Cursor / Antigravity）与五位成员**：
> 在修改任何代码或执行任何 Git 操作前，必须先阅读本文件与 [AI_GIT_RULES.md](./AI_GIT_RULES.md)（若存在 `.local-member.md` 则自动读取当前成员的角色与专属分支），并严格遵守 **Git 安全铁律**、**目录归属**、**三大契约**与**业务/AI 红线**。

---

## 0. 给所有 AI 编程助手的 Git 安全铁律（防冲突 / 防影响他人）

1. **严禁直接向 `main` 推送代码**：任何开发都必须在成员专属分支（`work/liupeiyang`、`work/luye`、`work/muhataer`、`work/xiadengdong`、`work/yangxiaodong`）上进行，合入 `main` 一律走 Gitea **Pull Request** 由组长审核。
2. **严禁危险 Git 命令**：禁止 AI 执行 `git push --force` / `-f`、`git reset --hard`、`git checkout main` 后直接提交、或切换并推送到其他成员的 `work/*` 分支。
3. **只改自己的目录（零共享文件冲突原则）**：
   - A/B/C/D **不得修改**公共文件（`backend/app/models/*`、`backend/app/core/*`、`backend/app/main.py`、`backend/app/ai/{llm,gateway,registry,schemas}.py`、`frontend/src/App.tsx`、`frontend/src/layouts/*`、`frontend/src/components/*`）以及**其他成员的目录**；
   - A/B/C/D **不得私自修改** `package.json`、`pnpm-lock.yaml`、`pyproject.toml`、`uv.lock`（需要新依赖统一报组长加到 `main`）。
4. **上传代码必须走安全检查**：推送前必须运行 `git status` 核对变更文件范围，推荐直接调用仓库内置的 `.\scripts\safe_push.ps1 -Role <leader|A|B|C|D> -Message "<说明>"`；若同步 `main` 时遇到冲突，执行 `git merge --abort` 保持现场干净并把冲突文件名发给组长协调，禁止 AI 盲目覆盖他人代码。
5. **严禁提交敏感与运行产物**：`.env`、`*.db`、`.venv/`、`node_modules/`、`dist/` 绝不可入库。

---

## 1. 项目基线与技术栈

- **业务范围**：Amazon 优先｜传统自营卖家｜采购成品、不制造（无 BOM/工单）｜模拟数据 MVP（所有页面与 AI 回答必须标识 `演示数据`）。
- **后端**：Python 3.11+ / FastAPI / SQLAlchemy 2.0 / Pydantic v2 / **LangChain + LangGraph + Hybrid RAG (BM25 + 向量)** / 默认 SQLite（一行 `.env` 切 PostgreSQL）。
- **大模型**：默认对接 **通义千问 Qwen**（阿里云 DashScope OpenAI 兼容协议 `https://dashscope.aliyuncs.com/compatible-mode/v1`，默认模型 `qwen-plus`）。未配置 Key 或超时时自动降级为确定性规则 + 模板解释，绝不阻断开发与演示。
- **前端**：React 19 / Vite / TypeScript / Tailwind CSS / shadcn/ui 风格组件。

---

## 2. 五人垂直分工与代码目录边界（严禁越界修改他人目录）

原则：**谁负责业务域，就同时负责该业务域的 API、页面、只读工具与对应 AI Agent。**

| 成员 | 业务域 | 负责 Agent（12 个） | 后端独占目录 | 前端独占目录 |
|---|---|---|---|---|
| **组长** | 总体架构底座、经营决策（驾驶舱/晨报/AI工作台）、采购供应链全闭环（Supplier/PO/Receipt/补货） | `02` 供应商评估、`10` 全局 Copilot（P0）、`11` 经营诊断晨报（P0）、`12` 智能补货（P0） | `backend/app/core/`<br>`backend/app/models/`<br>`backend/app/domains/procurement/`<br>`backend/app/ai/{llm,gateway,registry,schemas,rag,graphs}/`<br>`backend/app/ai/agents/leader/` | `frontend/src/layouts/`<br>`frontend/src/components/`<br>`frontend/src/modules/leader/` |
| **A** | 商品中心与多平台 Listing（Product/SKU/Platform/Store/Listing 映射） | `01` 商品资料生成、`03` Listing 优化 | `backend/app/domains/catalog/`<br>`backend/app/ai/agents/member_a/` | `frontend/src/modules/member_a/` |
| **B** | 销售订单与广告投放（SalesOrder/Item/导入去重/AdCampaign/AdDailyFact） | `04` 销售异常诊断、`05` 广告投放诊断 | `backend/app/domains/sales_ads/`<br>`backend/app/ai/agents/member_b/` | `frontend/src/modules/member_b/` |
| **C** | 库存仓储与物流履约（Warehouse/InventoryBalance/Txn/Shipment/FBA模拟） | `06` 库存健康与风险（P0）、`07` 物流 ETA 风险 | `backend/app/domains/inventory/`<br>`backend/app/ai/agents/member_c/` | `frontend/src/modules/member_c/` |
| **D** | 财务分析与售后逆向（FinancialTransaction/SKU贡献利润/ReturnOrder/Refund） | `08` 利润分析与归因（P0）、`09` 售后退货洞察 | `backend/app/domains/finance_rma/`<br>`backend/app/ai/agents/member_d/` | `frontend/src/modules/member_d/` |

> **公共文件修改规则**：`backend/app/models/*`、`backend/app/core/*`、`backend/app/ai/registry.py`、`backend/app/ai/schemas.py`、`frontend/src/components/*` 由组长维护。其他人需要变更字段或公共契约时，先提方案给组长确认，**禁止私自改公共 Schema**。

---

## 3. 三大跨模块硬契约（必须遵守）

### 契约 1：主数据与多币种（A 维护口径，全组遵守）
- 内部 `SKU`（`skus.id` / `skus.sku_code`）是唯一业务粒度；平台 `ASIN` / `MSKU` 通过 `listings` 映射，绝不可替代内部 SKU。
- 所有金额字段必须携带 `currency`；**严禁将不同币种（如 USD 与 GBP）直接相加**。

### 契约 2：统一库存事务服务（C 提供，组长 / B / D 调用）
- 严禁任何模块直接 `UPDATE inventory_balances`！
- 所有库存变动必须调用 `backend/app/domains/inventory/service.py` 暴露的三个事务接口，并传入唯一幂等键 `request_key`：
  - `post_inbound(...)` — 组长采购收货过账调用
  - `post_outbound(...)` — B 销售订单发货调用
  - `post_return_inbound(...)` — D 退货质检入库调用（次品绝不进入可用库存）
- 可用库存全局唯一公式：
  `available = on_hand - reserved - damaged - inspection_hold`

### 契约 3：AI 工具注册与输出契约（组长定义，全组注册）
- 每个成员在自己的 `backend/app/ai/agents/<member>/tools.py` 中使用 `@tool_registry.register(...)` 注册本域**只读查询/指标计算工具**，由组长的 `Agent 10（Copilot）` 和 `Agent 11（晨报）` 跨模块编排。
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
2. **独立分支 + PR**：每个成员建自己的 `feat/<member>-<topic>` 分支开发，提 PR 前必须跑通：
   - 后端：`cd backend && uv run pytest`
   - 前端：`cd frontend && pnpm.cmd run build`
3. **七类反例自测**：正常、边界、缺失数据、数据过期、规则冲突、重复请求（`request_key`）、无权限访问。
