# Agent 01 商品资料复核与主档补全

2026-12-16 · work/liupeiyang · 演示数据

## 开工基线与合并

共享仓库只读。HEAD 为 `8606bc80d91db64f98b2acf8309c1f238ef6c66d`，保留开工时 49 个已修改文件和所有未跟踪源码、测试、文档及锁文件。已核对 test_agent_supplier_brief_links.py、listing_optimization_graph.py、executive_brief、outbound_lots.py、resale.py、procurement/markets.py。独立副本在 `parallel-dev/agent01`。未提交或推送。最终增量为 19 个文件，重放校验见本机验收目录 replay-final.log 和 delivered.json。

本机证据目录为 `parallel-dev/agent01-qa/`。开工时 386 个文件的 SHA-256 清单为 baseline.json，清单 SHA-256 为 `5e8d271c4252ca1a5529e10b41c5b4069fa00c2fd45cef0dbe27272df82c172f`。副本临时 Git 索引树为 `6a3ac3253b8b41eb932fd20c5a408a053c9669fc`，并非提交。重放时保留仓库两个 Git 钩子的可执行模式。

补丁 `parallel-dev/Agent01.patch` 只适用于包含两轮未提交集成的开工工作区。先在匹配副本运行 `git apply --check ../Agent01.patch`，确认后再应用一次。若已合并 06 或 07，逐块核对下表公共入口。不能按裸 HEAD 取差集，也不要重新套用之前的集成补丁。

| 区域 | 本轮文件及影响 |
| --- | --- |
| 商品域 | `backend/app/ai/agents/catalog/product_enrichment/` 下的 __init__.py、extract.py、tables.py、facts.py 实现资料约束、表格解析、证据与校验。相邻 tools.py 保留 get_sku_catalog、run_agent_01 与 03 的入口。 |
| 调查和采纳 | `backend/app/ai/graphs/product_enrichment_graph.py` 负责只读调查。`backend/app/domains/catalog/product_review.py` 负责追溯和人工确认，router.py 增加两条商品接口。无 DDL、无新依赖。 |
| 公共后端 | ai/gateway.py 的 run_ai_scenario 只为 01 禁止附加范围覆盖，移除默认 SKU，改由 CatalogScope 核实归属。_record_trace 储存精简记录，list_ai_traces 遮蔽 01 历史摘要。ai/schemas.py 添加可选 product_analysis。 |
| 前端 | modules/catalog/ProductReview.tsx、product-review.css、CatalogPage.tsx。公共 lib/api.ts 只加可选字段。modules/core/AIWorkbenchPage.tsx 增加 01 商品与站点选择、跳转和筛选失效处理。无全局样式变更。 |
| 验证 | backend/tests/test_agent01_product.py、scripts/check_agent01.py、scripts/check_agent01_edge.py 及本文。 |

## 演示路径

1. 管理员打开商品中心，在 SKU-A100 所在行点「资料复核」。也可从「更多操作」进入后选 SKU，或从 Listing 详情点「用本站证据复核商品资料」。没有显式选择时需选商品。AI 工作台 → 智能助手 → 商品资料生成，独立选择授权 SKU 和站点，运行主档诊断或跳转商品复核。
2. 粘贴 `实物 10×5×2 英寸，单件包装 28×15×7 cm，外箱 24 件`。预览或调查后，产品实测为 25.4 × 12.7 × 5.08 cm。演示主档已有单件包装 32 × 18 × 8 cm，包装冲突展开显示两份依据。装箱数为 24 件的来源声明。取消勾选或取消确认不会写入。
3. 可添加第二份文字或选择 CSV、XLSX。按当前内部 SKU 匹配，核对每行状态和证据位置。名称不能替代内部编码。无 SKU 的文字只关联人工选择的变体。待核、冲突或过期项先复测。补料清单及双语询问草案仅能复制，不外发。
4. 勾选有凭证的项目，或选「人工修订」填入带单位的复核值和实测单号、凭证位置。再点「确认更新」核对前后值。变更历史保留审核人、时间、版本、追踪号、变动前后值和凭证。正式 Listing 仍须经 03 独立复核。
5. 用「03 重新诊断 Listing」核对实测依据。一个商品有多条映射时需选择店铺与 MSKU。具备采购权限的用户可转到采购页，在草稿与审批中重新评估供应商，或由 12 重新诊断补货。复核 MOQ、约定倍数、箱数、计费重量及体积。01 仅提示重算，未触发采购、调价或发布。

可复制为带表头 UTF-8 CSV 的例子如下。供应商尺寸须经实测才可写入产品实测字段。

