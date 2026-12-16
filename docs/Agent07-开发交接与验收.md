# Agent 07 ｜ 在途物流风险决策专家 · 开发交接与验收报告

2026-12-16 · `work/liupeiyang` 并行独立副本 `D:\Projects\crossborder-ecom\parallel-dev\agent07`

## 1. 开发基线与快照信息

- **共享仓库（只读参照）**：`D:\Projects\crossborder-ecom\group_liupeiyang_cross_border`
- **基线提交（HEAD）**：`8606bc80d91db64f98b2acf8309c1f238ef6c66d`（`work/liupeiyang`）
- **开工工作区快照**：包含共享工作区已集成但未提交的全部源码、测试、文档与依赖锁文件（已核实包含 `test_agent_supplier_brief_links.py`、`listing_optimization_graph.py`、`executive_brief`、`outbound_lots.py`、`resale.py`、`procurement/markets.py`），临时 Git 树对象 `6a3ac3253b8b41eb932fd20c5a408a053c9669fc`，共 386 个基线文件已记录 SHA-256。
- **独立交付补丁**：`D:\Projects\crossborder-ecom\parallel-dev\Agent07.patch`（严格仅包含相对开工快照的 Agent 07 增量变更，不含既有改动、`.env`、数据库、依赖与日志）。

## 2. 改动文件清单与公共边界

### 2.1 新增独立模块（Agent 07 专属）
- `backend/app/ai/agents/inventory/eta_investigation/__init__.py`
- `backend/app/ai/agents/inventory/eta_investigation/contracts.py`：请求参数校验、`extra` 白名单（禁止覆盖 `store_id`/`warehouse_id`/`sku_code`/`role` 等权限范围）、RBAC 范围核验与 Qwen 结构化规划 Schema。
- `backend/app/ai/agents/inventory/eta_investigation/timeline.py`：纯确定性多票联合到货时间线与断货推演引擎（`Decimal` 精度，区分原计划缺口与延误新增缺口，合并空窗不重复叠加）。
- `backend/app/ai/agents/inventory/eta_investigation/fact_collector.py`：只读取证、货件分类（严格排除销售履约、取消/未发运及退货包裹）、部分签收与去重键核算、库存余额在途对账、节点顺序/倒序/重复/陈旧/到仓未上架/承运与签收冲突识别、分站日需求核算。
- `backend/app/ai/agents/inventory/eta_investigation/remediation.py`：五类补救方案（按现状等待、催查承运商、加急部分货量、换渠道发运、调拨补缺）对比、同币种历史运价与显式人工假设试算、只读可复制承运商催查草案、已到货偏差复盘与 Agent 12 同口径只读对账。
- `backend/app/ai/agents/inventory/eta_investigation/tools.py`：5 个白名单只读调查工具（受 `UserContext` 与 `can_view_money` 严格门控）及并发快照指纹 `snapshot_fingerprint`。
- `backend/app/ai/agents/inventory/eta_investigation/render.py`：组装 `AIScenarioResponse` 与结构化 `logistics_analysis` 载荷，完整兼容 `test_wave2_inventory.py`、Agent 10 与 Agent 11。
- `backend/app/ai/graphs/shipment_eta_graph.py`：LangGraph + Qwen 自主调查图（`START -> baseline -> plan -> inspect -> plan -> finalize -> END`，上限 3 轮 / 4 次模型调用 / 5 次工具调用 / 25 秒总预算，强制终轮综合研判与服务端证据引用校验）。
- `backend/tests/test_agent07_logistics_risk.py`：11 项专项与边界验收用例（含固定试算基准、多票/部分签收/重复轨迹/缺 ETA/取消与销售单排除、延误不缺货/原计划缺口/跨国分站/缺日/无销量/节点倒序/到仓未上架/无报价人工试算/到货复盘、RBAC 与越权、模型超时/非法工具/伪造引用/并发变更、只读表指纹、MySQL+SQLite 一致性及真实 Qwen 联调）。
- `frontend/src/modules/inventory/LogisticsRiskPanel.tsx`：独立物流风险决策面板（异常优先级、单票轨迹、同仓供给时间线、方案对照与显式人工试算、可复制催查草案、到货复盘、Agent 12 对账及权限跳转）。
- `docs/Agent07-开发交接与验收.md`：本交接与验收文档。

