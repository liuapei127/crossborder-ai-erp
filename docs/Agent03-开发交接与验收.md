# Agent 03 多站点 Listing 交接 · 2026-12-16

## 第二轮补验（本节优先于下方首版记录）

- 未集成首版用上级 Agent03-v2.patch；已完整应用首版（树 ea8c7f407fc7b2704292c878bb043fe92767a558）仅用 Agent03-v1-to-v2.patch。不要叠加。仍无 DDL。旧历史可读，旧待审版本缺少逐字段依据时取消后重新诊断。前后端需同步升级。
- 新版实测端口 5303 → 8203，专属 SQLite。下方命令对应替换端口，脚本也可通过 AGENT03_URL、AGENT03_API 覆盖。商品中心 → 属性分类与品牌标签 → 产品实测，人工确认后写入主档，非包装尺寸。新请求核对 ASIN、MSKU；三维尺寸按顺序比对，标识混用单位、疑似外箱、材质矛盾。只处理受支持的三维写法，仍需人工核实主档凭证。
- 模型选取证据与表达，由服务端将引用分配至适用字段。版本保留原建议、人工结果、理由和授权快照，仓库范围有限时隐藏历史客诉快照。过期、旧版和权限变化需重查。审批与取消采用条件状态更新。复盘按 UTC 排除整个生效日，对比此前和此后各七个完整自然日；搜索词仍仅快照，不推算因果。
- 16 项专项通过，新增实际双线程并发确认、混用单位与包装、错配标识、受限快照、材质冲突。MySQL 全量 752 通过、20 按配置跳过、0 失败，见 ../agent03-v2-full.log（相对仓库根）。前端构建通过。Edge 1440/390 商品、工作台、广告岗共六次真实 qwen4-max 通过，截图 ../agent03-edge-v2。英国 A300 缺证 tr-bbea3a94e9d2，未写尺寸；美国 A100 有实测样本 tr-61b434000e39，10.00 x 5.00 x 2.00 in。另验 PM 重新打开关键词草稿、查看授权依据并取消。首版的旧截图和验收记录保留如下。

## 首版记录

基线 work/liupeiyang 8606bc80d91db64f98b2acf8309c1f238ef6c66d + 119 项工作区差异，独立索引 .git/base03 的树 adf3166209b51fc84dc3aa93a6091d7879921519。包含 04、05、09 首版、12 集成。目录 parallel-dev/agent03，增量在上级 Agent03.patch。未提交、未推送，不能对裸 HEAD 或已应用版本直接重复套用。

## 操作和复测

