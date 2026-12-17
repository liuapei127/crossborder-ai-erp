# Agent 11 开发交接与验收 · 2026-12-16

原库 work/liupeiyang 8606bc80d91db64f98b2acf8309c1f238ef6c66d 加未提交集成工作区。348 个文件逐一比对 SHA-256，清单在独立副本 .git/base.json。基线 Git 树 228f6fa3fe90f39316e632962ddededf1d964db1。无原库写入、无业务库 DDL、无提交。请在匹配工作区 git apply --check 后再集成，不能对裸 HEAD 套用。09 后续可能重叠：gateway.py、schemas.py、main.py、api.ts、App.tsx、AIWorkbenchPage.tsx、CopilotDrawer.tsx。未接触 09 专属目录及履约代码。

## 2026-12-17 本机演示更新

- 在项目根目录或 `backend/.env` 设置 `BRIEF_USER=u-admin,u-boss`、`BRIEF_AT=08:30` 后重启后端。这里是两个演示账号的示例，其他环境应使用各自已有的授权员工 ID。留空关闭。仅后端运行时检查，错过时刻后在当天补生成，不追补之前停机的日期。
- `GET /api/ai/briefs/schedule` 返回当前账号的定时状态、下次计划和今日可见归档 ID。每天按上海日期独立归档，`scheduled_for` 表示定时版所属日期。定时版仅与上一次同范围定时版比较，演示业务日不随调度日期改变。
- 驾驶舱和 AI 工作台的「定时与历史」可查看归档，「筛选与诊断」可手动生成。驾驶舱右侧为当前快照，切换历史版本时不回填历史库存。建议同时核对业务截止日、样本缺失与权限限制。
- 模拟 Amazon 报告的请求区间按采购业务日计算，调度和重试仍用真实时间。供应商评估默认查全部历史时，单独显示退件追溯日期，纳入演示基准日后新登记的退件。指定截止日或统计天数时仍严格按指定范围查询。退件线索不计入供应商次品率。

## 变更清单
- backend/app/ai/gateway.py
- backend/app/ai/graphs/morning_brief_graph.py
- backend/app/ai/schemas.py
- backend/app/main.py
- frontend/src/App.tsx
- frontend/src/components/ai/CopilotDrawer.tsx
- frontend/src/lib/api.ts
- frontend/src/modules/core/AIWorkbenchPage.tsx
- frontend/src/modules/core/DashboardPage.tsx
- backend/app/ai/agents/executive_brief/archive.py
- backend/app/ai/agents/executive_brief/facts.py
- backend/tests/test_agent11_brief.py
- frontend/src/modules/core/brief/Executive.tsx
- scripts/check_agent11.py
- docs/Agent11-开发交接与验收.md

## 演示及口径

驾驶舱或 AI 工作台的智能助手与跨模块协作，填写 store-amz-us / SKU-A100 / 7 天，日期留空，生成晨报。展开前三项，追问最新证据；切换 store-amz-uk / SKU-A400 或美国 SKU-A500。用 PM 确认交办，刷新回看，回执不等于恢复。正式处理在原协同中心。老板与管理员不能派单。

POST /api/ai/scenarios/morning_brief 兼容 {}，样例 {"store_id":"store-amz-us","sku_code":"SKU-A100","sales_window_days":7}。支持 7、14、30 天；extra.as_of 如 2026-12-08 只查销量和利润，缺少历史快照的来源不回填。默认取各源业务水位，不代表今天同步完成。响应新增可选 executive_brief；原审计保留 trace 和摘要及归档 ID，GET /api/ai/briefs 回读本账号当前权限最近30版。POST /api/ai/briefs/{report_id}/{issue_id}/confirm 按 PM 权限重查。旧 trace 不补造历史。

