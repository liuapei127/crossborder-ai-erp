# Agent 05 开发交接与验收（AI 广告投手）

## 2026-12-17 诊断摘要更新

广告中心的 Agent 05 先展示一句结论，按处置优先级、风险排名列出最多三条活动建议。同一 SKU 的不同活动分别展示。点击预算建议、搜索词或诊断依据可定位到对应活动，查看时不会提交草稿。预算和否词仍需人工确认与审批。

四项指标按店铺、币种和归因窗口分组。活动表保留 ACOS、预估盈亏平衡线、库存可售天数和建议。库存过期时提示先更新，日报缺失时提示补齐。单活动花费、预算利用率、计算明细、备选方案和执行证据默认折叠。

后端 `ad-opt-v3` 要求模型用简短中文回答，摘要含演示标记最多 80 字。模型复述金额、百分比、超长或分析期间快照变更时，使用核算结果生成摘要。完整指标仍从 `ad_analysis` 和 `evidence` 获取。前端 `AdDecisionBrief.tsx` 兼容旧版多行报告。回归用例见 `backend/tests/test_agent05_ad_optimization.py` 与 `scripts/check_agent_integration.py`，本轮未执行。

2026-12-16 ｜ 分支 `work/liupeiyang` ｜ 基线提交 `5e868d2`（`feat(copilot): 实现 Agent 10 联合问答、证据追溯与独立评测`）。仅使用本地演示数据，未连接外部广告平台。

## 一、独立开发工作区与隔离说明

- **独立开发目录**：`D:\Projects\crossborder-ecom\parallel-dev\agent05`（通过 `git clone --no-local --single-branch --branch work/liupeiyang` 从本地原仓已提交版本 `5e868d2` 克隆）。
- **原仓库零改动**：未对原目录 `D:\Projects\crossborder-ecom\group_liupeiyang_cross_border`（含 Agent 10/12 未提交内容）执行任何写入、清理、暂存、合并或推送；未停止或重启 `8001` / `5174` 默认服务，未修改共享数据库配置或清空演示库。
- **独立调试端口**：后端 `127.0.0.1:8105`（连接临时隔离 SQLite 预览库）、前端 `127.0.0.1:5205`（通过 `VITE_API_TARGET=http://127.0.0.1:8105` 代理 `/api`）。
- **补丁交付路径**：`D:\Projects\crossborder-ecom\parallel-dev\Agent05.patch`（仅包含 Agent 05 本次变更及全部新增文件，不含 `.env`、依赖目录或临时库文件，已在基线 `5e868d2` 的干净临时目录完成 `git apply --check` 校验）。

## 二、变更清单与共享文件合并注意事项

### 1. 本域新增文件
- `backend/app/ai/agents/sales_ads/ad_optimization/__init__.py`
- `backend/app/ai/agents/sales_ads/ad_optimization/contracts.py` — 严格 Pydantic v2 输入校验、问题/权限范围核验、Qwen 结构化规划输出 `PlannerDecision` 及完整领域返回结构 `AdOptimizationPayload`
- `backend/app/ai/agents/sales_ads/ad_optimization/metrics.py` — 按 `(store_id, currency, attribution_window, campaign_id, sku_code)` 确定性聚合 ACOS/ROAS/环比、预算利用率、归因成熟度与零分母识别
- `backend/app/ai/agents/sales_ads/ad_optimization/profit_stock.py` — 复用 Agent 08 `compute_profit_breakdown` 口径计算广告前贡献空间与盈亏平衡 ACOS（按岗位权限严格隔离）；FBA 可售、在途与 ETA 缺口、库存过期检测、区分当前库存风险与历史断货
- `backend/app/ai/agents/sales_ads/ad_optimization/rules_and_options.py` — 复用 `AdAutomationRule` 保护红线（`search_term` 类型限定、点击 `< 10` 小样本保护、已否词排除）、四维方案对比（维持/控预算/谨慎放量/否词）及反方理由、复查周期与停止条件、审批后效果复盘引擎
- `backend/app/ai/agents/sales_ads/ad_optimization/tools.py` — 服务端白名单只读取证工具与快照指纹核验
- `backend/app/ai/agents/sales_ads/ad_optimization/render.py` — 兼容旧版 `AIScenarioResponse` 渲染器与 `AdOptimizationPayload` 校验
- `backend/app/ai/graphs/ad_optimization_graph.py` — LangGraph + Qwen 自主广告决策图（`baseline -> plan -> inspect -> finalize`，轮次上限 3、模型调用上限 4、工具调用上限 5、去重、总预算 25s、单次 12s、降级原因与未完成项显式记录）
- `backend/tests/test_agent05_ad_optimization.py` — Agent 05 专项自动化测试（含可复现样例与真实 Qwen 验收用例）
- `frontend/src/modules/sales_ads/AdDecisionPanel.tsx` — 广告中心独立 AI 决策台（多币种/窗口汇总、活动排名、单活动下钻、盈亏平衡 ACOS、库存联动、多方案对比、人工确认预填预算/否词草稿、执行轨迹与可追溯证据表）
- `frontend/src/modules/sales_ads/AdReviewPanel.tsx` — 审批后效果复盘视图
- `docs/Agent05-开发交接与验收.md` — 本交接与验收文档