### 2.2 公共文件最小兼容接入
| 文件 | 变更位置与说明 |
|---|---|
| `backend/app/ai/agents/inventory/tools.py` | 仅修改 `run_agent_07` 注册入口以委托 `run_shipment_eta_graph`；**完全未修改** `get_sku_inventory`、`get_shipment_eta_risks`、`_qc_alerts`、`_summarize` 与 `run_agent_06`。 |
| `backend/app/ai/schemas.py` | `AIScenarioResponse` 新增可选字段 `logistics_analysis: dict[str, Any] \| None = None`。 |
| `backend/app/ai/graphs/__init__.py` | `register_all_graphs()` 注册 `app.ai.graphs.shipment_eta_graph`。 |
| `backend/app/ai/gateway.py` | 为 `logistics_eta_risk` 增加 `extra` 校验、`logistics` 模块鉴权、长推理前 `db.rollback()`、65KB MySQL TEXT 审计压缩、`/traces` 摘要脱敏及 `prompt_version="logistics-eta-v2"`。 |
| `frontend/src/lib/api.ts` | `AIScenarioResponse` 新增可选类型 `logistics_analysis`。 |
| `frontend/src/components/ai/AIPanel.tsx` | 检测到 `result.logistics_analysis` 时渲染 `LogisticsRiskPanel`。 |
| `frontend/src/modules/inventory/LogisticsWorkspace.tsx` | 增加目的仓筛选、诊断自动带入当前筛选/焦点货件、请求序号竞态保护（切筛选/切账号/晚到响应不覆盖新结果）、节点录入后联动复查及跳转轨迹页。 |
| `frontend/src/modules/core/AIWorkbenchPage.tsx` | 补充 `logistics_eta_risk` 描述文本并透传 `onRerunLogistics` / `onOpenShipment`。 |

## 3. 核心业务与计算口径

1. **多票联合到货时间线约定**（与 `procurement/projection.py` 同口径）：
   - 业务基准日默认取演示日 `2026-12-11`（支持通过 `extra.as_of` 显式指定），第 1 天为基准日次日（`as_of + 1`）。
   - 日初可售到货（`ETA + arrival_buffer_days`，默认缓冲 0 天）先入可售，再扣减当日需求；缺货需求不结转（无欠单）。
   - 同仓同 SKU 全部活跃在途 FBA 货件合并到同一时间线后统一模拟，杜绝多票重合断货天数直接相加。
   - **原计划缺口 vs 延误新增缺口**：并行运行计划 ETA 曲线与当前 ETA 曲线，按日计算 `delay_added_lost[d] = max(0, current_lost[d] - planned_lost[d])`。
   - 固定算例核验：初始可售 20、日耗 10、原计划第 3 天到货 30、延误至第 5 天到货 30 -> 前 7 天第 3～4 天延误新增缺货 20 件（恢复日第 5 天）；追加第 3 天可售 10 件的第二票 -> 仅第 4 天缺 10 件。
2. **去重、部分签收、物理阶段与非补给隔离**：
   - 严格区分 `fba_inbound`（仅 `shipped`/`delayed` 且剩余量 > 0 计入在途）、`sales_fulfillment`（尾程发货不作补给）、`cancelled`/`draft`/`ready`（不计入）与 `ReturnOrder`（逆向包裹不作补给）。
   - 关联调拨计划时按 `max(0, shipped_qty - received_qty)` 计剩余在途，与 `InventoryBalance.inbound` 对账但不相加；不一致时显式输出对账差异。
   - 区分目的港清关/查验、已到目的仓未签收上架（`arrived_not_shelved`，不可计入可售）、部分签收与已签收入库可售。
3. **分站日需求与跨模块口径**：
   - 按 `FBA_SETTLEMENT_STORES` 与 `markets.serves` 定位目的仓对应销售站点，避免跨国同 SKU（如 `SKU-A300` 美英双站）销量混算；识别缺日、无销量与过期销量，无销量时不臆测断货日。
   - 与 Agent 12（`compute_replenishment_plan(..., historical=True)`）只读对账，清晰列示日期锚点与逾期/缺 ETA 排除口径差异。
