# Agent 09 多语言客诉与质量追溯

2026-12-16 · 演示数据 · 独立验收

开发副本位于 `D:\Projects\crossborder-ecom\parallel-dev\agent09`，本地单分支克隆，分支 `work/liupeiyang`，实际 HEAD 为 `5e868d24a3cd885df262965d585ac58af701ddf1`，符合任务基线。原仓库已有已暂存和未暂存的 10、12 等变更，均未带入。没有提交、推送、改共享服务或迁移数据。本报告只覆盖 09 副本。

## 如何复核

1. 使用副本前端 [5209](http://127.0.0.1:5209/)，以演示管理员打开「售后中心 → Agent 09 售后洞察 → 分析客诉」。保持全部店铺、全部来源、7 天、Qwen 自动。
2. 在 12 月 5 日至 11 日的期初数据中，7 张退货单申请 8 件，实收已检次品 5 件，另 2 单待核。2 条评价中 1 条为 1–2 星，另有 3 张工单。12 条记录能确认 5 笔独立订单，3 条不能关联。上期没有记录。尺寸主题本轮有 5 条反馈，只有 2 笔已确认订单。
3. 展开主题看 E 编号、遮蔽后的原文和中文主题释义。可回原单核对，复制质检建议和供应商沟通草案。涉及多个商品时分 SKU 复制。发送前需人工核对关联、收件方和内容。无任何自动发信、退款、扣款、建草稿、判责或审批。
4. 将每期改成 3 天、来源选退货，可核对本期 4 单、上期 3 单。切英国店只看评价，REV-UK-204 没有原订单键。切离线规则可观察降级标记。选 2020-01-01 看空结果，填带空格的无效 SKU 查看错误并修正。AI 工作台保留「售后与退货洞察」和通用证据表。
5. 在「取证过程」看实际执行节点。分析请求只新增既有 AI 审计记录。权限拒绝走原审计。管理员审核轨迹列表时仅看到重新查询提示，避免历史摘要暴露旧范围数据。

## 接口与口径

`POST /api/ai/scenarios/return_insights` 支持空请求及原顶层 SKU。店铺与 SKU 只能在顶层传入。示例请求如下。

```json
{
  "store_id": "store-amz-us",
  "sku_code": "SKU-A100",
  "extra": {"days": 7, "as_of": "2026-12-11", "source": "all", "mode": "auto"}
}
```

- 每期 1–90 天，连续等长自然日。未指定截止日时取可见筛选结果中最新日期与演示日 2026-12-11 的较晚者。退货按 requested_at，评价与工单按 created_at，使用库内日期。质检及退款反映查询时状态，不能复原当日快照。source 可取 all、return、review、ticket，mode 可取 auto、rules。
- P1/P2 分别是本期和上期。退货原枚举与语义主题分列。只计数量可核平且已检的实收次品，未收、全待检、质检失衡单据另列。没有整期记录或未选来源时相应指标为 null。个别来源在可见记录集中的计数为 0 只代表查无记录。没有平台同步完成标记和可靠的出货分母，不推算退货率。
- 每条记录先核对同店原单、内部 SKU 与订单行。独立订单按店铺和原单去重，同单同品跨来源组单列。订单多商品在总数只计一次。一条反馈可涉及多个主题，各主题不可相加。评价没有订单外键，工单无单、无 SKU 或订单行不符一律列为未关联。相同文案绝不用于合并订单或买家。
- E 为反馈，L 为追溯，R 为已退款明细。退款须同店、同退货、同 SKU、同原单且状态 refunded，保留原币，金额不送模型、不跨币种相加。发热或冒烟即优先复核，其他实物问题累计 3 笔独立订单时提升优先级。低置信、独立订单不足 3 笔或最近一条反馈距今超过 7 天时标记人工复核。全局置信度是规则分，不能当作缺陷概率或供应商责任概率。
- 所有查询校验 UserContext。无 rma 拒绝，显式店仓越权拒绝。退货只查授权仓。发货与采购追溯要求同时有 sales、inventory、logistics、procurement 及相应仓库范围。退款明细额外要求 finance 和金额权限。不能查销售的岗位不显示原单号。无权的附加证据会给出受限说明。
- 两期合计最多 36 条，超限提示缩小范围，避免截断统计。响应过大时拒绝写入超过审计字段容量的内容。报告返回前重新读取两期反馈和关联，若已变化则拒绝展示。此保护不能替代跨系统一致性快照。

## 模型和证据

LangGraph 首先调用已注册的 get_return_insights，再用 LangChain 函数调用让 Qwen 对遮蔽片段输出多标签及置信等级。仅允许服务端签发的本次 E 编号，逐项检查遗漏、重复、主题枚举与冲突。再次调用模型时仅给出本期主题、来源、质检数、已查状态和可选证据编号。模型选择 trace_return_lots 或 check_return_refunds，可在取得证据后结束。工具按本次已校验范围统一核查，触发编号不授权任意取数。每个工具最多一次，至多三次模型请求，SDK 不重试，单次最多 18 秒，模型总预算取 35 秒和项目配置较小值。未配置、超时、返回非法或引用不实会明确标出规则降级或部分完成。轨迹仅含实际调用和简要结果。

原文只保留允许的问题词和标点，屏蔽邮箱、网址、数字、未知词等，不将订单、店铺、客户、供应商、自由提问和业务单号送入模型。模型仅能选主题和工具。中文释义为主题概括，建议由服务端按分类和复核动作组成。受控词表会丢失罕见词、口语及参数，未知问题需人工核实。外部真实买家数据上线前还需专门的隐私评估和多语言语料验证。

### 人工标注的 15 条反馈

[固定样本](../backend/tests/agent09_samples.py) 含英德日同义句与隐含续航问题、无法充电、否定、包装与刮伤并存、拉链、尺寸和安全反例。严格按每条标签集合完全相等计分。

| 方法 | 命中 | 观察 |
|---|---:|---|
| qwen4-max 结构化原始分类 | 15/15 | 模型输出经服务端校验后仍为 15/15 |
| 确定性规则 | 12/15 | 第 4、5、6 条英德日隐含续航问题均被分到待核 |
| 本地 BAAI/bge-large-zh-v1.5 | 6/15 | 1024 维归一化向量与中文主题原型点积取第一名，前三候选召回 8/16 个标签 |

另用独立内存 SQLite 注入 7 条反馈，在同一分析中混合三种来源。英文退货、德语重复工单、另一订单的英文工单和日语无订单评价共同形成续航主题。真实 qwen4-max 命中续航 5 条（1 退货、3 工单、1 评价），确认 2 单，跨来源同单同品 1 组，1 条无订单。同一批测试中的无法充电和包装破损各自归到独立主题。唯一退货尚未质检，次品件数为 null。模型依次选择了批次和退款工具。运行下方 tests.check_agent09 即可复现。

例如 “Fully charged in the morning, dead before lunch.” 在 BGE 中首选表面划伤，规则未识别，Qwen 正确归为续航短。德语 “Der Akku lädt nicht.” 的向量首选待核，Qwen 与规则均命中无法充电。Top-1 不能表达多主题，且本对照仅测试中文短原型，不代表模型在其他语料上的效果。没有为当前小样本增加在线向量依赖。复用项目 encoder_for_process 做内存评测，未连接或写入公共 Milvus 集合。规模扩大后可评测多语言编码器及独立授权集合，向量适合召回候选，不能作为订单关联凭证。

### 采购追溯

发货单必须对应销售订单和商品，出库流水须同幂等键、同仓、同数量、同原单。匹配 InventoryBatch、采购行、已过账收货单、质检分桶及供应商，验证良品采购入库流水。发货前同仓同品只能列为候选，最多列三条。缺失时显示断点与取证清单。

基线没有销售出库到采购批次的分配字段。可选只读 WMS 视图 `agent09_outbound_lots(txn_id, batch_id, qty)` 使用库存流水主键、批次主键和正数数量，需由可信仓储系统提供，客户端不能提交映射。单行单次发货、出库全量唯一分配且收货与良品入库均核对通过，才标为已确认发货来源。拆单、跨仓、缺少分配或质检冲突无法确认。仍需退件序列号才能追查具体退件。基线演示订单缺少相应销售发货凭证，完整链只在测试的内存 SQLite 模拟视图中跑通，未接真实 WMS、平台或供应商。

## 复现与结果

在独立目录按现有设置加载本机 Qwen 和专用测试库配置。浏览器服务使用副本默认 SQLite，未指向原演示库。基线 pyproject.toml 已声明 redis，uv.lock 漏记。实测冻结安装单独启动缺 redis，使用本机缓存执行下列同步补齐，未在 09 补丁中带入通用锁文件变更。共享分支应统一核对锁文件。

在 backend 执行，测试只用原 MySQL 测试身份及会话锁。浏览器演示用全新副本默认空库时可先执行 `python -m app.seed` 一次，已有数据无需初始化。

```powershell
$env:PYTHONUTF8='1'
uv sync --offline --extra dev --extra milvus
.venv/Scripts/python.exe -m tests.check_agent09
uv run pytest -v -s tests/test_agent09_quality.py tests/test_agent09_trace.py tests/test_pm_role_and_coordination.py tests/test_qwen_12_scenarios.py -k 'agent09 or return_insights or profit_attribution or strict_boundaries'
```

- 真实模型专项选中 39 项全部通过，14 项未选。多语言接口记录 tr-045ae240e105，包含 15 条本期标注与 3 条上期工单，qwen4-max 正确命中本期 15 条并实际选择追溯工具。另有 08、09 通用真机调用通过。其余专项包含模拟超时、假引用、非法工具、重复、注入、否定冲突、店仓和角色隔离、过期、取数变化、业务表前后比对、同 SKU 两供应商和凭证失衡。
- 全量回归在单独 PowerShell 进程将 DASHSCOPE_API_KEY 设为单个空格，仅此进程关闭外部模型，运行 `uv run pytest -v`。首轮 574 通过、19 跳过，1 个失败与 29 个初始化错误均来自旧测试依赖 tools.invoke_qwen_text，已保留兼容导出。等待测试库原有会话锁后，最终复跑收集 625 项，606 通过、19 跳过、0 失败，用时 584.29 秒（含排队）。跳过项为通用 Qwen 13 项、Agent 08 在线专项 3 项、Copilot 配对评测 1 项及 RAG 演示评测 2 项。通用 08 和 09 已在上方真实模型专项单独执行。没有新增跳过标记。
- 生产构建在 frontend 运行 `pnpm.cmd install --offline --frozen-lockfile` 和 `pnpm.cmd run build`，TypeScript 和 Vite 通过。

用独立终端分别运行以下命令。

```powershell
# backend
.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8109
# frontend
$env:VITE_PORT='5209'
$env:VITE_API_TARGET='http://127.0.0.1:8109'
pnpm.cmd run dev
# 仓库根目录，使用装有 Playwright 的本机 Python
python scripts/check_agent09.py
```

Edge 1366×940、390×940 双尺寸均通过。已验证模型取证、查看原单、两种复制、查询中切换条件、英国评价、无数据、非法 SKU 返回 400 后恢复、AI 工作台及布局无横向溢出。无非预期 HTTP 错误或控制台错误。每档 6 个成功 Trace 都通过直连 8109 回查。除 ai_analyses 以外 54 张表的行内容哈希前后一致。截图位于本机 backend/data/agent09-check，不纳入补丁。

| 宽度 | 售后页 | 切换条件时的旧请求 | 工作台 |
|---|---|---|---|
| 1366 | tr-6791df60dbf1 | tr-ec091ef125da | tr-e9d13ad7f19a |
| 390 | tr-78a2c653f05c | tr-158aaea4dd40 | tr-54e55b4273bb |

## 变更清单和合并注意

- 共享入口仅改 backend/app/ai/gateway.py 的 09 参数处理、释放查询事务与历史摘要遮蔽，共增加 7 行。交付前只读复查原目录已前进至 8606bc8，该文件相对基线有已提交差异且工作区仍有未提交改动。集成时按场景合并，尤其核对 extra 展开顺序、事务与 traces 分支。未改 schemas、注册表实现、Copilot、晨报、全局 CSS、数据库模型或其他 Agent。
- backend/app/ai/agents/finance_rma/tools.py 保留 get_return_insights、run_agent_09、旧模块导出和 08 归因接口，注册本域两项只读查询。新增同目录 return_intelligence/ 下的 __init__.py、feedback.py、semantics.py、model.py、trace.py、report.py 及 backend/app/ai/graphs/return_intelligence_graph.py。
- frontend/src/modules/finance_rma/RmaWorkspace.tsx 接入新增 ReturnInsights.tsx 与 return-insights.css。工作台复用既有通用响应显示。
- 新增 backend/tests/ 下 agent09_samples.py、check_agent09.py、test_agent09_quality.py、test_agent09_trace.py，以及 scripts/check_agent09.py 和本文。
- 补丁位置为副本上级目录的 Agent09.patch。生成时使用临时 Git 索引，仅列入上述 18 个文件。基线干净副本执行 git apply --check --whitespace=error。补丁仅针对基线。04、05 与原目录改动整合后仍需复测权限、审计、跨模块调用、构建和实际代理端口。