### 2. 既有文件最小变更与三方集成注意项
| 文件 | 变更内容 | 集成合并注意事项 |
|---|---|---|
| `backend/app/ai/agents/sales_ads/tools.py` | 仅修改 `run_agent_05` 函数体（就近懒加载导入 `run_ad_optimization_graph`），未改文件头、未动 `get_ad_metrics` 与 `run_agent_04` | 与 Agent 04 共用文件；合并时保留双方各自函数体即可，无头部导入冲突 |
| `backend/app/domains/sales_ads/router.py` | 仅改动广告区：`budget-draft`、`negative-draft` 增加向后兼容的可选 `request_key`（幂等复放与冲突 409）及 `term_type == "search_term"` 校验；文末新增只读 `GET /api/sales-ads/ads/reviews` | 未修改前 507 行销售订单区（Agent 04 区域）及顶部导入 |
| `backend/app/ai/schemas.py` | `AIScenarioResponse` 新增 1 行可选字段 `ad_analysis: dict[str, Any] | None = None` | 若 Agent 04/09/12 也在 `AIScenarioResponse` 邻近行新增可选字段，集成时保留全部字段即可 |
| `frontend/src/lib/api.ts` | `AIScenarioResponse` 接口补充 1 行可选字段 `ad_analysis` | 同上，合并时保留各域新增的可选字段 |
| `frontend/src/modules/sales_ads/AdsWorkspace.tsx` | 接入 `AdDecisionPanel`、`AdReviewPanel`、单活动「AI 诊断」入口、预填草稿幂等键与切换店铺/筛选/用户时的请求序号防串读 | 仅属广告模块；保留原 AI 工作台入口及通用 `AIPanel` 兼容 |

未修改文件：`backend/app/ai/gateway.py`、`backend/app/ai/graphs/__init__.py`、`backend/app/ai/graphs/copilot_graph.py`、`backend/app/ai/graphs/morning_brief_graph.py`、`frontend/src/components/ai/AIPanel.tsx`、`frontend/src/modules/core/AIWorkbenchPage.tsx`、全局样式及数据库表结构。

## 三、核心业务与财务口径说明

1. **严格分组聚合（先汇总再求比）**：
   - `ACOS = SUM(spend) / SUM(attributed_sales) × 100%`，`ROAS = SUM(attributed_sales) / SUM(spend)`，严格按 `(store_id, currency, attribution_window)` 分组，严禁跨币种或跨归因窗口混算。
   - 零分母处理：`attributed_sales == 0` 时 `acos_pct = None`（绝不记为 `0%`）；`spend == 0` 时 `roas = None`；无广告日事实时标注无数据，不把缺失当零。
   - 归因成熟度与账单提示：标注 `7d_click` / `14d_click` 归因尚未成熟提示及未核销 `ad_billing` 结算差异。
   - 关键词与搜索词报表仅为活动内部流量拆解，明确标注不与活动报表叠加重复计费。
2. **盈亏平衡 ACOS 与权限隔离**：
   - 严格复用 Agent 08 `compute_profit_breakdown` 财务口径，**严禁直接将已扣广告的贡献利润当作广告前利润**。
   - 公式：`盈亏平衡 ACOS = 广告前贡献利润 / 销售净收入 × 100% = (销售净收入 - COGS - 平台费 - 退款) / 销售净收入 × 100% = (已扣广告贡献利润 + 账本广告费) / 销售净收入 × 100%`。
   - 显式列明未计成本（头程物流费、FBA 长期仓储费、公司管理与人工费、税费与汇兑损益）、同周期/同币种适用范围与缺口；缺成本、无收入或周期不可比时停止估算并注明缺口。
   - 广告专员（`ads_specialist`，如 `u-us-ads`）无成本查看权：服务端不开放 `inspect_ad_profit_breakeven` 工具，返回 `profit_visibility="restricted"` 且全部利润/成本字段为 `None`，严禁泄露任何数值。
