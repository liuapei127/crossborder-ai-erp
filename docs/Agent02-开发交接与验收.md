# Agent 02（AI 供应商决策专家）开发交接与验收报告

## 1. 开发基线与隔离说明
- **独立开发工作区**：`D:\Projects\crossborder-ecom\parallel-dev\agent02`
- **基线来源**：`D:\Projects\crossborder-ecom\group_liupeiyang_cross_border`（分支 `work/liupeiyang` 提交 `8606bc80d91db64f98b2acf8309c1f238ef6c66d` + 开工前 119 个未提交修改/新增文件完整快照，快照树哈希 `adf3166209b51fc84dc3aa93a6091d7879921519`）
- **最终增量补丁**：`D:\Projects\crossborder-ecom\parallel-dev\Agent02.patch`（基于上述开工完整工作区快照树生成，并在临时还原目录通过 `git apply --check` 与实际 `git apply` 验证）
- **隔离保证**：未修改原团队仓库，未停止/影响 `8001` / `5174` 服务及其他并行 Agent 窗口，未执行 `git commit` / `git push`。

---

## 2. 本次改造文件清单

### 后端（新增 / 修改）
- 新增 `backend/app/domains/procurement/supplier_evaluation/__init__.py`
- 新增 `backend/app/domains/procurement/supplier_evaluation/contracts.py`：双入口解析（概览模式 vs 采购比选模式）、RBAC/仓库授权校验、`SupplierPlannerDecision` 与 `SupplierPlannerFinish` 结构化模型、`HandoffCheckInput`
- 新增 `backend/app/domains/procurement/supplier_evaluation/fulfillment.py`：基于真实 PO / 明细行 / 分批收货 / 质检待检（`hold_qty` 不计良品）/ 逾期 / 未到期（`not_due_yet`）/ 承诺交期变更（`PurchaseOrderChange`）的动态评估、集中度与 HHI、趋势对比、只读 Agent 09 售后批次追溯（无批次归属时严禁计入供应商缺陷率）
- 新增 `backend/app/domains/procurement/supplier_evaluation/quotes_and_schemes.py`：最新报价版本（新版停用/失效不回退旧版）、多币种隔离与 `ExchangeRateVersion` 校验、MOQ / 包装倍数 / 单批上限（禁止通过多批拆分绕过单批上限）、运费来源区分、仓库月度预算（复用 Agent 12 `limits.summary`）+ 用户预算、4 套采购方案（`lowest_cost` / `fastest_delivery` / `quality_first` / `split_order` 组合精确求解 + `trial_only` 标注）与不可行阻塞/待谈条件
- 新增 `backend/app/domains/procurement/supplier_evaluation/tools.py`：5 个只读调查工具（`inspect_supplier_fulfillment` / `inspect_concentration_and_trends` / `inspect_quality_batch_trace` / `inspect_quote_and_constraints` / `inspect_replenishment_demand`）与并发快照指纹 `snapshot_fingerprint`
- 新增 `backend/app/domains/procurement/supplier_evaluation/handoff.py`：Agent 12 只读服务端重验（`handoff_check`，支持 stale 版本校验、预算/MOQ/包装倍数重验，多供应商分单明确返回 `agent12_supported=False`）
- 新增 `backend/app/domains/procurement/supplier_evaluation/render.py`：证据索引、关键发现、建议动作、仅可读询价谈判草稿、反例提醒与 `AIScenarioResponse` 组装
- 新增 `backend/app/ai/graphs/supplier_evaluation_graph.py`：LangGraph `StateGraph`（`baseline -> plan -> inspect -> finalize`），接入真实 Qwen `function_calling` 结构化决策、工具/证据/轮次/耗时硬上限及并发指纹重算
- 修改 `backend/app/ai/schemas.py`：`AIScenarioResponse` 新增 `supplier_analysis: dict[str, Any] | None = None`
- 修改 `backend/app/ai/graphs/__init__.py`：导出 `run_supplier_evaluation_graph`
- 修改 `backend/app/ai/agents/procurement/tools.py`：升级 `get_supplier_scorecard` 保留旧字段同时补充实测凭证与样本口径，`run_agent_02` 路由至 `run_supplier_evaluation_graph`
- 修改 `backend/app/ai/gateway.py`：`supplier_evaluation` 场景接入授权范围透传、结构化 `supplier_analysis` 输出与 trace 持久化
- 修改 `backend/app/domains/procurement/router.py`：新增只读接口 `POST /api/procurement/supplier-evaluation/handoff-check`