```csv
SKU,Color,Material,Product dimensions (in),Net weight (g),Carton qty
SKU-A100,Black,Steel,10x5x2,350,24
SKU-A200,Gray,Silicone,,280,12
```

## 接口、取证与边界

- 原入口 `POST /api/ai/scenarios/product_enrichment` 保留 AIScenarioResponse，空参数返回 clarify。只传 sku_code 可诊断现有主档。store_id、warehouse_id 在顶层校验，仓库不参与商品范围扩展。extra 只接受 rules 和 sources，禁止透传用户或权限。例子如下。

```json
{"sku_code":"SKU-A100","store_id":"store-amz-us","extra":{"rules":false,"sources":[
  {"name":"实测单 R-1","kind":"measurement","text":"实物 10×5×2 英寸"},
  {"name":"包装单 P-2","kind":"packaging","text":"单件包装 28×15×7 cm，外箱 24 件"}
]}}
```

- 每次最多四份来源。kind 为 supplier、measurement 或 packaging，name 为来源名，text 与文件 Base64 的 data 二选一。可标注 valid_until，过期不采纳，未标日期时效未知。单份文字 10000 字，界面单个文件限 1 MB、300 行、48 列，合计最多 80 个匹配字段。CSV 支持 UTF-8 与 GB18030。普通 XLSX 可跨可见工作表读取共享字符串、内联字符串、数值与稀疏单元格。公式、宏、外部引用、合并或隐藏区域等需另存静态表。图片、旧 XLS、扫描件请人工录入。未接 OCR 或公共知识库。
- 字段词典与有明确标签的中英文短句支持材质、三类尺寸、重量、数量等。支持长宽高组合或逐列标单位。统一用 Decimal 换算，半入到小数点后四位，英寸按 2.54 cm，磅按 453.59237 g。主档 product_cm 是产品实测，box_cm 是单件包装，weight_g 是单件毛重，net_weight_g 是净重。外箱独立核对。毛重低于净重或整箱重量低于单件重量乘件数时提示冲突。边长提示需核实折叠和包装方式，不以体积证明装得下。
- 报关、产地、认证、申报价值及站点信息只核对证据，不生成申报或合规结论。独立申报币种无字段，显示待核。外箱参数会影响 12 的约定缺省值，所以装箱数、外箱、MOQ 和订货倍数均只读。授权时单列已选报价 MOQ 与默认供方真实约定，未将默认倍数冒充约定。成本受限不算缺失。
- LangGraph 最多两轮模型选择，限定 weigh、dimensions、documents 三个本地只读校验，每项最多一次。模型只见标准 SKU 标识、字段状态、编号和先前步骤。校验工具、引用、缺口类型、解释及优先级，禁止模型给数值。剩余检查由代码执行。每次请求超时最多 12 秒，超出总规划预算或回复无效时转规则。服务端复查范围与内容指纹。规则预览和模型降级可从步骤与限制区分。
- `GET /api/catalog/skus/{sku_id}/product-reviews` 为可见历史。POST 同路径，示例为 `{"trace_id":"tr-来自本人分析","fields":["material"],"confirmed":true}`。人工复测可增加 `"manual":{"net_weight_g":{"value":"350 g","proof":"实测单 R-5"}}`，同时在 fields 中选中 net_weight_g。确认沿用主档编辑权限，无新增自动审批。仅允许 material、product_cm、box_cm、net_weight_g、weight_g。已有产品实测需走原实测入口更正。主档、所选 Listing、可见供方条件、权限或业务日期变化须重查，分析最多保留 24 小时采纳资格。按主档锁和原 specs_json 条件更新，幂等键绑定本人追踪号。只合并所选字段，保留嵌套属性。版本由同事务审计记录提供，未提供一键回滚。原始文件不落库，分析保留采纳所需摘录和摘要指纹。人工凭证真实性仍须业务人员核实。

## 验证记录