4. **应急方案、运价与只读治理**：
   - 已发出干线货件禁止假设随意换渠道（`switch_channel.feasible = False`）；仅未发运计划支持换渠提示。
   - 仅在 `user.can_view_money` 且存在同币种可比历史报价时计算真实增量费用；缺报价留空，允许前端/接口提交显式人工假设并清晰标注「假设试算」。仓库岗位全面隐藏金额、禁用运价工具与人工运费试算。
   - 全程只读，绝不自动修改 ETA、确认签收、创建调拨/采购草稿或外发承运商消息。

## 4. 演示操作路径

1. **管理员视角（完整权限 + 真实 Qwen）**：
   - 进入「物流履约」→ 点击「✦ Agent 07 ETA 诊断」，查看全部授权在途货件优先级（`FBA-INB-20261201` P0、`FBA-INB-20261204`）。
   - 在筛选栏切换目的仓为 `FBA-UK-BHX4`（原结果立即清空防污染）→ 重新点击「✦ Agent 07 ETA 诊断」，核对 `SKU-A400` 联合时间线（初始 12 件、日耗 4 件、首次断货 `2026-12-15`、延误新增 28 件 / 7 天、预计 `2026-12-22` 到货恢复）、五类补救方案对比（`换渠道发运` 为不可行）、可复制承运商催查草案、实际到货偏差复盘（0 样本标明「样本不足」）及 Agent 12 对账结果。
   - 可展开「显式人工假设试算」调整上架缓冲/加急单价并重算，或点击「轨迹页 / 前往库存仓储 / 前往智能补货」跳转核实。
2. **受限仓库角色（`wh_wang` / `u-warehouse`）**：
   - 切换演示账号为「王强 · 仓库与质检主管」→ 进入「物流履约」→ 运行「✦ Agent 07 ETA 诊断」。
   - 验证：仅展示深圳仓待复检与 `RMA-20261211-005`；不出现 `FBA-INB-20261201`、`SKU-A400`、`USD`/`GBP` 与「增量运费」列；明确提示「金额与运价已按岗位隐藏」。
3. **AI 工作台入口**：
   - 切回管理员 → 进入「AI 工作台」→ 目标 SKU 输入 `SKU-A400` → 运行「物流 ETA 与履约风险」，确认卡片展示 `trace_id`、真实模型名与完整风险决策面板。

## 5. 验收与实测结果（分项列示）

### 5.1 真实 Qwen 模型联调结果（`qwen:qwen4-max`）
- **MySQL 专项实测**：`tests/test_agent07_logistics_risk.py` + `tests/test_qwen_12_scenarios.py`（`-k "agent07 or logistics_eta_risk or connection"`）**13 / 13 全部通过**（55.91s），包含：
  - 证据充分样例（`wh-fba-uk` `SKU-A400` 延误）：真实调用 `qwen:qwen4-max`，3 轮自主工具选择 + 终轮引用真实证据 ID 综合研判。
  - 证据不足样例（移除节点且清空 `estimated_eta`）：真实调用 `qwen:qwen4-max`，`answer_status="partial"`，`evidence[0].value=None`，明确输出 `missing_items`，未编造 ETA 或原因。
  - `test_all_12_scenarios_use_real_qwen[logistics_eta_risk]` 通过。
- **独立 5207 → 8107 代理单次实测**：`trace_id=tr-19f40bc74ca9`，`model_used=qwen:qwen4-max`，`rounds=3`，`model_calls=4`（`accepted=4`），`latency=11745ms`，引用证据 `b1,b2,b3,b4,t1,t2,t3,t4`，推荐可行方案 `carrier_expedite`，已在 `http://127.0.0.1:8107/api/ai/traces` 回查确认。

### 5.2 离线自动化测试与规则降级验证（`DASHSCOPE_API_KEY=' '`）
- **专项 + 关联回归**：`test_agent07_logistics_risk.py`、`test_wave2_inventory.py`、`test_workspace_changes.py`、`test_copilot_joint_inventory.py` **全部通过**（含固定基准算例、部分签收、重复轨迹、缺失 ETA、取消/销售单排除、延误不缺货、原计划缺口、跨国分站、缺日、无销量、节点倒序、到仓未上架、缺报价与人工假设、到货复盘、越权与 `extra` 注入拦截、模型超时/非法工具/伪造引用/并发快照变动降级、只读业务表指纹一致、MySQL 与内存 SQLite 数值日期一致性）。
- **后端全量回归**：`uv run --extra dev --extra milvus pytest -v`（专用 MySQL 测试库 + 会话锁）：**820 passed, 22 skipped, 0 failed**（320.96s；跳过项均为配置型在线/Milvus/配对评测用例）。
- **前端构建**：`pnpm.cmd run build`（`tsc -b && vite build`）通过，零错误。