### 前端（新增 / 修改）
- 修改 `frontend/src/lib/api.ts`：新增 `SupplierEvaluationAnalysis`、`SupplierHandoffCheckResp` 等类型及 `AIScenarioResponse.supplier_analysis`
- 新增 `frontend/src/modules/core/procurement/SupplierEvaluationPanel.tsx`：互动式试算表单、主档 vs 实测对比评分卡、可展开采购单据凭证、报价与淘汰列表、4 套择案卡片、`带入 Agent 12 只读复核` 按钮、集中度/趋势/Agent 09 追溯卡片、反例提醒与只读询价草稿复制
- 修改 `frontend/src/components/ai/AIPanel.tsx`：透传 `supplierAnalysis`、交互式重跑参数及 `onHandoffAgent12`
- 修改 `frontend/src/modules/core/ProcurementPage.tsx`：接入 `supplier_analysis`、请求序号竞态保护及跳转回 `ReplenishmentTab` 联动
- 修改 `frontend/src/modules/core/procurement/ReplenishmentTab.tsx`：新增 `供应商比选 (Agent 02)` 入口按钮
- 修改 `frontend/src/modules/core/AIWorkbenchPage.tsx`：在 AI 工作台 `supplier_evaluation` 场景渲染 `SupplierEvaluationPanel`

### 测试与文档（新增）
- 新增 `backend/tests/agent02_samples.py`
- 新增 `backend/tests/test_agent02_supplier_evaluation.py`
- 新增 `docs/Agent02-开发交接与验收.md`

---

## 3. 核心业务口径与权限约束
1. **双入口模式**：
   - 概览模式（`{}` / 指定 `supplier_id`）：评估授权范围内的可见供应商履约凭证、集中度、趋势与售后追溯。
   - 采购比选模式（`sku_code` + `required_qty` 或从 `recommendation_id` 联动）：仅提供 `sku_code` 而缺少 `required_qty` 时返回 `answer_status="partial"` 并明确列出缺失参数，禁止自动替用户猜 SKU 或采购数量。
2. **凭证口径**：
   - 分批收货按采购单行汇总实收，不重复计单；`hold_qty`（待检）不计入合格品，但单独提示风险。
   - 未到期在途单（`expected_date >= decision_day()`）标为 `not_due_yet`，不提前判为逾期违约；到期未足量收货标为逾期未收。
   - 样本不足（已到期承诺单 `< 3` 或质检 `< 50` 件）明确标记 `sample_status="insufficient"`，禁止绝对排名。
3. **约束与多方案**：
   - 仅取每个供应商最高 `version_no` 的 `SupplierQuote`；新版停用/失效不回退旧版报价。
   - 严格区分 `Decimal` 计算的货款/已知成本、缺失运费（不作 0 元处理）及单批产能上限（禁止拆分多批绕过）。
   - 多供应商分单（`split_order`）仅作试算与人工参考，标注 `trial_only`（Agent 12 当前仅支持单供应商补货拟单）。
4. **权限与副作用**：
   - 严格校验 `procurement` 模块权限、`allowed_wh_ids` 仓库范围，拦截 `extra` 越权覆盖字段。
   - `rma` 模块无权限时，Agent 09 追溯返回 `status="restricted"`；全链路默认只读，不自动新建采购单、草稿或外发询价。

---

## 4. 可演示操作步骤（验收场景）
1. 登录采购工作台（系统管理员 `u-admin` 或采购员 `u-buyer`），进入 **采购供应链 -> 草稿与审批**，点击 **AI 评估供应商** 查看全厂供应商履约概览与实测凭证。
2. 在评估试算区输入：内部 SKU `SKU-A100`、采购需求数量 `3000`、期望交付天数 `30`、目标交付阶段 `overseas_sellable`（海外可售）、头程天数 `15`、目标收货仓 `wh-sz-cn`，点击 **重新评估 / 比选**：
   - 校验最低成本（交期超限）、最快交付（超出单批产能）、质量优先（超出单批产能）均正确判为不可行并给出阻塞原因与待谈条件；
   - **多供应商分单方案（仅试算）** 组合多家供应商满足 `3000` 件需求并核算货款与已知成本。