- 专项先跑原商品域、03、PM 与新增用例。首轮 61 项全过。扩展时发现稀疏表格空列被误拒，修正为无表头却有值时拦截，64 项复测全过。后补申报零值和缺币种测试。首次全量 834 通过、21 项按配置跳过。最终专用 MySQL 全量 859 项，838 通过、21 项按配置跳过、0 失败，含会话锁排队共 894.09 秒。新增 28 项全过。见 full-final.log。跳过项为真实 Qwen 连接及 12 场景、02 和 05 在线专项、08 三项在线样例、两项 Milvus 评测和 Copilot 配对测试。本轮单独实测 01、03 的真实模型，未将其计入 pytest 通过数。
- 另用 XlsxWriter 在临时环境生成双表样本 supplier-demo.xlsx，未增加项目依赖。经 5201 代理，A100 从一号供方 D2 读取 330 g，A200 从二号供方 B2 至 D2 读取三维标称值，E2 的 290 g 与主档 310 g 冲突，候选留空。见 book.log。Edge 再次上传同一工作簿，追踪号 tr-ac54f5a00136，从复核弹窗跳转 12 后 A200 仍被选中，在草稿与审批中看到了 02 入口。没有触发拟单或自动评估。见 cross.log、xlsx-1440.png 与 procurement-1440.png。
- 真实模型使用本机已配置的 Qwen，详见 live-final.log。带实测的样例 `tr-2bbcdc0edb28` 用时 2243 ms，只有外箱和诱导补造文本的 `tr-233f19454825` 用时 1797 ms。均为 qwen3.8-flash，两轮模型选择且引用可回查。缺少来源时产品实测、HS、认证和申报金额均未生成。中途一次模型规划未通过校验，已按规则降级，去掉固定输出例子后复测通过。模拟异常包括超时、非法工具、重复工具、伪造引用与调查中资料变化。
- links.log 记录独立 SQLite 联调。01 `tr-61666f345e06` 调查前后 53 张业务表逐行相同。人工只确认实测，重复请求返回同一版本。03 `tr-53ec4fecec0a` 使用 qwen4-max，读到产品 10.00 × 5.00 × 2.00 in，包装仍为 32.00 × 18.00 × 8.00 cm。仅 skus 发生变化。
- TypeScript 与 Vite 构建通过，见 build-final.log。Edge 1440 和 390 宽各验证 5 条追踪，6 次真实 Qwen、4 次主动规则预览。全部从 8101 与隔离 SQLite 回查，包含切换 SKU 后晚到响应、取消及确认、CSV 预览、错误恢复、受限岗位、选站、详情、工作台回跳与 03 入口。未发现页面、控制台、网络错误和横向溢出。见 edge-final.log 及同目录 sources、evidence、history、listing、workbench、restricted 各两张截图，文件名以 -1440.png 或 -390.png 结尾。

## 复现

使用已获授权的独立进程环境变量。pytest 需专用 TEST_DATABASE_URL 和项目会话锁，真实模型需项目 Qwen 设置，不在副本复制真实 .env。后端测试命令如下。

```powershell
Set-Location backend
$env:PYTHONUTF8='1'
$env:AI_RATE_LIMIT_PER_MINUTE='600'
$env:DASHSCOPE_API_KEY=' '
uv run --extra dev --extra milvus pytest -v tests/test_agent01_product.py tests/test_wave2_catalog.py tests/test_agent03_listing.py tests/test_pm_role_and_coordination.py
uv run --extra dev --extra milvus pytest -v
```

在另一进程为演示准备全新的 SQLite 空库。使用本机已授权的 Qwen 配置。关闭生命周期以隔离巡检，显式初始化，仅在首次建库运行 seed_demo_data。

```powershell
Set-Location backend
$env:APP_ENV='demo'
$env:DATABASE_TARGET='configured'
$env:DATABASE_URL='sqlite:///'+(Join-Path (Resolve-Path ../..).Path 'agent01-qa/qa.db').Replace('\','/')
$env:REDIS_URL=''
$env:BRIEF_USER=''
$env:RAG_BACKEND='local'
uv run --extra dev --extra milvus python -c "from app.core.database import init_db, SessionLocal, engine; from app.seed import seed_demo_data; from app.models.entities import SKU; assert engine.dialect.name=='sqlite'; init_db(); db=SessionLocal(); db.get(SKU,'sku-a100') or seed_demo_data(db); db.close()"
uv run --extra dev --extra milvus uvicorn app.main:app --host 127.0.0.1 --port 8101 --lifespan off
```

前端在 frontend 运行以下命令。浏览器脚本需要本机 Edge 与 Python Playwright。脚本会在独立库中确认 A200、A500 的测试净重，写前核对代理追踪号。请仅指向上述一次性环境。

```powershell
pnpm.cmd install --frozen-lockfile
pnpm.cmd run build
$env:VITE_API_TARGET='http://127.0.0.1:8101'
$env:VITE_PORT='5201'
pnpm.cmd run dev
```

最后在副本根目录另开进程执行 `python scripts/check_agent01.py` 和 `python scripts/check_agent01_edge.py --disposable-sqlite`。只跑第一条可只读验证两类真实模型样例。