3. **库存与 ETA 联动**：
   - 使用统一可用库存公式 `available = on_hand - reserved - damaged - inspection_hold`，国内中转仓单独展示，不计入 FBA 可售覆盖。
   - 区分当前库存风险（`critical`/`low`/`healthy`/`slow_moving`）与近 14 天连续零销历史断货痕迹；检查库存快照更新时间与销量日期过期情况，库存过期或低覆盖时强制拦截放量（`allow_scale_up=False`）。
   - 2026-12-17 修正库存过期误报。固定演示库与测试样本按采购和库存共用的业务日判断，快照早于业务日超过 2 天才算过期。安装时写入的更新时间保留原值，电脑日期推进不会让固定样本过期。滚动本地演示按 72 小时、正式环境按 48 小时判断。库存缺失、缺少更新时间、销量滞后和低覆盖仍分别校验。SKU-A100 的库存覆盖不足 7 天，即使快照有效也禁止加投。
4. **策略对比、预算利用率与智能否词**：
   - 对比「维持观察 / 控流降预算 / 谨慎放量 / 搜索词否词」四类方案，列出关键证据、反方理由、优先级、复查天数与停止条件；所有建议预算由规则参数与实际日均花费动态试算，无硬编码 `A100`、`65→42` 或统一比例。
   - 明确「预算上限 ≠ 实际花费，预算差额不等于已节省金额」；花费远低于预算上限时标明单纯调预算上限控耗/放量意义有限。
   - 高 ACOS 但低于盈亏平衡 ACOS 且库存健康时不得自动停投或盲目砍预算；高 ACOS 不得自动暂停活动。
   - 否词严格限定 `term_type == "search_term"`、`status == "enabled"`、点击 `>= max(10, skip.clicks_lt)`（9 次受保护、10 次达标）、零订单且满足规则花费阈值。
5. **只读分析、人工审批与审批后复盘**：
   - `POST /api/ai/scenarios/ad_diagnosis` 默认严格只读，`draft_ref = None`，不产生任何草稿或业务表副作用。
   - 仅当运营在界面明确确认后，才调用原 `/api/sales-ads/ads/campaigns/{id}/budget-draft` 或 `/api/sales-ads/ads/keywords/negative-draft`（携带可选 `request_key` 防重复提交），审批前活动预算与词表保持不变；经终审 `/api/ai/drafts/{id}/approve` 原子校验并落库（旧预算变更或已否词返回 409）。
   - `GET /api/sales-ads/ads/reviews` 按审批执行生效日核对前后可比指标，生效后不足 3 天显示「待观察（数据不足）」，并始终附带因果归因边界提醒。

## 四、实测样例与自动化验证记录

### 1. 专项测试与真实 Qwen 联调
- **执行命令**（`backend/` 目录下，连接独立 MySQL 测试库并持有 pytest 会话锁）：
  ```powershell
  $env:AGENT05_LIVE='1'
  uv run --no-sync pytest -v -s tests/test_agent05_ad_optimization.py
  ```
- **结果**：**12 passed, 0 failed（26.59s）**。覆盖演示问题 520 USD / 1132 USD = 45.94%、高 ACOS 但有利润、广告专员隐藏利润明细与 403 越权、花费未触达预算、零归因销售、9/10 次点击边界及 `search_term` 限制、跨币种/跨窗口分组、库存过期与历史断货区分、`request_key` 幂等与冲突/并发旧预算 409/审批前不变、审批后复盘（待观察与可比）、LangGraph 多轮自主规划/非法引用降级/超时降级、Agent 04 回归兼容，以及真实 Qwen 专项验证。

### 2. 真实 Qwen 独立服务实测明细（脱敏演示样本）
- **演示问题**：`美国站哪些活动浪费预算？如果 A100 快断货还该加投吗？`（`store_id=store-amz-us`，`ad_type=SP`，`days=7`，`analysis_mode=auto`）
- **运行记录**（独立服务 `http://127.0.0.1:8105`，真实模型 `qwen:qwen4-max`）：