### 5.3 Edge 浏览器独立环境实测（`http://127.0.0.1:5207/` → `http://127.0.0.1:8107`，独立 SQLite）
- **1440px 与 390px 双宽度全量通过**：共 8 次真实 `qwen:qwen4-max` 调用（每宽度各 4 次：管理员全量、切目的仓 UK 清空旧值后重查、受限仓库角色 `u-warehouse`、AI 工作台），全部 8 个 `trace_id`（`tr-1f686193dc72`、`tr-ed025e0594e4`、`tr-8e1bfd2a78c9`、`tr-a5079b8ce396`、`tr-e3aeecd9d657`、`tr-faf061e07ca3`、`tr-3002e92100dd`、`tr-222d0118ad68`）均在 `8107/api/ai/traces` 回查一致。
- **质量与副作用核验**：零控制台错误、零 HTTP ≥ 400、零横向溢出（`scrollWidth <= innerWidth`）；测试前后独立 SQLite 库 9 张核心业务表内容指纹 100% 一致，AI 草稿保持为 0。
- **验收截图目录**：`D:\Projects\crossborder-ecom\parallel-dev\agent07-ui-shots\`（含 `logistics-admin-all-{1440,390}.png`、`logistics-admin-uk-{1440,390}.png`、`logistics-warehouse-restricted-{1440,390}.png`、`workbench-agent07-{1440,390}.png`）。

### 5.4 未跑项说明
- 未重复运行其他 Agent 的在线专项（如 `AGENT05_LIVE`、`AGENT08_LIVE`、Milvus 评测及 Copilot 本地配对评测）；本次仅验证 Agent 07 真实 Qwen 与全量离线回归（含 06/10/11/12 回归用例）。

## 6. 复现命令

```powershell
# 1. 前端构建（在 parallel-dev/agent07/frontend）
pnpm.cmd run build

# 2. 后端全量离线回归（在 parallel-dev/agent07/backend，需加载 TEST_DATABASE_URL）
$env:PYTHONUTF8 = '1'
$env:AI_RATE_LIMIT_PER_MINUTE = '600'
$env:DASHSCOPE_API_KEY = ' '
uv run --extra dev --extra milvus pytest -v

# 3. Agent 07 专项 + 真实 Qwen 联调（在 parallel-dev/agent07/backend，需加载 TEST_DATABASE_URL 与 DASHSCOPE_API_KEY）
uv run --extra dev --extra milvus pytest -v tests/test_agent07_logistics_risk.py tests/test_qwen_12_scenarios.py -k "agent07 or logistics_eta_risk or connection"
```

## 7. 已知局限与合并注意事项

- **已知局限**：演示数据未接真实承运商追踪 API 与实时头程运价接口；期初演示库尚无已签收完成的 `fba_inbound` 闭环货件，到货复盘默认显示「样本不足」；催查文案为只读复制草案，需人工核实后外发。
- **与 Agent 01 / 06 并行合并注意事项**：
  1. `backend/app/ai/agents/inventory/tools.py`：Agent 07 仅改动第 152 行起的 `run_agent_07` 注册函数，完全未触碰 `get_sku_inventory`、`get_shipment_eta_risks`、`_qc_alerts`、`_summarize` 及 `run_agent_06`；合并 Agent 06 时可无冲突并存。
  2. `backend/app/ai/schemas.py`、`backend/app/ai/gateway.py`、`backend/app/ai/graphs/__init__.py`、`frontend/src/lib/api.ts`、`frontend/src/components/ai/AIPanel.tsx`、`frontend/src/modules/core/AIWorkbenchPage.tsx` 均为单点追加字段/分支，合并时保留各 Agent 独立字段即可。
  3. 严禁修改 `backend/tests/test_wave2_inventory.py` 原断言；`AIScenarioResponse.evidence` 已保持每票在途 1 条 `stockout_gap_days` 证据加质检待办的兼容契约，丰富取证统一落在 `logistics_analysis` 与 `evidence_checks`。