04 等长对比，基期至少10件且下降至少20%；05 分活动、币种、归因窗口计算 ACOS，40% 为复核线，预算按当前日预算乘窗口估算；06/07 FBA 近7天覆盖和模拟 ETA，缺口优先；08 贡献利润非净利润，五项影响含广告不重复加损；09 以可识别破损订单至少2单为复核线，批次凭证缺失不归责；12 只调用只读补货计算；10 最新数据追问。来源超过7天降权。优先级基于事件分、过期和冲突调整，不跨币种累计。Qwen 从白名单工具和证据 ID 中选择，最多两轮四个工具，另做源证据重读，超时或引用不合法保留规则结果。未传客户原文。

## 运行与回退

后端 uv sync --locked --extra dev --extra milvus，副本默认 SQLite 空库按项目演示流程 python -m app.seed，再用虚拟环境 python -m uvicorn app.main:app --host 127.0.0.1 --port 8111；前端 pnpm.cmd install --frozen-lockfile，VITE_PORT=5211，VITE_API_TARGET=http://127.0.0.1:8111，pnpm.cmd run dev。用环境变量配置已有 Qwen 与 TEST_DATABASE_URL，勿复制密钥。业务库无需迁移，归档与调度租约自动创建本机 backend/data/brief-*.db，请保护目录并持久化。BRIEF_USER 默认空禁用，设置为实际授权账号后按 BRIEF_AT（上海时间 08:30）启动，每分钟检查，失败租约300秒后可重试，BRIEF_SECONDS 默认45。仅同机同文件协调，不支持多主机，未在共享环境启用。回退先关调度，备份归档，匹配版本 git apply -R --check 通过后逆向应用；旧审计、已确认任务仍保留。

## 实测

- backend 下 uv run --extra dev --extra milvus pytest -v：首轮 708 过、32 失败、20 跳过；--lf 27 过，剩5个触发请求频率限制，再 --lf 5 过。未改限流或测试库锁。扩充用例后单跑 tests/test_agent11_brief.py tests/test_mvp.py::test_a11_langgraph_parallel_morning_brief 共14过。模拟超时、假引用、数据变化、六域异常、缺日、批次、重复生成与调度、权限、冲突和 PM 确认。并发生成前后订单、库存、草稿和协同等表行数一致。
- 真实配置单跑 tests/test_qwen_12_scenarios.py 13/13 过。独立 SQLite 演示样本 qwen4-max：A100 tr-05ac0aed30c2 3880ms，利润下降、ACOS 63.64% 和到货前缺口，先补查 ledger / supply，再查 terms；A400 tr-f64f89d365c7 2989ms，缺口补查 supply 和 orders，订单零条部分完成；A500 tr-b036732044df 1834ms 缺广告、物流、反馈样本，模型选空，不补造结论。模型每次可能选择不同工具。
- frontend 下 pnpm.cmd run build 通过。项目根 python scripts/check_agent11.py（需 Playwright 和 Edge；仅全新隔离演示环境加 --confirm，产生正式模拟整改单）。1440/390，管理员、老板、PM、仓库；驾驶舱、工作台、归档、跳转、追问 tr-058fbd5fe79e 1505ms、PM COORD-A400-2F1E open 两任务、刷新回执。未捕获控制台错误或横向溢出。浏览器轮次早于末次预算利用率及证据引用调整，之后复跑专项与三样本，未重跑所有可选评测。

## 限制

范围以有效刊登为准。按源日期展示，未统一上游时区或提供历史库存快照；主动扫描以规则阈值为主，模型负责补查选择，非自由文本问答，问题请从 Copilot 发起。复盘仅对同条件上一版，证据不足不代表解决；跨多个缺失期跟踪、旧整改单与审批草稿精确链接尚不完整。已有同 SKU 未结单保守阻止再派，不区分站点，历史已交办同一事件不自动重开。业务页跳转传 SKU 引用，部分目标页不自动选中店铺及窗口。归档同机文件需另行实施保留与清理策略。调度只做隔离时钟测试，未做跨进程故障注入。