| 角色账号 | Trace ID | 运行模式 | 模型调用 / 轮次 | 自主调用工具 | 关键复算结果 | 耗时 | 草稿副作用 |
|---|---|---|---|---|---|---:|---|
| 管理员 (`u-admin`) | `tr-95cfd5a461e1` | `model` | 3 次 / 2 轮 | `inspect_ad_keywords`、`inspect_ad_inventory_eta`、`inspect_ad_profit_breakeven` | SP 520.00 / 1132.00 USD，ACOS **45.94%**；A100 盈亏平衡 ACOS **40.81%**；低库存禁止加投 | 7.85s | 0 |
| 广告专员 (`u-us-ads`) | `tr-ad0999fb94a4` | `model` | 2 次 / 1 轮 | `inspect_ad_keywords`、`inspect_ad_inventory_eta`（未暴露利润工具） | SP 520.00 / 1132.00 USD，ACOS **45.94%**；`profit_visibility=restricted`，零利润数值泄露 | 6.70s | 0 |

- **分类汇总**：
  - **真实 Qwen 调用**：上述 2 条独立实测、`test_live_qwen_agent05_demo_question_and_permission_isolation`、`test_qwen_12_scenarios.py` 全部 12 场景（含 `ad_diagnosis` 与 `sales_anomaly`）及浏览器 `--live` 双尺寸验收均通过。
  - **模拟 / 确定性规则验证**：`test_agent05_ad_optimization.py` 中 `quick` 规则核算模式、模拟多轮 `PlannerDecision` 规划验证均通过。
  - **降级验证**：模拟非法证据 ID 引用与 `TimeoutError` 均稳定进入 `run_mode="partial"` 并输出 `fallback_reason` 与 `unfinished_items`。
  - **未跑项**：无 Agent 05 阻塞项；全量测试中 7 项跳过均为仓库原有 opt-in 评测（1 项默认关闭的 `AGENT05_LIVE` 开关在专项中已单独跑通；3 项 `AGENT08_LIVE`；3 项 Copilot/RAG 离线评测）。

### 3. 全量后端测试与前端构建
- **既有销售广告回归**：`tests/test_wave2_sales_ads.py` — **34 passed, 0 failed**。
- **全量后端 pytest**（`uv run --no-sync pytest -v`，保留 MySQL 测试身份校验与会话锁）：**594 passed, 7 skipped, 0 failed（8m28s）**。
- **前端构建**（`frontend/` 执行 `pnpm.cmd run build`）：`tsc -b && vite build` **通过（0 错误）**。

### 4. 浏览器真机验收（Edge，`http://127.0.0.1:5205/` → `http://127.0.0.1:8105`）
- **双尺寸（1440px 桌面 & 390px 窄屏）**：均通过 `live_qwen=True` 实测（每次 97 个 API 请求，零 `pageerror`、零 console error、零意外 HTTP `>=400`、零横向溢出）。验证项目包括：
  - 广告中心 `✦ Agent 05 诊断` 真实 Qwen 自主取证、520/1132=45.94% 汇总、40.81% 盈亏平衡 ACOS、可追溯证据表展开与 LangGraph 执行轨迹；
  - 点击活动行单活动下钻切换（`SP-US-DeskShelf-Exact` → `SP-US-PetLeash-Broad`）；
  - 切换英国站（`AMZ-UK`）立即清空美国站旧结果，仅展示 GBP 数据，防串读；
  - 切换广告专员（`林晓`）：确认隐藏盈亏平衡与利润数值、越权提问（英国站）触发清晰 403 提示且页面不崩；
  - 确认预填预算草稿提交 → 切换老板（`周明远`）在「广告审批与账单对账」批准生效 → 「审批后效果复盘」即时显示「待观察（数据不足）」及因果边界提示；
  - 现有「AI 工作台」中 Agent 05 入口兼容运行正常。

## 五、已知限制与后续集成建议

1. 本次验证均在独立克隆工作区与单窗口环境下完成，**不代表与 Agent 04、Agent 09 及原仓未提交的 Agent 10/12 三方合入后已联合验证**；合入后需重点对 `backend/app/ai/agents/sales_ads/tools.py`、`backend/app/ai/schemas.py`、`frontend/src/lib/api.ts` 做联合回归。
2. 演示环境未接入真实 Amazon Ads / 支付结算 API，预算与否词审批通过仅写回本地 ERP 模拟表；本地 `uv.lock` 原先未锁定 `redis`，测试环境通过 `uv pip install redis>=5.2.0` 补齐（未修改 `uv.lock`）。
3. 盈亏平衡 ACOS 当前按 SKU 同店铺同币种周期账本口径推算，若未来同一 SKU 并行多个不同归因窗口或站外推广活动，建议在账本层补充活动级分摊标识以提升单活动毛利匹配精度。
