# Agent 09 多语言客诉与质量追溯

2026-12-16 · 演示数据 · 独立验收

开发副本位于 `D:\Projects\crossborder-ecom\parallel-dev\agent09`，本地单分支克隆，分支 `work/liupeiyang`，实际 HEAD 为 `5e868d24a3cd885df262965d585ac58af701ddf1`，符合任务基线。原仓库已有已暂存和未暂存的 10、12 等变更，均未带入。没有提交、推送、改共享服务或迁移数据。本报告只覆盖 09 副本。

## 第四版 · 原序列号复售

当前独立实例 [5209](http://127.0.0.1:5209/) → 8109 使用 `backend/data/agent09-resale.db`。本版仍基于 work/liupeiyang 的 5e868d2。以下样例只在该隔离库有效，早期补丁和数据文件均保留。

### 体验一件退回商品的再次销售

1. 使用演示管理员，在「销售中心」检索 `SO-US-D50ACDF6B17446` 并点「发货」。平台订单号为 `RS-READY-09`，该单尚未发货。
2. 仓库选择深圳国内中转仓（wh-sz-cn）。找到 `LOT-20261216-5A54548A`，采购余量为 0，退回良品可选 1 件。将「原序列号复售」数量填 1，在下方输入演示序列号 `DEMO09-UNIT-001`。已通过 Edge 检查按钮可提交后取消，未消耗该件。手动确认将实际扣减独立库库存，样例只能成功发货一次。
3. 查完整历史可进入「售后中心 → Agent 09 售后洞察」。选择 `SKU-A100`、退货、2026-12-16、1 天。找到 `LOT-20261216-3C967669` 对应的两张发货凭证。自动模式由 Qwen 选择工具，离线规则可复核全部授权证据。
4. 该批收货合格 1 件，采购单 `PO-20261201-001`，收货单 `RCV-A5E45BC90EE1`。两次发货后采购余量仍为 0，第二笔仅消耗第一次退回的良品。两笔退货分别与各自的发货单关联。

| 环节 | 订单 / 运单 | 退货 / 质检 |
|---|---|---|
| 首次销售 | SO-US-3059C45D0F3040 / SHP-D393C824 | RMA-20261211-B68A0188B7 / 良品 ITXN-RET-CC84A04E |
| 原序列号复售 | SO-US-48266D0E930D4D / SHP-D293D98B | RMA-20261211-749EEDA8B7 / 次品 ITXN-DMG-E45712D1 |

### 资格与记账

- 保留第三版首次销售的 SKU 与序列号摘要。后续销售由该摘要和上次合格退货入库流水主键生成本轮索引。历次发货、退回分别有唯一凭证，配合仓库 SKU 余额锁、事务回滚和原请求幂等键控制并发。不删除旧索引，不改写旧单据。复售后再次退回可进入下一轮。
- 仅允许有完整面单、原出库序列号、退件入库和原采购链的良品。只扫批号、无退件登记、次品隔离、仍待检、凭证冲突均不放行原序列号。待检转良品还需整单收齐、待检清零，原始数量与复检分桶、审计指纹和时序全部核平，所有待检件均转良品。复检接口没有逐件归属，部分或混合复检不能指定哪件合格。
- 可复售件属于实际退回仓。异仓退货要有退回仓、原发货仓、采购批次所在仓及相关店铺权限。原采购余量和可复售量分列。已识别的可复售件从无批号可选量中扣除。复售只扣实际所在仓良品库存，首售件才扣采购批次。初次销售与复售混发时，两项数量相加，含复售的批次逐件扫码。
- 发货选批 GET 的批次项保留 `remaining` 表示采购余量，有符合条件的退回件时另有 `resale_available`，不回显原序列号、前任客户或原店铺。原发货 POST 的批次项新增可选 `resale_qty`。示例为 `{"batch_no":"LOT-20261216-5A54548A","qty":1,"resale_qty":1,"serial_numbers":["DEMO09-UNIT-001"]}`。qty 为该批总数。页面显式提交复售数，服务端复核扫描结果，错误序列号不能代扣首售库存。兼容第三版未传复售数的请求，按已确认的原序列号自动识别。重放按原凭证核对，不按当前可用量重新分配。
- Agent 09 只读复核每轮退件、订单、运单、原采购证据及凭证时间，展示 `resale_qty` 和去重的 `resale_receipts`。当轮退件与历次入库分列。上游凭证失效或越权时不确认下游来源。单据只用于内部核对，Qwen 不接收原始序列号或索引。演示数据集在请求内核对历史，未引入新表或迁移。大规模上线前需要专用的序列号库存索引、不可变事件留存和并发压测。未实现外部 WMS、设备校验、序列号更换、非销售库存调拨的逐件追踪，也不推断退款或供应商责任。

### 第四版验收

后端在独立 PowerShell 运行下列命令，保留测试库身份校验及原 MySQL 会话锁。仅离线 pytest 进程关闭外部调用。前端执行 `pnpm.cmd run build`。

```powershell
$env:DASHSCOPE_API_KEY=' '
uv run pytest -v tests/test_agent09_resale.py tests/test_agent09_return_units.py tests/test_agent09_outbound.py tests/test_agent09_trace.py tests/test_agent09_quality.py tests/test_wave2_sales_ads.py tests/test_wave2_finance_rma.py tests/test_wave2_inventory.py
uv run pytest -v
```

浏览器写入验收后端须在单独配置了真实模型的终端启动。采用下文第二版的专用库启动命令，文件名全部替换为 `agent09-resale.db`。在独立副本根目录运行 `python scripts/check_agent09_resale.py`，使用实际业务接口，每轮两个宽度共消耗两件测试采购额度。可另用 `python scripts/check_agent09_resale.py --prepare-demo` 留下一笔待发订单，已有例单会保留。新库中批号和订单号以实际输出为准。脚本核对代理、健康检查、审计 Trace 和指定 SQLite 文件，不能用于共享库。

- 后端全量 658 项，639 通过、19 跳过、0 失败，用时 302.27 秒。原有跳过项为通用 Qwen 13、08 在线专项 3、Copilot 配对 1、RAG 评测 2。下列浏览器验收单独使用真实模型。
- 专项最终 159 项通过，含 11 项本版新增测试。验证同一商品三轮销售、两次良品退回后次品隔离、原单幂等重放、复售并发、混合发货、写入回滚、异仓收货、旧入库凭证损坏、复检证据与混合复检拒绝。TypeScript 和 Vite 构建通过。
- Edge 1366×940 真实 qwen4-max 调用 tr-93642be4a821，模型选择批次与退款工具。390×940 离线规则 tr-b3a7c7c3b0c0。两档都经历错序列号 400 后纠正、复售、重复提交和再次退回隔离。验证出库前后原采购余量、各自的质检流水、无横向溢出及无意外控制台错误。错号和分析前后各 54 张非 AI 分析表内容一致。
- AI 工作台桌面和窄屏真实 Qwen 分别为 tr-0e9f74726e8b、tr-6e1d670b036b，均查到复售 1 件、上次良品入库及本次次品隔离流水，54 张非 AI 分析表哈希未变。保留例单再验证 tr-10850f40de35，未提交发货。截图保存在本机 `backend/data/agent09-resale-check`，不打包。

### 第四版补丁

新增 backend/app/domains/inventory/resale.py、backend/tests/test_agent09_resale.py、scripts/check_agent09_resale.py。修改原 09 的 outbound_lots.py、return_units.py、return_intelligence/trace.py、OutboundLots.tsx、ReturnInsights.tsx 和本文。共享 SalesWorkspace.tsx 在原发货成功提示补充复售说明，保留其他窗口的销售和广告改造。无新增公共模型、配置、依赖或数据库结构变更。

在独立副本上级目录按起点只选一份。以下补丁重放后树内容一致。共享目录只做只读应用检查，未合并、未提交、未推送，未执行多窗口联合回归。

| 起点 | 补丁 | 文件数 |
|---|---|---:|
| 首版，尚无出库选批 | Agent09-from-v1-to-v4.patch | 22 |
| 第二版，已有出库选批 | Agent09-from-v2-to-v4.patch | 17 |
| 第三版，已有退件面单及序列号 | Agent09-resale.patch | 10 |
| 干净 5e868d2 | Agent09-v4.patch | 34 |

以下为早期版本的验收记录。第三版关于原序列号不可复售的限制已在第四版解除。

## 第三版 · 退件标签和商品序列号

2026-12-16，独立副本仍基于 5e868d2。第三版验收时 5209 → 8109 指向专用 `backend/data/agent09-returns.db`。前两版数据文件保留，不清库，也不自动补历史序列号。下方较早的验收记录分别对应各自的库。

### 复查已录入的退件

以演示管理员进入「售后中心 → Agent 09 售后洞察」，填 `SKU-A100`，来源选退货，截止日 2026-12-16，每期 1 天。分析后找到退货单 `RMA-20261211-86D6416534`。演示编号的日期来自系统固定演示日，筛选使用库内申请时间。若自动模式没有调用追溯工具，切换离线规则重查。

实测原单 `SO-US-468D1FDEA3ED4B`、运单 `SHP-DA9AE6AD`、销售出库 `ITXN-OUT-697BFB59`。两批均归属 `PO-20261201-001`，供应商为深圳优品家居供应链（演示）。

| 批号 | 发货 | 初检与入库流水 | 退件证据 |
|---|---:|---|---|
| LOT-20261216-C464AF6B | 1 件 | 次品隔离 1 件，ITXN-DMG-8C1ABADA | 面单、序列号及实物批号全部核平，已确认 |
| LOT-20261216-1827CAEE | 2 件 | 良品可售 1 件，ITXN-RET-33611A99 | 面单及批号相符，缺少序列号，候选 |

发货和退件分别判断。点击「核对运单与质检流水」可继续查采购收货和良品入库流水。退件初检记录不随待检复核自动改写，不证明造成损坏的原因或供应商责任。

### 操作和接口

1. 销售中心按实物选批，展开「登记出库序列号」，逐件录入。原 `batch_allocations` 每项可带 `serial_numbers` 字符串数组。登记者须填足该批数量，单次最多 200 个，区分大小写。未登记序列号的旧出库记录只支持批号候选。无采购批号库存无法据此恢复来源。
2. 申请并授权退货。在「售后中心 → 待质检」对应行登记退件承运商与面单号。沿用 `POST /api/finance-rma/returns/{id}/tracking`。旧面单若没有对应登记摘要，需重新登记。分包时先收一包，再登记下一包。已入库凭证引用当时的面单事件，更换当前面单不影响旧凭证和幂等重放。
3. 售后或库存工作台选择质检入库，填写良品、次品、待检数，勾选「核对退件标签和序列号」。仓库再次独立扫描实收面单号，每件录入商品序列号或实物批号。修改分桶件数时须重录。只录序列号可反查发货批次，同时录入两项时二者必须一致。仅批号必须能唯一定位原发货批次，跨多张运单不猜测。未勾选时保留旧收货流程，不能据此新增退件关联。
4. 两个质检接口共用校验。库存入口 `POST /api/inventory/rma/{id}/qc-receive` 支持以下内容。售后入口 `POST /api/finance-rma/returns/{id}/qc-receive` 沿用良品和次品两项。示例编号需替换成对应演示单据的实物值。

```json
{
  "request_key": "qc-demo-one",
  "sellable_qty": 1,
  "damaged_qty": 1,
  "return_scan": {
    "tracking_no": "DEMO-PARCEL-01",
    "items": [
      {"bucket": "damaged", "serial_no": "DEMO-UNIT-01", "batch_no": "LOT-A"},
      {"bucket": "sellable", "batch_no": "LOT-B"}
    ]
  }
}
```

- 逐件明细上限 100，必须完整覆盖本次各桶。序列号为 4–64 位，首位英数，后续允许英数及点、下划线、冒号、斜线、短横线。重复、超额、错单、错批、无标签登记、面单不一致等拒绝入库。换入口重试同一请求时，调换明细顺序允许，换件、换分桶或省略已绑定的凭证拒绝。
- 服务端核验授权店铺、收货仓与发货仓、原单行、SKU、退货申请时间、运单与真实销售出库记录。按原订单锁定并核算此前有效登记，候选也占核验额度。销售出库和退货入库的序列号各有独立唯一事件。质检、库存、单据和核验事件在同一事务提交，失败整体回滚。追溯只读，不发消息、不审批、不补写业务数据。
- `inventory.return_scan.v1` 记录逐件关联，库存事务 SHA-256 绑定明细，面单登记、发货及实收序列号索引分别复核。只把有权且通过采购链验证的发货证据与本张退货单关联。附加字段 `returned` 只显示反馈编号、退货单号、初检结果、件数、核验状态及质检流水。评价、工单和同单其他退货不继承该核验结论。
- 沿用原退货单物流字段及其业务权限。新增清单和索引仅保存面单或序列号摘要，AI 报告和模型输入不带原始面单、序列号或这些摘要。摘要用于比对，不提供加密保证。审计事件及指纹须一并保留，不能防止两处同时被篡改。第三版按同一 SKU 内序列号唯一建索引，当时不支持同一序列号退回后二次销售、换标或人工解绑。未接物流商接口、真实扫描设备及外部 WMS，未实现历史实物凭证回填或补绑。

### 第三版复测

在独立副本 backend 运行，保留原 MySQL 身份和会话锁。外部调用仅在离线 pytest 进程中关闭。

```powershell
$env:DASHSCOPE_API_KEY=' '
uv run pytest -v tests/test_agent09_return_units.py tests/test_agent09_outbound.py tests/test_agent09_trace.py tests/test_agent09_quality.py tests/test_wave2_sales_ads.py tests/test_wave2_finance_rma.py tests/test_wave2_inventory.py
uv run pytest -v
```

前端运行 `pnpm.cmd run build`。浏览器写入验收请用另一个可调用 Qwen 的终端，采用下方第二版专用库启动命令，将其中所有 `agent09-outbound.db` 替换为 `agent09-returns.db`。保留前端 5209 代理，仓库根目录执行 `python scripts/check_agent09_lots.py --units`。脚本会保留收货、发货、质检等演示记录，每轮消耗 20 件采购额度。不要在共享实例运行。

- 全量 647 项，628 通过、19 跳过、0 失败，含排队 283.60 秒。原有跳过项为 Agent 08 在线 3 项、通用 Qwen 13 项、Copilot 1 项和 RAG 2 项。第三版的真实 Qwen 通过下列独立浏览器验收执行。
- 最终专项 148 项全部通过（含排队 341.69 秒）。其中本版新增 12 项，覆盖同单多包、批号候选、同批多运单、双入口与跨退货单并发、幂等重放、越权、错单、重复标识、初检分桶、历史凭证破坏和写入失败整体回滚。前端 TypeScript 与 Vite 构建通过。
- 额外在全新隔离 SQLite 使用接口收货和销售出库各 100 件，按同一批号与 100 个不同序列号一次质检，跨入口反序重放，最终只有一条发货链，确认退件 100 件。该次规则报告含复核共执行 28 条 SELECT，最大审计明细 19,264 字节。这是单次功能边界检查，不代表生产性能。另以 SQLite query_only 读取第二版旧运单 SHP-B0C805B6，两批仍为已确认发货，未虚构退件序列号或关联。
- Edge 1366×940 使用真实 qwen4-max，Trace tr-c17756f1e87c，模型依次选择追溯和退款工具。390×940 显式离线规则 tr-802c0c5eee76。两档均验证出库序列号、退件授权及面单登记、错面单 409 后纠正、两批不同核验状态、指向相应初检流水、报告不含面单及序列号、无非预期 HTTP 或控制台错误和横向溢出。错误提交和分析前后，除 ai_analyses 外的 54 张表哈希相同。验收脚本首轮因按钮带实时计数定位超时，已修正并复测，保留早期演示单。
- 在界面将发货来源与退件批次分开标注后，再以 1366 真实 qwen4-max（tr-bcb7cf836ad4）及 390 离线规则（tr-e2d2357c8d6d）复查。两档均同时看到已确认的两条发货来源、一条退件确认和一条退件候选，54 张非 AI 分析表未变。
- AI 工作台两档真实 Qwen 分别为 tr-0527a48275ba、tr-0eb718ad17fe，均返回上述两批及相应核验状态，54 张非 AI 分析表哈希未变。截图保存在本机 `backend/data/agent09-returns-check`，不打包。

### 第三版交付与合并

第三版新增 backend/app/domains/inventory/return_units.py、backend/tests/test_agent09_return_units.py、frontend/src/modules/inventory/ReturnLabels.tsx。修改此前 09 的 outbound_lots.py、return_intelligence/trace.py、ReturnInsights.tsx、OutboundLots.tsx、scripts/check_agent09_lots.py 及本文。共享文件只在独立副本做必要接入，保留其余窗口已有逻辑。

- backend/app/domains/finance_rma/router.py 在面单登记写摘要，在售后质检及重试校验凭证。backend/app/domains/inventory/router.py 在库存质检、待检和重试接入同一逻辑。两入口需同时更新。
- frontend/src/modules/finance_rma/RmaWorkspace.tsx 增加退件标签登记入口。frontend/src/modules/inventory/ReturnInspection.tsx 是售后和库存共用弹窗。无公共数据模型、表结构、依赖或全局样式变更。
- 以下补丁都位于副本上级目录。根据起点只选一份。首版和第二版旧补丁原样保留。对实际共享目录仅执行只读应用检查，未合并、未提交或推送，未做多窗口集成验收。

| 起点 | 第三版补丁 | 文件数 |
|---|---|---:|
| 已有首版 09，尚无出库选批 | Agent09-trace.patch | 19 |
| 已有第二版 09，包含出库选批 | Agent09-returns.patch | 13 |
| 干净 5e868d2 | Agent09-v3.patch | 31 |

## 如何复核首版期初数据

出库和退件验收库另有 12 月 16 日记录。查看下列初始数字时将截止日设为 2026-12-11。新批次操作与独立库命令见下方「采购追溯与实际出库」。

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

### 采购追溯与实际出库（第二版）

在 [5209](http://127.0.0.1:5209/) 的独立出库验收库中，以演示管理员进入「售后中心 → Agent 09 售后洞察」。内部 SKU 填 `SKU-A100`，来源选退货，截止日填 2026-12-16，每期 1 天。分析后在「发货与采购批次」展开「核对运单与质检流水」。自动模式由 Qwen 选择工具，若未查批次，可选离线规则复核全部授权证据。

#### 出库如何记账

1. 采购单按实际质检收货。仅已过账且能核平良品入库流水的采购批次可被确认。次品及待检量不参与选批。
2. 「销售中心 → 已审核待发订单 → 发货」选择明细和发货仓库，按实物标签填写每批件数。超过五批可搜批号，筛选保留已选数，换仓、切行、刷新会清空数量。无批号部分须独立核对。发货写入由有权的操作员确认，分析端没有发货或补录权限。
3. 候选接口 `GET /api/sales-ads/orders/{order_id}/outbound-lots?order_item_id=...&warehouse_id=...` 校验销售操作、订单店铺、仓库及明细。只提供批号、收货日期、余量和可用数，不附采购成本、供应商或其他店铺明细。无批号上限取可用量与良品扣除批次余量后余额的较小值。
4. 既有 `POST /api/sales-ads/orders/{order_id}/ship` 增加以下字段。没有可选批次时保留原无批号请求。有批次时必须明确分配，不能靠省略字段消耗采购批次。未填无批号数量且已选批次时按零处理。

```json
{
  "order_item_id": "订单行主键",
  "warehouse_id": "wh-sz-cn",
  "ship_qty": 3,
  "carrier": "UPS-Demo",
  "request_key": "本次发货唯一键",
  "batch_allocations": [
    {"batch_no": "LOT-20261216-2C2A6BDA", "qty": 1},
    {"batch_no": "LOT-20261216-E41800C0", "qty": 2}
  ],
  "unbatched_qty": 0
}
```

最多 32 个不同批号，件数为正整数，各批与无批号部分合计等于发货数。MySQL 依次锁定原订单、仓库 SKU 余额和按主键排序的批次，SQLite 在读取发货数据前取得写事务。同一次事务完成原库存出库、批次余量扣减、订单行更新、运单和分配凭证。原幂等键相同且分配一致时返回原凭证，不再扣减。改行、改批或改数量拒绝重放。

基线缺少销售出库分配表。本版复用审计事件 `inventory.sales_pick.v1`，按库存事务主键保存结构化分配清单，记录各批前后余量、采购单、供应商、收货和良品入库主键。销售出库流水 `request_fingerprint` 保存清单 SHA-256，核对关联和一致性。无需改表。该摘要不能抵御同时篡改两处数据，审计记录也须与库存流水同步留存。若上游将该字段用于其他幂等逻辑，应先统一用途，生产规模可迁到有外键、唯一约束与留存策略的分配明细表。

#### 分析如何核实

按授权店铺、原单和 SKU 查找反馈发生前的销售运单，排除更晚的补发。核对出库流水幂等键、原单、仓库、商品、数量和过账时间，逐批匹配分配指纹、订单行、批次、已过账收货单、采购行、质检分桶、良品入库和供应商。一个运单可以有多行批次证据，多次发货可分别核对。**已确认仅表示发货来源**。同一退件对应哪一批仍需退件标签、序列号或仓库凭证。不得累计这些行作为缺陷件数、退款数或供应商责任数。

- 明确无批号部分、分配凭证冲突、收货或质检失衡均标明缺少关联。不会自动按先进先出、同 SKU 或时间接近推断实物批次。
- 只有缺少 ERP 分配记录及指纹的历史运单才检查可信只读视图 `agent09_outbound_lots(txn_id,batch_id,qty)`。历史视图只支持唯一明细、单次全量分配，其他可核对的同仓同品收货仅列候选，至多三条。该视图只用内存模拟验证。新出库全链无需视图。
- 本版只覆盖销售订单发货。独立扫码、FBA 调拨、盘点和退件回仓不会自动重建原采购批次。其他业务导致批次余量超出良品库存时，选批会拒绝继续，需先复核台账。未接外部 WMS、实物扫码设备或真实供应商系统。

#### 出库专项验收

在独立 backend 进程内设置 `$env:DASHSCOPE_API_KEY=' '` 关闭外部调用，仅用于下列 pytest。沿用原 MySQL 测试身份和会话锁。

```powershell
uv run pytest -v tests/test_agent09_outbound.py tests/test_agent09_trace.py tests/test_agent09_quality.py tests/test_wave2_sales_ads.py tests/test_wave2_finance_rma.py -x
uv run pytest -v
```

首轮严格禁止发货请求额外字段导致旧审核拦截从 400 提前变成 422，已保留旧顶层行为和新批次项严格校验。最终专项 109 项通过，含最后一件并发争用、同键重试、两批多次发货、混合无批号、权限、事务回滚、凭证损坏、时间错位。全量 616 通过，19 跳过，0 失败，用时 183.74 秒。跳过范围同下方首版记录。前端 `pnpm.cmd run build` 通过。

写入验收单独启动以下后端，使用已配置真实模型的终端。前端仍指向此实例。仅在专用文件尚不存在时初始化，不清理已有库。首版只读验收与此实例分开运行。

```powershell
# 在独立 backend 目录
$env:APP_ENV='demo'
$env:DATABASE_TARGET='configured'
$env:DATABASE_URL="sqlite:///$((Get-Location).Path.Replace('\','/'))/data/agent09-outbound.db"
if (!(Test-Path data/agent09-outbound.db)) {
  .venv/Scripts/python.exe -c "from app.core.database import init_db,engine;from pathlib import Path;assert engine.dialect.name=='sqlite' and Path(engine.url.database).resolve()==Path('data/agent09-outbound.db').resolve();from app.seed import seed_demo_data;init_db();seed_demo_data()"
  if ($LASTEXITCODE) {throw '独立库初始化失败'}
}
.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8109

# 另一个终端，在独立副本根目录，确认 5209 已代理到 8109
python scripts/check_agent09_lots.py
```

脚本核实两个服务的演示库类型，通过只读分析的唯一 Trace 在 API 和指定 SQLite 文件中确认代理。每次运行两个尺寸，共使用采购单 PO-20261201-001 的 20 件收货额度，保留演示单据。重复验收需留意剩余额度。浏览器核对切仓重置、分配不足或超量禁用、批号搜索、两批扣账、同键重放、申请退货和展开凭证。截图位于 backend/data/agent09-outbound-check。全程使用本地演示数据及真实 ERP 接口。

| Edge 宽度 | 模式与 Trace | 运单 | 销售出库 |
|---|---|---|---|
| 1366 | qwen4-max · tr-fbb45791e3ee | SHP-B0C805B6 | ITXN-OUT-3E37243E |
| 390 | 离线规则 · tr-9b77d82075fb | SHP-8EE6DAA3 | ITXN-OUT-459821A6 |

桌面端 Qwen 对 5 条脱敏反馈分类，依次选择批次和退款工具。订单 SO-US-AAE74BBB9DE14D 的两个批次对应上方示例，分别回查到 RCV-A5DEA303E8CF / ITXN-IN-D1956001 和 RCV-8BE1841B7034 / ITXN-IN-33208B57。两次收货各合格 3、次品 1、待检 1，分配后分别余 2 和 1。两批归属深圳优品家居供应链（演示）。同一验收库的 AI 工作台两档真实 Qwen 验收 tr-45a27a7acea4、tr-b0368c06ceda 均返回此运单两条批次证据。54 张非 AI 分析表哈希未变。无横向溢出、控制台或 HTTP 错误。

## 首版复现与结果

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

- 首版共享入口仅改 backend/app/ai/gateway.py 的 09 参数处理、释放查询事务与历史摘要遮蔽，共增加 7 行。交付前只读复查原目录已前进至 8606bc8，该文件相对基线有已提交差异且工作区仍有未提交改动。集成时按场景合并，尤其核对 extra 展开顺序、事务与 traces 分支。未改 schemas、注册表实现、Copilot、晨报、全局 CSS、数据库模型或其他 Agent。
- backend/app/ai/agents/finance_rma/tools.py 保留 get_return_insights、run_agent_09、旧模块导出和 08 归因接口，注册本域两项只读查询。新增同目录 return_intelligence/ 下的 __init__.py、feedback.py、semantics.py、model.py、trace.py、report.py 及 backend/app/ai/graphs/return_intelligence_graph.py。
- frontend/src/modules/finance_rma/RmaWorkspace.tsx 接入新增 ReturnInsights.tsx 与 return-insights.css。工作台复用既有通用响应显示。
- 新增 backend/tests/ 下 agent09_samples.py、check_agent09.py、test_agent09_quality.py、test_agent09_trace.py，以及 scripts/check_agent09.py 和本文。
- 首版补丁位置为副本上级目录的 Agent09.patch。生成时使用临时 Git 索引，仅列入上述 18 个文件。基线干净副本执行 git apply --check --whitespace=error。补丁仅针对基线。04、05 与原目录改动整合后仍需复测权限、审计、跨模块调用、构建和实际代理端口。
- 本次新增 backend/app/domains/inventory/outbound_lots.py、backend/tests/test_agent09_outbound.py、frontend/src/modules/sales_ads/OutboundLots.tsx、scripts/check_agent09_lots.py。更新 return_intelligence 下的 feedback.py、trace.py、report.py，及 ReturnInsights.tsx 和本文。
- 本次另有三处共享修改。backend/app/domains/sales_ads/router.py 仅增加发货选批及请求重放处理。frontend/src/modules/sales_ads/SalesWorkspace.tsx 仅在发货弹窗和提交流程接入批次。两者须保留 04、05 已改的查询及广告逻辑。backend/app/domains/inventory/service.py 给余额读取加行锁，集成时复核其他库存操作的锁顺序。没有更改共享表、网关或全局样式的额外差异。
- 仅复现第二版时，已含首版的工作区只使用同级 Agent09-outbound.patch（12 个文件）。干净 5e868d2 使用 Agent09-v2.patch（25 个文件）。两份选其一，原始 Agent09.patch 保留。对现有集成目录只做 git apply --check，未写入或在其上执行测试。