3. 切换至 **补货工作台**，点击 **供应商比选 (Agent 02)** 带入 `SKU-A100` 补货需求；对可行单供应商方案点击 **带入 Agent 12 只读复核**，验证 `POST /api/procurement/supplier-evaluation/handoff-check` 服务端实时重验通过，点击可跳回补货页核对。
4. 前往 **AI 工作台 -> 供应商评估 (`supplier_evaluation`)** 点击运行并核对结果与执行轨迹；切换 `u-warehouse` 验证无采购权限时模块不可见；切换 `u-buyer` 验证无 `rma` 权限时质量追溯显示 `权限受限`。

---

## 5. 自动化测试与真实验收结果（基于最终代码实测）

| 验证项 | 命令 / 范围 | 实际结果 |
|---|---|---|
| 前端 TypeScript 与构建 | `frontend`: `pnpm.cmd run build` (`tsc -b && vite build`) | **通过**（1663 modules，耗时 `5.88s`） |
| Agent 02 + Agent 12 + 跨 Agent 回归（离线规则） | `uv run --frozen --no-sync --extra dev --extra milvus pytest -v tests/test_agent02_supplier_evaluation.py tests/test_agent12_investigation.py tests/test_agent12_execution.py tests/test_agent12_strategy.py tests/test_agent_integration.py` | **41 passed, 1 skipped**（跳过项为 `AGENT02_LIVE=1` 真实 Qwen 专项） |
| 全量后端测试套件（离线规则） | `uv run --frozen --no-sync --extra dev --extra milvus pytest -v`（`DASHSCOPE_API_KEY=" "`、`RAG_BACKEND=local`、`REDIS_URL=""`） | **744 passed, 21 skipped, 0 failed**（耗时 `606.73s`） |
| 真实 Qwen 联调验证（`qwen4-max`） | `test_qwen_12_scenarios.py -k "connection or supplier_evaluation"` + `AGENT02_LIVE=1` `test_agent02_supplier_evaluation.py -k "live_qwen"` | **2 passed (`16.81s`) + 1 passed (`51.19s`)**（覆盖真实 Qwen 连通性、`supplier_evaluation` 场景、充分样本分单、缺参拦截与预算冲突用例） |
| Edge 浏览器双视口验收 | 独立后端 `127.0.0.1:8102`（真实 `qwen4-max`） + 前端 `127.0.0.1:5202`，`1440×900` 与 `390×844` 双视口全流程 | **通过**（6 条 trace `tr-139e6fceab78`、`tr-df5be6bc0b62`、`tr-eb4318eab48d`、`tr-e3543f04f2f8`、`tr-7172292ea72c`、`tr-72fa243df11d` 均已落库，0 console/HTTP 错误，0 横向溢出） |

验收截图保存位置（位于仓库外独立目录）：`D:\Projects\crossborder-ecom\parallel-dev\agent02-acceptance\`
- 桌面端（1440×900）：`proc-overview-1440.png`、`proc-split3000-1440.png`、`workbench-agent02-1440.png`、`buyer-restricted-1440.png`
- 移动端（390×844）：`proc-overview-390.png`、`proc-split3000-390.png`、`workbench-agent02-390.png`、`buyer-restricted-390.png`

---

## 6. 合并集成注意事项与已知局限
- **公共文件合并点**：合入主分支或与 Agent 03/09/11 汇合时，请重点关注以下共享入口文件：
  - 后端：`backend/app/ai/schemas.py`（仅新增 `supplier_analysis` 可选字段）、`backend/app/ai/gateway.py`（`supplier_evaluation` 分支与 trace 扩展）、`backend/app/ai/graphs/__init__.py`、`backend/app/domains/procurement/router.py`（新增 `handoff-check` 路由）
  - 前端：`frontend/src/lib/api.ts`、`frontend/src/components/ai/AIPanel.tsx`、`frontend/src/modules/core/ProcurementPage.tsx`、`frontend/src/modules/core/AIWorkbenchPage.tsx`
- **已知局限**：
  - 现有 MySQL 演示测试库无出库批次关联视图 `agent09_outbound_lots` 建表权限时，售后批次归属测试通过独立 SQLite 夹具验证（与 `test_agent09_trace.py` 保持一致）。
  - `split_order` 为组合试算方案，因 Agent 12 补货拟单模型仅支持单供应商落地，`handoff-check` 会明确阻断自动落地并提示人工拆分。
