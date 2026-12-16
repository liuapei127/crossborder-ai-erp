# Agent 06 库存健康与处置试算

2026-12-16，演示数据。独立副本 parallel-dev/agent06。work/liupeiyang 的 HEAD 8606bc80d91db64f98b2acf8309c1f238ef6c66d 加开工时完整源码、锁文件、测试和文档，共 386 个文件，Git 树 6a3ac3253b8b41eb932fd20c5a408a053c9669fc。副本 .git/base.json 含逐文件 SHA-256；.git/baseline.index 为临时索引。未提交、推送或回写原仓库。

## 入口与合并

- 库存仓储 → 筛选 SKU-A100 → 7 天动销 → 库存健康 → 展开分仓行，核对批次和方案。改为 30 天重跑。仓库岗通过待检行查看质检。管理员可联查 07 物流、12 补货诊断，均携带 SKU 和仓库。AI 工作台 → 智能助手 → 分析目标 SKU → 运行库存健康。
- backend/app/ai/agents/inventory/tools.py 只替换 run_agent_06 函数体。合并 07 时保留各自入口，不覆盖共享查询、质检及摘要函数。stock_health/ 下 facts.py 取证、plans.py 试算、__init__.py 组装报告。ai/graphs/inventory_health_graph.py 控制选证。ai/gateway.py 在 extra 合并前仅允许 site/risk，历史去掉明细，ai/schemas.py 增加可空 stock_health。前端仅 inventory/InventoryWorkspace.tsx 和 StockHealth.tsx，未改公共样式或 09 过账。
- 仅对匹配快照执行 git apply --check ../Agent06.patch，再 git apply ../Agent06.patch。若 01/07 已先集成，手工核对 gateway.py、schemas.py 和 tools.py 的相邻上下文。不要对裸 HEAD 应用。

## 口径和限制

可售 = 在库 − 已锁 − 次品 − 待检。已锁不重复计入需求，无独立冻结原因台账，不把锁定全部解释为冻结。国内为中转池。按 12 的有效订单、FBA 渠道、正价正量、店铺日历和发货权重拆分；覆盖为现货除以日均，风险日从服务器业务日取整。目标 14 至 30 天向上取整加安全量。缺日、过期、无可证历史不作可靠外推。风险筛选沿用原台账，报告重新分站评估。无历史余额快照。不是 12 的完整采购交期和开放 PO 引擎。

批次只用剩余量；复售保护件从无批号量剔除，未知库龄不按平均值回填。占用仅按可见采购单币种和有效含运费批次成本，余量未计价。营销清仓是待复核上限。供给按目的仓、未签收余量、已锁待发和 ETA 区分，未决计划阻断重复建议。调拨以共享余量按优先级分配，国内保留 SKU 安全量，海外保留目标上限。路线限演示仓，15/7 天是假设，未核实外部运力、报关或实时 WMS，审批前须再核。五个方案不能累加执行。

模型只看排行前 12 条匿名标记，最多两次选择快照视图、一次选择重点，单次超时上限 12 秒，总预算 32 秒。解释用受控理由，不输出自由数值。服务端二次取数发现变化则拒绝。未接独立外部取证服务，不自动创建业务草稿。

## 复测和结果

在副本 backend 设置专用 TEST_DATABASE_URL，测试进程 DASHSCOPE_API_KEY 和 REDIS_URL 设空格，AI_RATE_LIMIT_PER_MINUTE=600，保留 MySQL 会话锁。执行 uv run --extra dev --extra milvus pytest -v。开发中全量 819 通过、21 跳过（.git/full.log，含 09/11/12）；后续单独运行 tests/test_agent06_health.py tests/test_wave2_inventory.py tests/test_inventory_followup.py tests/test_copilot_joint_inventory.py 共 59 通过。最后扩展 06 测试至 13 项，单独复跑全部通过。各轮有重叠，不加总；未在最后新增用例后重跑全量。模拟非法工具、伪造/重复引用、快照变化和复售凭证，规则验证 65 件可售、调 40 仍缺 15、晚到和英美共源；重复分析前后核对余额、流水、计划和草稿。frontend 执行 pnpm.cmd run build 通过。

独立默认 SQLite 空库先执行 .venv/Scripts/python.exe -m app.seed；仅进程加载已有 Qwen 配置。用 .venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8106 --lifespan off 禁用调度。前端 VITE_API_TARGET=http://127.0.0.1:8106，pnpm.cmd exec vite --host 127.0.0.1 --port 5206 --strictPort。副本根目录 python -X utf8 .git/edge06.py 可重放本机 Edge 验收，截图 .git/edge/ 下 stock、limited、workbench 两种宽度；本机脚本及截图不进补丁。

真实 qwen3.8-flash：早期末轮格式不符触发降级，收紧单字段选择后重测。1440 宽 A100 七天 tr-d09b4a98d25c（37 件、可售 18、覆盖 3.4 天，模型三轮 813/688/983 ms），30 天 tr-9691df62b9e6（样本不足，不报覆盖，772/845/628 ms），均查需求和仓间余量。工作台 tr-d3b0f34cbac4、仓库岗 tr-055228d77000。390 宽依次 tr-3f489c92ed87、tr-ddb2fc8527da、tr-4d0bb341ed68、tr-55e26bb65344。8 次均从 8106 回查，无页面或控制台错误、无文档横向溢出。桌面 07 和 12 返回 200，无草稿。已测筛选清除报告、质检跳转；未在浏览器实际提交调拨或做断网重试，未单独补跑全量跳过项。