1. 在独立副本 backend 执行 `uv sync --frozen --extra dev --extra milvus`。仅在演示进程传入已有授权模型配置，指定 `DATABASE_TARGET=configured`、`DATABASE_URL=sqlite:///./data/agent03.db`、`RAG_BACKEND=local`、`REDIS_URL` 为空。仅新建空演示库执行 `uv run --no-sync python -m app.seed`，启动 `uv run --no-sync uvicorn app.main:app --host 127.0.0.1 --port 8103`。不得重置现有库。
2. frontend 执行 `pnpm.cmd install --frozen-lockfile`，设置 `VITE_API_TARGET=http://127.0.0.1:8103`，`pnpm.cmd run dev --host 127.0.0.1 --port 5203 --strictPort`。在商品中心的多站点 Listing 页选 US-A100-BLK，点诊断与版本、诊断与改写。工作台选 SKU-A300 需指定站点。广告岗只读；广告关键词跳转使用 store_id|sku_code。
3. 在空库种子上先问美国站 SKU-A100 买家多次提到尺寸不符，核查标题、五点和缺口。用户说法不算证据。无实测值时显示缺口，只给保守文案。仅在个人临时库通过 `PATCH /api/catalog/skus/sku-a100` 传 `{"specs":{"product_cm":[25.4,12.7,5.08]}}` 模拟录入实测，再运行。勾选变化的标题保存，换 PM 复核，展开版本查看本地观察。修改只在 ERP 生效。
4. backend 测试进程使用已授权 TEST_DATABASE_URL、DASHSCOPE_API_KEY 设一个空格、限流 600、local 检索、Redis 禁用，保留 conftest 身份和锁。`uv run --frozen --no-sync pytest -q tests/test_agent03_listing.py` 13 过；商品及 PM 原测试 20 过。`uv run --extra dev --extra milvus pytest -v` 749 过 20 跳过 0 失败；外部模型、检索等 opt-in 未在全量中开启。日志上级 agent03-full.log。模拟超时、假引用、过期快照、客户注入与证据变化，交错编辑模拟并发，不是多机压测。
5. frontend `pnpm.cmd run build` 首次缺 FindingItem.evidence_ids 类型，修复后通过。根目录 `python scripts/check_agent03.py` 依赖 Playwright、Edge 和独立服务。首次入口定位隐藏按钮，改走行操作后 1440/390 下商品、工作台、广告岗 6 次 qwen4-max 通过，无控制台报错及页面横溢；管理员追踪直接回查 8103。截图上级 agent03-edge/{catalog,workbench,restricted}-{1440,390}.png、confirmed.png。另验 US-A300-5M 迟到响应 tr-f947887b97e8 不污染英国站。
6. 首次 shell 中文请求 400，JSON 客户端与浏览器通过。真实 qwen4-max 缺尺寸 tr-bad6e23bbda7 选 peers、feedback、search、sales，未套包装尺寸；有尺寸 tr-bb45ce051438 得 10.00 x 5.00 x 2.00 in，Edge 管理员保存仅标题，PM 确认 v1.0 到 v1.1，待观察。样本非真实商品资料。

## 集成边界

- backend/app/ai/agents/catalog/tools.py 保留 01 和 get_sku_catalog，只替换 03 实现。graphs/listing_optimization_graph.py 两轮最多各 18 秒，不重试。模型选只读查询及排序、再选受控表达和证据；不是无限循环调查或开放式写作。无效输出回退。公共 llm.py 仅增可选 timeout；gateway.py 增顶层 listing_id/version_label、拒绝 extra、追踪省略问题、通用草稿排除 listing_revision。schemas.py 与 frontend/src/lib/api.ts 增可选 listing_analysis，注意保留其他场景。
- domains/catalog/router.py 增 product_cm、手工 PATCH 的可选 version、revisions 接口。listing_optimization/facts.py 逐项核对 SKU 原名、材质与产品尺寸，当前只覆盖种子五种名称与英美英文；未登记品类或未知材质暂停采纳，新增品类需先审核词表。人工可换候选标题、调整卖点或关键词，不接受任意新属性。旧手工 PATCH 调用不传 version 时无法识别客户端早先读取的版本。不是平台强制规则或认证校验服务。
- signals.py 只查同店同 SKU，不归因单个 MSKU。销量为付费及履约状态订购量；退货申请排除已拒绝，按仓授权；差评为三星及以下关键词线索，非去重人数。竞品只比同币主档参考价，超过 14 天标过期。搜索词无事实日期，比较生效时与当前快照而非窗口转化。观察按 UTC 生效日划分前后各 7 个自然日，生效日包含当天生效前时段；无单日不补零，数据不足待观察。无平台发布、实验或收益归因。
- review.py 复用 AIAnalysis 和 AIActionDraft，按追踪号及字段幂等，需另一名有 listing 动作且能复核所有引用的人员确认，7 天失效。内容指纹、证据摘要、行锁与条件更新；历史仅覆盖这条新修订流程，旧手工编辑不回填。无 DDL、无依赖变更。前端 CatalogPage.tsx、ListingReview.tsx、AIWorkbenchPage.tsx 合并时保留其他 Agent 的选择器及权限逻辑。
- 在匹配树执行 `git apply --check ../Agent03.patch` 后应用。回退前先处理待审记录，保留通用草稿排除保护，按增量反向检查，不能清库；已确认文案按历史差异人工另建纠正版本。回退代码不撤销已执行的数据。未连接 Amazon 发布或真实客户数据。
