# Agent 10 上下文与结构化证据交接

2026-12-21 · 窗口 B · 基线 `work/liupeiyang` / `551e814`

**第四轮 B 侧修复已交付，待 A 最终集成。** 第 1 至 6 节是此前交接记录，第三轮实测已发现其中部分预期未达成。最新变更、实测编号与待验证项见第 7 节。

| 文件 | 责任 |
|---|---|
| [context_builder.py](../backend/app/ai/copilot/context_builder.py) | 组装首次规划输入，解析单商品库存追问的候选引用 |
| [observations.py](../backend/app/ai/copilot/observations.py) | 将本轮已授权结果投影成带编号的展示事实 |
| [copilot_graph.py](../backend/app/ai/graphs/copilot_graph.py) | 将覆盖窗口传给库存工具，传递主指标，组装请求级库存行并保留库存池 |
| [operations.py](../backend/app/ai/copilot/operations.py) | 待检查询在权限、条件、行数过滤后保留结构化事实，支持次品和预留的组合追问 |
| [schemas.py](../backend/app/ai/schemas.py) | 增加四值枚举和可选的 `CopilotStock.active_metric`。原字段无法表明上轮主指标 |
| [facts.py](../backend/app/ai/copilot/facts.py) | 让展示标题和明细按结构化指标排序，记录本次关注项，区分缺销量与国内仓不适用 |
| [test_agent10_context_builder.py](../backend/tests/test_agent10_context_builder.py) | 历史、记忆、提议、条件隔离、追问和范围失效 |
| [test_agent10_observations.py](../backend/tests/test_agent10_observations.py) | 数值、编号、来源优先级、敏感信息与条件边界 |

## 1. 窗口 A 二轮接线

### 1.1 本次问题与改动

- 单品追问原先只解析三个对象。即使 A 将第二问改写成“够卖几天”，第三问“换英国呢”仍没有指标词。现在由服务端解析主指标，库存图按枚举生成首要回答。旧库存数量、金额、计算值、回答正文都不作为下轮参数。
- 原 `get_sku_inventory` 支持 7、14、30 天，但普通图执行时没有传入已选窗口。现仅在明确的覆盖查询中传 `sales_window_days`。不从“低于 7 天”的阈值或销量分支中抽取覆盖窗口。保留原取整逻辑。
- 真实余额行一直包含 `stock_pool`，图组装 `stock_levels` 时丢了这个字段。待检工具只交付链接和文字证据。两条路径现在共用 `observations.stock_level`，按已授权行投影，无需补查或重新解析回答。

### 1.2 接线位置与示例

在 [orchestrator.py](../backend/app/ai/copilot/orchestrator.py) 的 `_execute_stock_context` 中把旧调用替换为 `resolve_stock_request`。每次只调一个入口，沿用 `load_turns()` 的同一份结果。保留 `not_applicable`、`ambiguous` 和 `_validate_stock_bindings` 的处理。下例两段分别位于候选解析处和原有业务校验通过之后。

```python
from .context_builder import build_planner_payload, resolve_stock_request

candidate = resolve_stock_request(question=q, params=params, turns=turns)
# 先沿用 status 分流和权限检查。只有 resolved 才能进入 _validate_stock_bindings。
```

```python
# 已通过原有业务校验，并已取得 sku_code、store_id、warehouse_id、warehouse_code。
stock_args = {
    k: v for k, v in params.items()
    if k not in {"question", "sku_code", "store_id", "warehouse_id", "active_metric",
                 "_stock_metric", "sales_window_days"}
}
stock_args["sku_code"] = sku_code
if store_id:
    stock_args["store_id"] = store_id
if warehouse_id:
    stock_args["warehouse_id"] = warehouse_id
stock_args["_stock_metric"] = candidate["active_metric"]
if candidate["sales_window_days"] is not None:
    stock_args["sales_window_days"] = candidate["sales_window_days"]
stock_args["question"] = _stock_context_question(q, sku_code, store_id, warehouse_code)
result = execute(db, user, stock_args, ("stock", None))
```

示例保持现有 `_stock_context_question` 签名。可将其改成只按已验证的站点、SKU、仓码和“分仓库存”生成路由文本。若需要带指标的文字，用 `candidate["active_metric"]` 映射。不能再根据“换英国呢”自行重选指标，也不要把销量窗口拼成另一个销量任务。

**关键约束**　传入 `_stock_metric` 的值必须是解析器返回的 Python `StockMetric` 枚举实例。不要先调用 `str()`、取 `.value` 或经过 JSON 往返。只有选中 `stock`、明确了 SKU 且拿到该枚举的进程内调用，图才会跳过再次加载旧短期筛选，防止重新带入旧仓。请求体中的普通字符串不能触发此路径。网关的用户身份、RBAC、SKU 与 Listing、仓店服务关系校验不变。当前使用的历史追加仍由原短期记忆模块完成。

在 `_clarify_stock_context` 增加两个缺项的文案。遇到 `active_metric` 时，请用户说明要查可用库存、覆盖天数、在途数量还是平均库龄。遇到 `sales_window_days` 时，请用户统一页面与问题中的销量窗口，支持 7、14、30 天。先处理明确的越权，再处理歧义。两者都不得回退到旧单品或未限定范围的查询。

### 1.3 第一轮已接通的路径

以下位置保留现有行为。上下文解析器和投影函数不读写 Redis 或数据库，不消费提议，不调用模型或业务工具，也不导入调度器。

```python
from .context_builder import build_planner_payload, resolve_stock_request
from .observations import project_observations
```

| 位置 | 接入动作 |
|---|---|
| `_dispatch` 入口及 `_confirm` | 保留显式 SQL、请求状态检查、原有唯一一次 `offers.take` 和确认流程。保留菜单、取消、社交序号、记忆管理、手册、写入拦截与授权拒绝的优先级。确认失败或过期不能降级成业务读取 |
| `_dispatch` 的原单品库存直达与 `stock_followup.answer` 附近 | 对命中原 Redis 单品直达的追问，在原先提前返回前校验新候选，避免短路绕开歧义检查。商品清单、复数、排名和分组问题优先走原专用路径。没有条件规则、非写入且属于原库存追问链路时再用下述单品候选。保留原场景开关与显式身份检查 |
| `_dispatch` 中首次 `_ask` 之前 | 保留 `build_planner_payload`、`long_term.load` 及本地直接回忆的调用条件。后续的 `ready`、`plan`、`uncovered`、`validation_error`、时限、预算和观察追加仍由 A 管理 |
| 普通循环、Harness 的种子结果与任务结果 | 继续调用 `project_observations`。拒绝、授权变化与失败先按原流程处理，空投影不能解释成业务无数据 |

同一请求由 A 懒加载并复用 `turns`。可用 `None` 表示尚未加载，空列表表示已经读取且没有可用历史。不要在候选解析、构造 payload、转计划或对照旧路径时再取一次提议。不要通过重入 `_dispatch` 来执行已确认的读取。

```python
if turns is None:
    turns = chat_history.recent_context(db, user, params.get("session_id"))

# 仅在需要首次规划时构造。直接查询无需新增一次模型调用。
payload = build_planner_payload(
    question=q, turns=turns, recall=recall, rule=rule,
    acknowledgement=acknowledgement, social_index=social_index,
)
```

## 2. 首次规划输入

```python
def build_planner_payload(*, question, turns, recall=None, rule=None,
                          acknowledgement=False, social_index=False) -> dict: ...
```

- `question` 为当前请求经入口处理的原文。保留字面内容用于任务原文校验。用户给定的数字、假设和身份自述只属于问题，不产生库存事实或权限。
- `turns` 必须是 [chat_history.recent_context](../backend/app/ai/chat_history.py) 返回的同一会话、同一员工、同一岗位及同一授权指纹的记录，最新在前。每条含 `question`、`result: AIScenarioResponse`、`ms`，可有 `stamp/store_id/warehouse_id`。该接口不接收真实用户对象，无法独自鉴别任意外部拼装的历史。不得传浏览器消息、全量聊天记录或 Redis 原始行。
- `recall` 只在原先允许回忆的闲聊路径传入 [long_term.Recall](../backend/app/ai/copilot/long_term.py)。保留活动记录、遗忘时间边界、称呼和记忆控制消息过滤。用 `related(question, exclude=...)` 进行原有相关性选择，去重当前窗口中未被遗忘边界截断的追踪号。按话题遗忘仍由原模块过滤，其他有效旧话题可继续使用。
- `acknowledgement`、`social_index` 沿用 A 的判断。命中时不选取跨会话记忆，默认参数下也会匹配原有确认和社交序号模式。历史不包含 `follow_up_questions`、提议令牌、模型审计、授权范围或历史业务回答。一次性确认仍完全由 [offers.py](../backend/app/ai/copilot/offers.py) 和 A 处理。
- `rule` 是 [conditions.parse_rule](../backend/app/ai/copilot/conditions.py) 返回的 `Rule`。有规则时不引入闲聊记忆，只复制 `scope/text/yes/no`，其中 `text` 对外键为 `condition`。表达式求值、任务来源及分支调度保留在服务端。

每次生成新容器。历史最多取最近 6 轮，按旧到新输出。过滤失败、拒绝、脱敏、受限检索与敏感历史。每条保留 `question` 前 240 字、`route`、`reply` 和最多 5 个合法的 `tool:` 节点名。只有合格的闲聊回复去掉开头的演示前缀并保留前 260 字，其余回复为空串。可选 `memories` 至多 5 条，沿用相关性结果的逆序，每条仅有 `date`、`user` 前 280 字和 `assistant` 前 180 字。没有相关内容时省略该键。

示例为无历史时的首次输入。7 天只用于条件，14 天只属于销量分支。初始观察永远为空。

```json
{
  "question": "查 SKU-A100 美西仓库存，如果可售覆盖不足 7 天就测算补货，否则查近 14 天销量。",
  "history": [],
  "observations": [],
  "inventory_rule": {
    "scope": "查 SKU-A100 美西仓库存",
    "condition": "可售覆盖不足 7 天",
    "yes": "测算补货",
    "no": "查近 14 天销量"
  }
}
```

## 3. 单商品库存追问

```python
def resolve_stock_request(*, question, params, turns) -> dict: ...
def resolve_stock_context(*, question, params, turns) -> dict: ...
```

新接口 `resolve_stock_request` 只在 `resolved` 时增加五个顶层键。旧接口 `resolve_stock_context` 仍只返回 `status/bindings/sources/missing`，原签名和对象键集合不变。两者使用相同的冲突检测。`build_planner_payload` 与 `project_observations` 的签名不变。

`params` 传本轮原始筛选，含可选的 `sku_code/store_id/warehouse_id/sales_window_days`。若调用方提供明确锁定的 `active_metric`，只接受下列枚举值。没有新增必填请求参数，现有页面不传指标也可使用。不要预先合并 Redis 旧值或模型参数。`turns` 仍须符合第 2 节的授权边界。函数不修改输入，匹配不超过 120 字的单项库存追问和明确的范围变更。普通首问、题设试算、方法咨询、跨轮条件计划和显式 SQL 保留原有专用路径。

| 新增键 | 值与来源 |
|---|---|
| `active_metric` | `StockMetric` 字符串枚举。可用库存 `available`、库存覆盖天数 `coverage_days`、在途数量 `inbound`、平均库龄 `average_age` |
| `metric_source` | 当前明确表述 `question` 优先于历史。与页面锁定值冲突则澄清。当前未指定时依次取 `page`、`previous_turn` |
| `sales_window_days` | 仅覆盖查询使用的销量窗口，允许 7、14、30。未指定且无可靠历史时返回 `None`，由工具使用原默认值。其他指标不继承销量窗口 |
| `window_source` | `question/page/previous_turn` 或 `None`。用户当前明确窗口可以替换历史，不能静默覆盖页面锁定值。历史只使用库存记录的实际 `stock.window`，不读取对话数字作为实测窗口 |
| `invalidated` | 已失效的旧字段名列表，不带旧值。可含 `sku_code/store_id/warehouse_id/active_metric/sales_window_days`。例如切换商品后保留唯一适用的指标，丢弃历史窗口，当前重新指定的窗口仍有效 |

| status | 含义与 A 的操作 |
|---|---|
| `resolved` | 有可核验候选。仅非空绑定进入 `bindings`，对应的 `sources` 只可能是 `question/page/previous_turn`，`missing` 为空。完成下列业务校验后才能读取 |
| `ambiguous` | 两个字典均为空。`missing` 列出 `sku_code/store_id/warehouse_id/active_metric/sales_window_days` 中的缺项或冲突，或用 `task` 表示上一轮涉及多个任务。不能回退到旧单品、首行或全量查询 |
| `not_applicable` | 两个空字典和空列表。继续原路由，不用此结果补任何条件 |

例一，旧接口的返回示例。最近有效结果只有 `SKU-A100` 和仓码 `FBA-US-ONT8`，没有指定店铺。用户问“它还够卖几天？”时返回下列候选。

```json
{
  "status": "resolved",
  "bindings": {"sku_code": "SKU-A100", "warehouse_id": "wh-fba-us"},
  "sources": {"sku_code": "previous_turn", "warehouse_id": "previous_turn"},
  "missing": []
}
```

例二，新接口的 JSON 展示示例。A300 上轮按美国站美西仓和 14 天销量问覆盖天数，本轮问“换英国呢？”，页面没有锁定旧店仓。不从店铺倒推仓库主键。

```json
{
  "status": "resolved",
  "bindings": {"sku_code": "SKU-A300", "store_id": "store-amz-uk"},
  "sources": {"sku_code": "previous_turn", "store_id": "question"},
  "active_metric": "coverage_days",
  "metric_source": "previous_turn",
  "sales_window_days": 14,
  "window_source": "previous_turn",
  "invalidated": ["store_id", "warehouse_id"],
  "missing": []
}
```

**继承与失效**

1. 本轮文本和页面选择一致时标为 `question`，冲突则澄清。页面换了商品不继承原商品的店仓。明确仅换 SKU 时可保留上一单品的唯一店仓，仍需核对新商品的适用范围。换店或从未指定店铺改成指定店铺时丢弃历史仓库。当前明确的仓库与已知 FBA 结算店铺冲突时澄清。
2. 只看最近有效业务主题。可越过普通闲聊和执行记录，遇拒绝、脱敏、失败、未澄清或待选提议停止。使用 [product_context.latest](../backend/app/ai/copilot/product_context.py) 的授权业务链接或统计维度。不会从摘要、标题、提议文案或过去的商品名称猜 SKU。多任务、无唯一商品、部分或受限清单中的裸指代、未能确认的多仓、待办跳转和晨报附属链接都不自动沿用。
3. 沿用现有 `sku_codes/requested_stores/warehouse_ids`。历史仓码仅接受已识别的 FBA 美英仓码和别名、`SZ-CN`。未知仓码需澄清。库存链接缺仓码且没有明确历史页面仓库时，不用上轮问题中的地名扩大查询。不会返回库存量、覆盖天数实测值、金额、权限或用户身份。
4. 原有记录只保存了可用、在途、覆盖等并列数值。新增可选的 `CopilotStock.active_metric`，随授权展示记录序列化，可被现有客户端忽略。旧记录缺该字段仍能读取。仅当上轮结果为已完成且具有明确的库存业务链接时，才能依据上轮用户原问中的单一明确指标补充旧记录。纯换站短句、多个指标冲突、无法匹配的旧记录须澄清，不能靠回答、轨迹文案或“哪个数字非空”推断。
5. 同商品换站可继承覆盖窗口，需按新站实际销售和仓库重算。历史存在互相冲突、不支持的窗口，或旧原问指定了 14 天而展示记录实际只有 7 天时，没有本轮明确选择就要澄清。国内中转仓不作为可售窗口来源。题设、假设、过期提议不能提供业务引用。若将来要为没有库存链接的特殊读取恢复主指标，需另行由服务端在同会话授权快照中提供已解析的指标、实际窗口和对象引用。本轮不扩展 Redis 或数据库结构。

**A 的执行前检查**

- 本轮原话和候选 SKU 都要经原 `permission_error` 与库存模块检查。分别执行 `user.require_store_access`、`user.require_warehouse_access` 等适用检查。复用 [operations.Query.validate](../backend/app/ai/copilot/operations.py) 中的商品与店铺校验口径，核对 SKU 存在、`CatalogScope.require_sku`、目标店的 Listing 以及 [markets.serves](../backend/app/domains/procurement/markets.py) 对仓库服务范围的判断。只校验 SKU 在某个授权店铺可见，不能证明它在新站点有刊登。
- 换站后若目标 SKU 不在该店、目标仓不唯一或无法核实，应明确拒绝或澄清。不要回填美西仓，不要把零行解释为零库存。已有页面明确锁定的条件不能静默清空。构造新的读取参数，校验通过后再合并候选，避免 [demo.resolve](../backend/app/ai/copilot/demo.py) 或旧短期状态二次带入失效店仓。换站短句需保留库存意图，按原 `execute` 和授权工具路径重新取数。
- 当前函数不判定新站点的可售覆盖、商品可见性或审批权限。禁止把 `bindings` 直接当成已授权工具实参，也不要把身份、授权指纹或连接对象交给规划模型。授权变化仍须依照原逻辑中止。只读补货测算不能创建采购草稿。

## 4. 本轮证据投影

```python
def project_observations(result, index: int) -> dict[str, str]: ...
```

传入本轮已授权的 [AIScenarioResponse](../backend/app/ai/schemas.py)，保留原始对象。普通循环使用 `project_observations(result, len(results))`。单次结果转计划时用 `project_observations(previous, 1)` 恢复编号，不重复执行或重复追加首项。计划循环使用原任务 ID `i`，即使执行顺序与任务编号不同。

```python
observed = project_observations(result, i)
facts.update(observed)
payload["observations"].append(
    {"id": i, "route": result.route, "status": step.status, "facts": observed}
)
# 普通循环沿用 {"part": i, "route": ..., "status": ..., "facts": observed}
```

键为 `索引.序号`，序号从 1 开始。值是字符串。按原先顺序保留最多 12 个非空且不超过 220 字的合格行。示例如下。

```json
{"4.1": "SKU-A100 · FBA-US-ONT8，可用库存 0 件，在途 0 件，现货覆盖未知，数据截至 2026-12-11"}
```

| 库存来源，按优先级排列 | 投影白名单与缺值处理 |
|---|---|
| `stock_levels` | 库存图和待检工具共用行白名单，见下文。投影只取业务编码、可展示测量值、库存池适用性、日期和固定来源文字。原始日销、权限、成本和内部主键不进入投影 |
| `record_list.items[].stock` | 仅使用 `inventory/balances` 业务链接中能确认为 SKU 的 `ref_id`、公开仓码与 `CopilotStock.available/inbound/cover/age/local`。不读标题、详情、风险文案、展望或待办链接 |
| `EvidenceItem` | 只接受 `domain_tool/get_sku_inventory` 的完整指标键 `SKU编码@仓码 指标`。可用库存、在途数量必须为件，现货覆盖、覆盖天数必须为天。数值和单位都通过才逐条展示，不解析计算说明 |

同一读取只使用一个优先级，不从其他来源补齐空值。按原行保留商品与仓库配对，不相加，不拼接不同店仓的数字。数量和覆盖的缺失、布尔值、非有限值或混入文案的值标未知，零值照实显示。库龄没提供时省略。缺少有效商品或仓码则跳过该行。已识别的库存结果无可用结构时返回 `{}`，不退回摘要。

**真实上游数据契约**

- `observations.stock_level(row, *, inspection=False)` 从 `get_sku_inventory` 的已授权行复制 `sku_code/warehouse_code/stock_pool/available/cover_days/inbound/on_hand/reserved/damaged/inspection_hold/avg_age_days/daily_sales_7d`，只增加固定的 `source`。时间取响应 `data_as_of`，数量用件，覆盖与库龄用天。分仓查询来源为 `get_sku_inventory`，待检查询为 `inventory_balances`。工具层继续按店铺、仓库和 SKU 限定数据，不将内部店铺 ID 写进规划器字符串。
- 分仓库存图在授权和筛选结束后装配。国内 `A_LOCAL` 显示“现货覆盖不适用”，海外 `B_FBA` 的覆盖缺值显示“未知”，覆盖为零仍显示零天。实际 FBA 可售量不使用国内中转量。
- `inspection` 只为实际交付的记录构造请求级证据，沿用 20 条业务记录限制，投影仍为 12 行、每行最多 220 字。先展示待检、次品和预留，再展示可用、在途、日期和来源。组合追问“哪些还有次品和预留”复用已按当前授权过滤的上一轮待检筛选，经 `Query.validate` 重新检查并读取，按同一行同时大于零判断。缺数量不能按零匹配。保留原链接及展示格式，无需从 `detail`、`summary` 或 `inventory_balances` 的字符串证据反推数字。
- `AIScenarioResponse.stock_levels` 继续使用 `exclude=True`。公开响应、嵌套结果和历史 JSON 不包含该列表。历史中的安全展示字段和 `active_metric` 可用于衔接，不提供本轮数值。投影只能在当前请求持有原响应时生成，不能指望反序列化后的待检旧记录重建内部证据。

非库存路径保留安全的展示摘要行和 SQL 前 5 行的列名与值。过滤敏感文本、原始 SQL、控制字段、追踪信息，不序列化 `sql_result.sql/details`、原始检索文档或对话内容。联合检索、知识库、包含 RAG 文档的结果以及失败、拒绝、脱敏结果均不投影，包含受限子结果的组合也整体阻断。闲聊、执行历史、澄清和题设推演不能作为本轮业务事实。库存高亮现在可能与答案原文措辞不同，编号只供选择和展示。

**条件引擎继续使用 `plan.outputs[t.gate].stock_levels`。** 不从投影字符串、摘要或高亮反算。该字段在序列化时排除，历史不能提供本轮条件数值。比较沿用传入值。若上游已将 6.99 天取整到 7.0 天，当前比较按 7.0 处理。原值与展示值的业务口径仍待确认，B 未改计算或比较规则。

## 5. 验证状态与收口

- 本轮静态核对了接口签名、历史序列化、两处上游组装、授权路径、调用位置与差异。两个测试文件共 43 个测试函数，本轮增加 16 个，含参数化场景。未执行测试、构建、模型调用、接口、数据库操作、服务或浏览器验收。
- 已编写 A300 库存到覆盖再换英国、A100 在途换 A200、平均库龄换站、深圳中转仓、不足数据、待检后筛选次品和预留、多商品多仓多任务、不同账号岗位授权、假设转实查、改写摘要以及窗口冲突等回归。新增图测试使用项目测试库夹具，走 `copilot_graph._execute` 与已注册库存工具。英国正例在余额层用 `balance_row` 构造独立的 24 件、日销 2 件样例，预期 12.0 天。未把该值写入种子或实际库存。
- A300 的种子只有英美刊登及美西仓余额，另有英国无记录用例。A100 未在英国刊登，平均库龄例只验证候选继承，A 必须保留无刊登澄清。若新站存在多个可能的履约仓且目标无法唯一定位，需 A 在服务端进一步澄清，不能拿首仓代替用户选择。
- A 已在第二轮收口时接入 `resolve_stock_request`，见 [Harness 交接第 7 节](./Agent10-Harness交接.md)。B 的图测试不覆盖完整调度入口或并发确认。
- 获得明确测试授权后由 A 统一验收。先核对新增用例和原有调度、库存口语、条件及提议回归。再验证三轮追问、英国无刊登、权限变化、并发确认最多一次、失效提议无查询，以及普通 SQL、RAG、闲聊和商品清单不被截获。
- 主场景需核实库存只读一次，覆盖小于、等于、大于 7 天及缺失时的分支，销量窗口只影响对应分支。比较改写回答前后的事实、分支、模型和工具次数、耗时及回退原因。当前没有端到端结果或性能结论。

## 6. V3.0 第三轮修复与集成契约

2026-12-21 · `work/liupeiyang` · 基线 `551e814` 加双窗口未提交修改。已核对二次审查第 1、4、5、6 项和 A 的第三轮实现。B 没有修改 `orchestrator.py`、`task_plan.py`、`copilot_graph.py` 或运行框架。

### 6.1 时间范围独立解析

原实现先删掉窗口词，再要求余下内容整句匹配。“算”“预计”等修饰语会让匹配失败，已提取的窗口随之丢失。现在先统一全半角、空格、中文天数和周数，按库存作用域识别销量依据。单品指代识别与统计窗口校验分开处理。

```python
from app.ai.copilot.context_builder import parse_stock_window, stock_read_goal

def parse_stock_window(question, selected_days=None) -> dict: ...
def stock_read_goal(question, selected_days=None): ...  # (StockMetric | None, int | None)
```

`question` 优先传用户原始库存子句或 `Rule.scope`，勿传模型改写后的短标题。`selected_days` 只传当前页面明确选择的天数，未选传 `None`。解析器也可处理带“如果…就…否则…”的完整问句。条件比较仍由 `Rule` 解析。分支销量与采购目标各自从分支原文绑定。

| `parse_stock_window` 的 status | `sales_window_days` 与 `window_source` | 处理要求 |
|---|---|---|
| `resolved` | 7、14、30 之一，来源 `question` 或 `page` | 传入库存读取。当前明确值可以替换历史，问题与页面不一致时不能覆盖页面 |
| `unspecified` | 两者均为 `None` | 确认为覆盖问题，未指定天数。单品追问可用有效历史，独立新问题允许工具默认值 |
| `ambiguous` | 两者均为 `None` | 例如 21 天、无法确定的时长、多个窗口或页面冲突。必须澄清，禁止按默认 7 天执行 |
| `not_applicable` | 两者均为 `None` | 未识别为库存覆盖目标。保留原业务路由，不把独立销量、阈值或补货目标改为覆盖窗口 |

`stock_read_goal` 保留二元组返回格式，明确无法使用的覆盖窗口抛出 `ValueError`。单品解析由 `resolve_stock_request` 返回 `ambiguous` 和相应的 `missing`。若窗口已知而剩余文字不支持安全绑定，不得忽略文字继续沿用旧对象。原 `resolve_stock_context` 仍只返回四键。`build_planner_payload`、`project_observations`、`stock_level` 均保留原调用签名。

### 6.2 当前条件与历史隔离

- 当前 SKU 和指标已明确时，独立核对本轮问题和页面，旧多任务、旧商品清单、旧站仓不会阻断新问题，也不会自动补入未指定的旧过滤项。明确换 SKU 时仅保留可确认的关注指标，旧商品的店仓和历史窗口失效。当前明确选择的店仓仍须验权。本文第 3 节关于换 SKU 保留旧店仓的说明已由此规则替代。
- 仅换站时可以继续同款的有效指标和覆盖窗口，失效的店仓不得带入。多任务后问“那英国呢”返回 `missing=["task"]`，多款后问“它呢”返回 `missing=["sku_code"]`。缺少有效引用时不寻找更旧的同名对象。
- `CopilotStock.window` 是读取时的实际展示口径。新增可选字段 `CopilotStock.window_source`，兼容没有该键的旧 JSON。来源有 `question`、`page`、`previous_turn`、`default`、`unknown`。失效项在候选 `invalidated` 中列出，冲突项在 `missing` 中列出。
- 只从有效覆盖查询中继承窗口。可用、在途、库龄记录里的 7 天不作为下一轮用户选择。覆盖请求没有任何有效指定时，返回 `sales_window_days=None, window_source="default"`。旧展示记录单独出现 7 天，缺少明确来源和原问依据时也按默认处理。原问明确 7 天或存在可信来源时才能按历史选择继续。历史实测窗口与明确原问矛盾时需澄清，当前重新明确选择可解除冲突。国内中转仓不提供覆盖窗口。

### 6.3 A 需完成的透传

1. [task_plan.py](../backend/app/ai/copilot/task_plan.py) 的 `Plan._bind_stock_parameters` 已有按工具分开的绑定。请在重写 `question` 前对完整 `stock_clause` 调用 `parse_stock_window`，门控用 `self.condition.scope`。优先验证完整子句，即使短引文只包含“库存”也不能丢掉窗口。若引文与原文时间冲突，要求重新规划或澄清。在 [runtime/goals.py](../backend/app/ai/runtime/goals.py) 核对库存目标时沿用同一口径，避免“过去两周”在计划校验和执行间发生差异。仅有阈值的库存条件仍走原有门控逻辑。

```python
basis = parse_stock_window(stock_clause, self.params.get("sales_window_days"))
if basis["status"] == "ambiguous":
    raise ValueError("请明确库存覆盖使用的销量窗口，支持 7、14 或 30 天。")
if basis["status"] == "resolved":
    args["_stock_metric"] = StockMetric.COVERAGE_DAYS
    args["sales_window_days"] = basis["sales_window_days"]
    args["_stock_window_source"] = basis["window_source"]
```

2. [orchestrator.py](../backend/app/ai/copilot/orchestrator.py) 的 `_execute_stock_context` 已传递枚举和非空窗口。请在复制请求参数时同时清除外来 `_stock_window_source`，通过业务校验后从候选复制 `stock_args["_stock_window_source"] = candidate["window_source"]`。计划路径也需清理外来来源字段。只传服务端值，不将模型或浏览器声明用作来源。不要增加 Redis、历史或提议读取。
3. [copilot_graph.py](../backend/app/ai/graphs/copilot_graph.py) 的 `CopilotState` 增加可选 `stock_window_source: str | None`。在 `_execute` 通过现有进程内 `StockMetric` 检查后，将上述受信来源映射至图状态。直达路径在 `classify_intent` 使用原始 `state["question"]` 与原始页面值取得来源，保留既有 `stock_read_goal` 异常澄清。不要在 `ambiguous` 时进入兜底。现有 `run_erp_tools` 已能传递有效的 `sales_window_days`。来源只用于展示和历史，不是库存工具实参。
4. [facts.py](../backend/app/ai/copilot/facts.py) 的 `bounded_summary` 已消费 `stock_window_source`。上游尚未透传时，明确天数但缺少来源会标为 `unknown`。目前旧记录能凭数值区分 14 和 30 天，但若页面主动选 7 天且原问没写天数，只有 A 接通来源后才能与系统默认可靠区分。旧数据不回填。

**预期断言**　“查 A100 美西仓按近 14 天销量计算的库存覆盖，如果不足 7 天就测算补货，否则查近 30 天销量”应得到库存窗口 14、条件阈值 7、否则分支销量窗口 30。用 10 件可售、14 天销量 28 件和 7 天销量 7 件构造对照，应取 5 天覆盖并命中补货测算，库存只读一次。若条件不成立，销量单独取 30 天。21 天、页面与用户冲突、无法可靠确定的窗口都应在库存读取前停止。

### 6.4 待检结果集

原逻辑只保留 SKU、店铺和仓库筛选，未保留实际命中的配对。现在 [intent.py](../backend/app/ai/copilot/intent.py) 在原有短期 `demo_scope` 内记录 `inspection_pairs`，以 `[[sku_code, warehouse_code], ...]` 表示完整的已展示结果。店铺仍由同次 `filters.store_id` 限定。独立查询另存 `inspection_rule`，仅含字段名、是否筛零、是否用“或”。不额外保存余额、客户或订单信息，不新建存储。

- **固定结果集**　“哪些商品还有次品和预留”“其中哪些还有次品和预留”“刚才这些商品里哪些有次品”等沿用上轮完整配对。[stock_followup.py](../backend/app/ai/copilot/stock_followup.py) 将待检追问交回专用读取，避免通用清单路径只识别其中一个条件。其他商品清单仍使用原逻辑。
- **重新执行谓词**　“重新按上次待检条件查一遍”复用此前独立查询的结构化条件及范围，允许新符合条件的商品进入。连续缩小的嵌套筛选没有可独立重放的完整谓词，需明确重述条件。“重新查全部商品的预留库存”按本轮页面和当前权限重新查询，不沿用旧配对。
- **重新授权**　[product_context.py](../backend/app/ai/copilot/product_context.py) 将仓码还原成当前仓库，按店仓分组，每组只包含原本与该仓配对的商品。读取前检查当前身份范围、库存模块、店仓访问和 SKU 可见性。每组通过 `get_sku_inventory` 重查，在 [operations.py](../backend/app/ai/copilot/operations.py) 再核对返回配对、当前数值与组合条件。多仓会产生多次受限读取，最多沿用 `MAX_READS` 组，每次开始前检查 A 的共享预算。
- **失败边界**　短期记忆过期、无同会话同授权状态、空集、部分结果、超过 20 条被截断、缺失仓码或成员已无法复核时，不退回全局查询。权限拒绝保留拒绝语义。缺值不能按零匹配。首次“只看有待检库存的商品”应排除美西仓 A200，即使它有次品 2 件和预留 6 件，后续固定集合也不能加入它。

### 6.5 逐仓证据和回归

`stock_level(row, *, inspection=False)` 在原白名单上保留逐行 `sales_window_days` 与 `sales_through`。[observations.py](../backend/app/ai/copilot/observations.py) 对每一行独立展示销量窗口、截止日。缺键标缺失，空值或非法日期标未知，零值仍显示零，国内中转仓的覆盖、销量窗口和截止日均不适用。待检业务日单独标明。旧行无口径时只把整体日期标为报告日期。展示记录回退使用自身的 `window/sales_through`，不从正文推断，不用其他仓库的日期补齐。仍为最多 12 行、每行最多 220 字，`stock_levels` 继续 `exclude=True`，条件引擎直接使用结构化值。

本轮 [上下文回归](../backend/tests/test_agent10_context_builder.py) 与 [证据回归](../backend/tests/test_agent10_observations.py) 共新增 12 个测试函数，两文件合计 55 个，含参数化用例。已编写口语变体、三种时间角色、默认与显式 7 天、历史歧义和新问题、实际待检过滤与结果变化、配对、截断、过期、跨会话、授权变化、逐仓日期和历史序列化回退等用例。保留既有账号、角色、提议、隐私与零值保护用例。

逐仓日期用例在日销层提供不同日期，保留实际余额组装、库存工具、图响应和 JSON 往返。待检用例使用测试库夹具和真实查询链。**尚未运行任何测试、构建、接口、数据库操作、模型调用或服务。** 仅静态检查签名、调用位置与差异。A 仍需完成来源透传、统一计划解析以及完整调度回归。覆盖天数取整规则未改。B 交接后停止改动。

## 7. V3.0 第四轮库存、上下文与证据

2026-12-22 · `work/liupeiyang` / `551e814` 加前两窗口未提交改动。编号按根目录 `Agent10-V3-第三轮实测-20261221-2245/index.html` 的独立专项，已对照同目录 `test_review.py`、`checks-data.jsonl` 和 `baseline-checks.jsonl`。以下“实测”均指第三轮。**本轮尚未运行测试。**

### 7.1 报告反例与改动

| 专项 | 第三轮实测与根因 | 第四轮 B 侧处理 |
|---|---|---|
| #06–09 待检与清单 | #06 只查 A100 深圳仓且无匹配。#07、#08 切入普通清单后只判断次品，误留预留为零的 A100。#09 第二次调用没有限定 SKU、仓库，加入 A200、A500 | `operations.inspection_reference` 统一识别固定集合及语气修饰。`stock_followup.answer` 先核实上轮业务来源。待检来源交回 `intent.operation` 验证原有短期配对，普通商品清单按自身授权引用取数。两路共用 `stock_selection.inspection_predicate` 和 `inspection_expression` |
| #18 清单销量窗口 | 三组库存读取都没传窗口，实际走 7 天。上轮只改到了单品图 | 在分组读取之前调用 `parse_stock_window`。显式窗口或页面值逐组传给 `get_sku_inventory`。21 天、冲突和无法核实的窗口在读取前澄清。保持原有舍入方式，按实际覆盖值筛选，国内中转仓不参与可售覆盖 |
| #12 超时后状态 | 实际仅调用库存，汇总重新初始化完整状态和限制，最终误报 `answered` | `facts.bounded_summary` 保留原始证据和停止轨迹，合并去重限制、缺项，将未完成业务及原因写入摘要。已有 `partial` 或存在缺项时汇总不能升级为成功，普通说明不会单独触发失败。拒绝、拒答和澄清不输出库存事实 |
| #10–11 复合目标 | “并查”提前澄清，“再查”能进入计划，分句条件不一致 | `context_builder` 统一业务分句，先识别明确的多目标再判断单品歧义。整句交给规划器，库存子句仍可解析出 14 天。连接词本身不足以证明是多目标 |
| #15 双 SKU 比较 | 第三轮提前澄清且未取数，基线能比较两款 | 明确的多 SKU 比较在单品解析前返回 `not_applicable`。单纯“那 A100 和 A300 呢”仍需明确商品 |
| #17 站点一致性 | 直问英国站 A100 展示了深圳中转库存，换站追问却因无刊登澄清 | 直问和换站都提供同一目标 SKU 与英国站候选，换站剔除旧仓。当前问题完整时忽略无关历史。最终授权、刊登和履约仓关系由 A 验证，B 不推断新仓或查询刊登 |

### 7.2 接口与执行边界

四个调用形态未变。A 不需要重复解析历史、再取提议或另建预算。

```python
parse_stock_window(question, selected_days=None)
resolve_stock_request(*, question, params, turns)
stock_followup.answer(db, user, params, q, turns)
facts.bounded_summary(state, stock_summary, stock_facts)
```

- `parse_stock_window` 仍返回 `status/sales_window_days/window_source`。对“这些商品按近14天销量，哪些库存覆盖不足7天？”返回 `resolved/14/question`。7 是判断阈值。未指定时不强行加入参数，工具默认 7 天，展示来源为 `default`。页面选 14 天时来源为 `page`。明确对比的整句返回 `not_applicable`，比较路径可分别处理每款商品。独立销量任务和采购目标不可当作库存日销窗口。
- `resolve_stock_request` 对多目标和多 SKU 比较返回 `{"status":"not_applicable","bindings":{},"sources":{},"missing":[]}`。直问“查英国站 A100 库存”返回 `resolved`，绑定为 `{"sku_code":"SKU-A100","store_id":"store-amz-uk"}`，均来自本轮。换站时 SKU 来源为 `previous_turn`。这些都是待验权引用，不带历史金额或库存数值。多款后“它呢”、多任务后“那英国呢”和单品窗口冲突仍返回 `ambiguous`。
- `stock_followup.answer` 的 `turns` 沿用同会话同授权的 `recent_context`。返回 `None` 表示由原路径继续处理，例如待检专用清单需在 `intent.operation` 核对短期 `inspection_pairs`。普通清单调用 `scope(..., collection=True)`，只解析当前选择，再由 `inventory_groups` 与已核验的历史引用取交集，不要求有待检历史。未授权、过期、截断、缺仓码、受限或无法恢复的集合不能扩成全局读取。普通与待检的分组均按店铺与仓库保留 SKU 集合，逐组复核授权并取最新值。
- “和”与“或”通过既有三值条件引擎在同一行计算。零库存可判断，缺失量保留未知。有一个确定真值的“或”可成立，有一个确定假值的“和”可排除，剩余未决项标记部分完成。混用连接方式但不能唯一解释时澄清。完整且没有命中的查询不返回商品行。重跑原条件继续使用已保存的独立谓词，明确重查全部只按本轮授权和页面筛选读取。
- `product_context.read_inventory_group` 复用 `get_active_budget()` 和既有 `MAX_READS`。普通清单逐组计一次。经 Harness 进入已启用工具跟踪的待检查询时，首组沿用外层已扣的读取，其余组另计。无外层预扣的直调从首组起计。超时、连接中断或次数耗尽就停止，保留复核通过的已读行和缺项，返回 `partial`。授权改变则拒绝并丢弃旧证据。部分清单不能产生下一轮有效待检配对。
- 清单返回 `AIScenarioResponse`，新增填充原有请求级 `stock_levels`，保留各行的 `sales_window_days/sales_through/stock_pool`，展示记录同步 `window/window_source`。不以整份报告日期填补某仓的销量截止日。来源、数量、缺值和适用性沿用第三轮投影白名单。`stock_levels` 仍不序列化，不解析摘要或详情数字。
- `bounded_summary` 从 `state` 接收 `answer_status/limitations/missing_items/evidence/graph_trace`。不重复列同一限制或缺项，汇总轨迹状态为 `partial` 或 `ok`。没有可用的受支持输出且上游未标部分完成时仍允许原有兜底。

### 7.3 回归用例索引

下列为已编写的断言，尚无第四轮执行结果。两个文件合计 66 个测试函数，本轮新增 11 个，并扩展原有参数化用例。

| 专项 | 测试函数 | 主要核对内容 |
|---|---|---|
| #06–09 | `test_filtered_inspection_continuation_never_recovers_excluded_a200`、`test_inspection_intersection_has_a_positive_control` | 每种说法重新取得真实待检清单。四个反例均只复查深圳仓 A100 且无匹配。改为当前预留 1 件后，同一配对可命中 |
| #06–09 | `test_collection_quantities_use_one_row_and_three_valued_logic`、`test_normal_catalog_does_not_require_an_inspection_snapshot` | 普通清单的单项及组合过滤、零值、未知、任一与同时满足、实际商品与仓库配对 |
| #18 | `test_collection_window_controls_every_read_and_selection` | 记录真实分组调用参数。对照样例可售 10 件，14 天售 28 件时覆盖 5 天并入选，7 天售 7 件时覆盖 10 天不入选。覆盖 30 天、未指定、21 天、页面选定和窗口冲突 |
| #18、#12 | `test_group_budget_preserves_only_completed_groups`、`test_nested_inspection_uses_one_prepaid_read_and_charges_expansion`、`test_collection_revocation_discards_previously_visible_groups` | 两路下一组超时、读上限、工具连接异常、已有证据、部分清单禁止再用、权限变化和外层预扣 |
| #12 | `test_bounded_summary_never_upgrades_an_upstream_stop` | 上游超时缺广告、已读库存保留、原因可见、状态与轨迹、普通说明、空数据、拒绝和澄清 |
| #10–11、#15 | `test_multi_goal_handoff_preserves_inventory_window`、`test_comparison_handoff_does_not_turn_all_conjunctions_into_plans` | 带会话的空历史和无关历史，原文保留、14 天、比较放行与真实冲突澄清 |
| #17 | `test_direct_site_and_switch_preserve_the_same_listing_check_inputs` | 直问、换站、页面冲突、其他会话与旧深圳仓隔离 |

前五行在 [证据与库存测试](../backend/tests/test_agent10_observations.py)，后两行在 [上下文测试](../backend/tests/test_agent10_context_builder.py)。旧有权限、过期、隐私、条件和一次性提议断言保留。

### 7.4 A 收口清单与残留风险

1. `orchestrator._dispatch` 保持清单优先，原样传入用户问题和已加载的 `turns`。待检路径返回 `None` 后，传给 `intent.decide` 的问题要保留集合指代，不能只截取“预留库存”。请按报告 #06–09、#18 补整链路对照。需要区分真实工具次数与调度尝试次数。
2. 普通清单当前从 `_dispatch` 直接进入，没有外层预扣。待检首组复用的依据是活跃工具跟踪器、已有读取计数及处于首组的待检调用。请核对 `HarnessRunner.execute_read` 和直达路径的计数边界。若后续有未预扣但沿用跟踪器和历史计数的入口，需要改为显式传递本次预扣凭据。超时只能阻止后续工作，不能强制中断已经阻塞的同步调用。
3. #12 核对 `copilot_graph.run_erp_tools`、`synthesize_answer._preserve_partial_state` 和最终审计。库存完成、广告未启动时只有库存证据，摘要与缺项明确广告和预算原因。图的兜底说明不要把其他原因造成的部分完成统一描述为超时。
4. #10–11 核对计划绑定与最终两项结果，#15 核对 `_comparison` 分别执行 A100、A300。#17 核对 `_validate_stock_bindings` 和无会话 ID 时图的直达刊登校验。未刊登时不能把深圳中转展示为英国可售，用户显式查深圳仓的合法路径需保留。
5. B 仅做源码、调用点、差异和 9 个 Python 文件的静态语法解析。未运行测试、构建、接口、数据库操作、模型、浏览器或服务，未改依赖、前端、公开 API 或库存舍入规则。第三轮独立专项、第四轮新增用例和旧回归均待明确授权后由 A 统一验收。

## 8. V3.0 第五轮库存、上下文与结构化证据

2026-12-22 · `work/liupeiyang` / `551e814` 加双窗口未提交改动。本轮对应 `02-汇报与资料/Agent10-双窗口/11-第五轮-窗口B-库存与上下文.md` 与 `09-第四轮复审与实测结论.md` 中的 E13–E24。**本轮未运行测试、构建、接口、数据库操作、模型调用或服务。**

### 8.1 E13–E24 修复与对照

| 编号 | 第四轮问题 | 第五轮修改位置 | 底层机制与预期结果 |
|---|---|---|---|
| E13–E15 | 多条件筛选只取第一个条件，漏掉可用库存/预留/在途联合判断 | [stock_selection.py](../backend/app/ai/copilot/stock_selection.py) | 统一 `inventory_expression`、`inspection_predicate`、`inspection_expression`：先去尾随礼貌/展示后缀并归一化，再将全部“有/无/没有/不含”重写为数值条件，与数量条件一并交由 `conditions.parse_expression` 在同 SKU 同仓配对内按三值逻辑求值；支持括号明确优先级，混用“且/或”或残余未解析条件/中断连接词直接抛 `ValueError` 触发澄清。并修复边缘连接词校验误拦前缀副词“同时”的问题。预期第四轮种子下“有次品且可用库存为0件”“次品至少2件且没有预留”均无匹配，“有次品且在途为0件”命中 `SKU-A100/SZ-CN`、`SKU-A200/FBA-US-ONT8`、`SKU-A500/FBA-US-ONT8` |
| E16–E18 | 14 天销量窗口因附加数量筛选或“需要补货”字样退回 7 天 | [context_builder.py](../backend/app/ai/copilot/context_builder.py)、[stock_followup.py](../backend/app/ai/copilot/stock_followup.py) | 拆分题设（`_HYPOTHESIS`：`假设/假定/题设/按这个速度`）与独立补货测算（`_REPLENISHMENT_CALC`），不再把筛选中的 `0件` 当题设，也不再因“需要补货”整句丢弃窗口；保留 7/14/30 天、`过去两周`、无显式窗口、页面冲突及 21 天等不支持值澄清。预期“按近14天销量，哪些库存覆盖不足7天且在途大于0件/需要补货”逐组调用均传 `sales_window_days=14`，国内仓不计入海外仓覆盖 |
| E19–E20 | 口语追问加礼貌后缀后扩大上轮待检清单范围 | [stock_selection.py](../backend/app/ai/copilot/stock_selection.py)、[operations.py](../backend/app/ai/copilot/operations.py)、[stock_followup.py](../backend/app/ai/copilot/stock_followup.py) | `strip_display_suffix` 统一剥离末尾“麻烦列一下/请展示/呢/吗/吧”等无语义后缀后再匹配 `INSPECTION_FOLLOW`，保持 `inspection_pairs` 固定集合语义；仅重跑原独立谓词走 `INSPECTION_REFRESH`，明确重查全部不沿用旧配对。预期“只看有待检库存的商品”后追问“哪些商品还有次品和预留库存呢，麻烦列一下。”仍只复查 `(SKU-A100, wh-sz-cn)` 且返回空，不会带回 A200、A500 |
| E21 | “只看次品库存至少3件的商品”被误判为商品名报 HTTP 400 | [demo.py](../backend/app/ai/copilot/demo.py)、[stock_selection.py](../backend/app/ai/copilot/stock_selection.py)、[operations.py](../backend/app/ai/copilot/operations.py) | `demo.product` 在商品名匹配前调用 `structured_inventory_filter(q)` 排除结构化库存筛选表达式，保留真实商品名和明确 SKU 查找；`operations.inspection` 复用 `inventory_expression` 执行数值条件过滤。预期第四轮演示种子命中 `(SKU-A500, FBA-US-ONT8)` |
| E22 | 只看海外仓时因排除国内仓而将已返回的 A100 误报缺失 | [product_context.py](../backend/app/ai/copilot/product_context.py)、[stock_followup.py](../backend/app/ai/copilot/stock_followup.py) | 新增 `overseas_groups(db, groups)` 在发起读取和核算缺失之前按 `Warehouse.warehouse_type` 过滤掉非 `fba_*` 国内仓配对；若海外仓配对为空则返回明确说明且不记为缺失。预期“这些商品只看海外仓的库存”返回 5 条海外仓记录，`answer_status="answered"`，`missing_items=[]` |
| E23–E24 | 跨会话边界、无刊登澄清及权限复核一致性 | [stock_followup.py](../backend/app/ai/copilot/stock_followup.py)、[product_context.py](../backend/app/ai/copilot/product_context.py)、[facts.py](../backend/app/ai/copilot/facts.py)、[intent.py](../backend/app/ai/copilot/intent.py) | 保持跨会话无有效历史时澄清且零读取零证据；逐组读取前后均调用 `verify_user_scope`，拒绝时丢弃旧证据且部分清单不写回有效待检集合；`bounded_summary` 保留上游 `answer_status / limitations / missing_items / evidence / graph_trace`，不将 `partial` 升级为 `answered` |

### 8.2 接口与文件分工确认

- 本轮未修改 `orchestrator.py`、`task_plan.py`、`copilot_graph.py`、`nl2sql.py`、`runtime/`、`test_agent10_context_integration.py`、`test_agent10_harness.py` 或任何前端、数据库、模型配置。
- `parse_stock_window`、`resolve_stock_request`、`stock_followup.answer`、`facts.bounded_summary` 四个对外签名与返回结构保持不变。
- `demo.py` 仅修改 E21 相关的 `structured_inventory_filter` 判定，保留现有补货与销量执行契约。
- `stock_selection.py` 边缘连接词检查抽为 `_check_edge_connectors`，前缀排除副词 `同时`，后缀保留完整连接词匹配，避免误伤“其中哪些同时有次品和预留？”等合法问法。

### 8.3 新增与核对的测试用例

已在 [test_agent10_observations.py](../backend/tests/test_agent10_observations.py) 和 [test_agent10_context_builder.py](../backend/tests/test_agent10_context_builder.py) 编写确定性单元测试（纯函数与隔离数据夹具，不依赖模拟大模型）：

- `test_collection_combined_quantities_apply_to_the_same_row`、`test_collection_combined_quantities_never_match_across_rows`（E13–E15 正反例及跨行防误配）
- `test_collection_or_and_repeated_negation_keep_three_valued_logic`、`test_collection_parenthesized_mixed_conditions_have_one_meaning`、`test_collection_unclear_or_unparseable_conditions_clarify`（否定、且/或、括号、混合歧义与不可解析澄清）
- `test_collection_window_and_inbound_filter_both_control_selection`、`test_collection_window_survives_restock_risk_wording`、`test_collection_sales_basis_ignores_filter_quantities_and_risk_wording`、`test_sales_inquiry_and_restock_calculation_do_not_become_inventory_basis`（E16–E18 窗口保持、反例与非库存依据排除）
- `test_overseas_scope_excludes_domestic_pairs_before_missing`（E22）
- `test_inventory_quantity_filter_is_not_a_product_name`（E21）
- 原有 `test_inspection_expired_cross_session_and_changed_grants_do_not_read_global` 已覆盖礼貌后缀、过期、跨会话及授权变化（E19–E20、E23）。

### 8.4 需 A 核对的集成入口与未验证事项

1. **调度入口**：请 A 保持 `orchestrator._dispatch` 中 `stock_followup.answer` 优先于通用路由，待检固定集合返回 `None` 后原样传入 `intent.decide`；保持 `_validate_stock_bindings` 与无会话 ID 时直达路径的刊登校验（E24）。
2. **授权与部分完成**：请 A 核对调度器在下次读取前及合并交付前的权限复核（E33–E34）以及逐工具超时/预算耗尽后的 `answer_status / missing_items / limitations` 透传（E25–E28），确保与 `facts.bounded_summary` 的保留逻辑一致。
3. **测试与模型要求**：本轮 B 仅完成 11 个窗口 B Python 文件的 AST 静态语法检查（`AST OK: 11 files`），**未运行 pytest、未启动服务、未调用模型、未做接口或浏览器验收**。后续获得明确测试授权后，凡涉及模型的集成与专项验证必须走项目配置的 `bailian_demo` 真实百炼千问通道，禁止沿用 `scripted_planner` 或任何 Mock/固定规划输出；纯函数逻辑可单独运行确定性单测，结果按“规则直达零调用 / 真实成功 / 调用失败 / 降级 / 未验证”分别统计。

## 9. V3.0 第六轮 P0 · 补货参数与调用前校验

2026-12-22 · `work/liupeiyang` / `551e814` 加双窗口未提交改动。本轮对应 [14-第六轮P0-窗口B-补货参数校验.md](../../02-汇报与资料/Agent10-双窗口/14-第六轮P0-窗口B-补货参数校验.md) 与 [12-第五轮复审与真实千问实测.md](../../02-汇报与资料/Agent10-双窗口/12-第五轮复审与真实千问实测.md)。**本轮未运行测试、构建、接口、数据库、服务或模型。**

### 9.1 修改位置与实现

| 文件 | 变更说明 |
|---|---|
| [restock_guard.py](../backend/app/ai/copilot/restock_guard.py)（新增） | 提供 `validate_restock_constraints(*, quote="", clause="") -> int \| None`，**只复用** A 侧 `app.ai.runtime.goals` 的 `SUPPORTED_RESTOCK_TARGET_DAYS`、`extract_restock_target_days`、`extract_sales_windows`、`has_unparseable_restock_target`，不复制全局时间解析器。分别校验目标覆盖天数（仅允许 `30` 或未指定）与销量依据窗口（仅允许 `7` 或未指定）；引文与原话冲突、多值冲突、无法解析或不支持的值均在调用工具前抛 `ValueError` |
| [task_plan.py](../backend/app/ai/copilot/task_plan.py) | 1. `_bind_restock_parameters` 改为调用 `validate_restock_constraints(quote=t.quote, clause=check_clause)`，阻止缩短/改写的模型引文覆盖原话中的 14 天销量依据或目标覆盖天数。<br>2. 第 310 行条件快速路径校验补加 `extract_sales_windows(branch_text) != extract_sales_windows(task.quote)`，引文遗漏或偏离销量窗口时不走快速放行 |
| [demo.py](../backend/app/ai/copilot/demo.py) | 第六轮初版接入 `validate_restock_constraints` 后，通用周期检查仍会提前拒绝双周期。第 9.4 节记录了校验顺序修复、短续问识别和 `report()` 调用前复核。 |
| [test_agent10_p0_restock.py](../backend/tests/test_agent10_p0_restock.py)（新增） | 覆盖 N01/T01/T02/E10/T03/A15、E09/E11/A16–A20、R01/A13、E08/A14、引文与原话冲突、`demo.resolve` 与 `demo.report` 纵深防御（纯确定性测试，无 Mock 模型） |

未修改 `runtime/goals.py`、Agent 12 计算公式、权限/只读/审批机制、前端、数据库或模型配置。

### 9.2 场景预期与工具调用对照

条件题前置均为“查 A100 美西仓库存，如果覆盖不足 7 天就……”，假设库存条件成立；条件未知或不触发时按原门控逻辑跳过，不误执行。

| 场景编号 | 典型问法 | 预期处理 | `get_replenishment_calculation` 次数 |
|---|---|---|---|
| N01、T01、T02、E10、T03、A15 | “按14天销量，测算补货” / “按近14天销量，测算补货”（含短引文“测算补货”） | 调用前拦截并说明当前补货固定按近 7 天销量计算，不输出数量或金额 | 0 |
| E09、E11、A16–A20 | “补到能卖14天” / “目标是两周” / “目标是30天，改成目标是14天” / “补到能卖半个月” / “目标覆盖15天” | 调用前拦截，分别提示不支持的目标天数、冲突或无法解析 | 0 |
| R01、A13 | “查近14天销量并测算补货” | 拆为两个独立任务：销量传 `days=14`，补货按默认 7 天销量 / 30 天目标 | 1（仅独立补货任务） |
| E08、A14 | “测算补货，目标是30天” / “按近7天销量，测算补货，目标是30天” | 放行并按 7 天销量、30 天目标测算，绑定 `target_cover_days=30` | 1 |
| 直接提问合法默认 | “A100美西仓测算补货” | `demo.resolve` 与 `demo.report` 均放行，按默认口径只读测算 | 1 |
| 引文缩短/篡改 | `quote="按近7天销量测算补货"`、`clause="按近14天销量，测算补货"` | `validate_restock_constraints` 报冲突并拦截 | 0 |

### 9.3 依赖 A 核对与仅记录项

1. **共享函数依赖（窗口 A）**：`restock_guard.py`、`task_plan.py`、`demo.py` 均直接调用 `app.ai.runtime.goals.extract_sales_windows(text)`。N01 / T01 / T02 / A15（省略“近”字的“按14天销量”）依赖 A 在 `runtime/goals.py` 中落地对应短语识别，并保持“覆盖不足7天”“补到能卖14天”“目标覆盖30天”单独出现时不作为销量窗口返回。请 A 在合入后同时核对 `Plan._bind_restock_parameters` 与 `demo.resolve` / `demo.report` 两条调用路径。
2. **仅记录不修改的 P1/P2 项**：第五轮报告中的 N06–N12（清单追问/筛选/覆盖窗口）、E01/R05/T04（并列排名完成判定）、A04–A07/A10–A11（SQL 校验反例）、N14（站点汇总额度）、E31/T11/N15–N16（`@` 误判邮箱拦截诊断）、JA04/JA08/JP05/JP08（联合问答）本轮均按 P0 范围要求保持不动。
3. **验证状态**：本轮仅执行 4 个涉及文件的 AST 静态语法检查（`AST OK: 4 files`），**未运行 pytest、未启动服务、未调用模型**。后续明确授权实测时，涉及模型的路径必须使用项目配置的 `bailian_demo` 真实千问通道，禁止 Mock、固定模型动作或回放历史回答。

B_V3_ROUND6_P0_READY

### 9.4 第六轮 P0 补修（2026-12-22 · `work/liupeiyang`，未实测）

| 入口 | 源码核对与预期 |
|---|---|
| [demo.resolve](../backend/app/ai/copilot/demo.py) | 补货先按销量窗口和覆盖目标分别校验，通过后固定 `days=7`。近 7 天销量加 30 天目标可同时保留，30 天改 14 天报目标冲突，45 天提示仅支持目标覆盖 30 天。销量、广告和晨报继续使用原周期规则。 |
| 补货续问与 `demo.report` | “那14天呢？”“改成14天呢？”“那30天呢？”缺少周期归属，先说明固定口径并请用户明确。仅换 SKU 时沿用补货意图，按新商品走原验权路径。`report` 在调用工具前复核，失败时直接返回 `clarify`。 |
| [risk_reports.replenishment](../backend/app/ai/copilot/risk_reports.py) | 采购权限、场景和商品检查后校验 `c.q`。“建议补多少，按14天日均销量算？”与“建议补多少，备货14天？”分别触发销量和目标限制。合法口径继续按原仓库参数试算。 |

[业务分析](../backend/app/ai/copilot/business_analysis.py) 的实际入口是 `handle`。它通过 `copilot_business_analysis` 调用 `read` 和 `replenishment`，捕获上抛的 `ValueError` 后用 `intent.local` 返回 `answer_status="clarify"`。这里的零调用指未进入 `c.query("get_replenishment_calculation", ...)`，外层业务分析仍可能计入调用统计。

[确定性用例](../backend/tests/test_agent10_p0_restock.py) 覆盖上述正反例、其他业务域周期限制及调用前拦截。已核对共享提取器可识别省略“近”的“按14天销量”和“按14天日均销量”。本次仅做源码核对，`demo.py`、`risk_reports.py` 和测试文件均通过 `ast.parse`。未运行测试、构建、接口、数据库、服务或模型，运行结果待授权后验证。

B_V3_ROUND6_P0_PATCH_READY

## 10. 第七轮 P1 · 分仓清单、待检续问与品名识别

2026-12-22 · `work/liupeiyang` · 窗口 B。依据[第五轮复审](../../02-汇报与资料/Agent10-双窗口/12-第五轮复审与真实千问实测.md)、[第五轮清单题](../../Agent10-V3-第五轮实测-20261222-1115/stock.json)和[第六轮复审](../../Agent10-V3-第六轮P0实测-20261222-1206/review.md)补修。下表为源码追踪和复测预期，**第七轮未实测**。

| 场景 | 变更与复测要点 |
|---|---|
| N06、N07 | [stock_selection.py](../backend/app/ai/copilot/stock_selection.py) 将滞销标记和数量条件交给同一三值表达式，在同 SKU 同仓求值。在途为 0 的 A500 不满足“滞销且在途大于0件”。仅剥离末尾字段标注要求，“库存覆盖不足7天？请标注在途数量”按第五轮数据应只留 2 行，无筛选的全表标注仍展示全表。 |
| N11 | [context_builder.py](../backend/app/ai/copilot/context_builder.py) 的覆盖比较复用条件引擎比较符。“按近14天销量，哪些覆盖超过7天”解析为 `resolved / 14 / question`，7 天是筛选阈值。[stock_followup.py](../backend/app/ai/copilot/stock_followup.py) 的 `_read` 为每个店仓组传递同一窗口，并核对海外仓返回的窗口。复测应检查三组入参和英国仓 A300 的 12.9 天。 |
| N12 | 清单和待检读取共用 `stock_candidate`。涉及覆盖的多字段“或”条件将国内仓覆盖视为未知，深圳仓 A100、A300 仍可因有待检命中。纯覆盖和必须满足覆盖的“且”条件排除国内仓。无法判定的记录不按零处理。 |
| N08、T10 | [operations.py](../backend/app/ai/copilot/operations.py) 和 [intent.py](../backend/app/ai/copilot/intent.py) 识别“哪些商品还有”“其中”“这些”“上述”等数量续问。清单路由先核实同一会话、授权范围和短期配对，已有历史清单时再核对配对一致性。用原待检读取器重新验权、逐组重读，回包再次按商品和仓库同时过滤。“还有次品库存至少2件”保留显式阈值，预期只留深圳仓 A100。失效、授权变化或缺行时澄清或拒答，禁止扩大到全范围 SQL。 |
| N09、N10 | “次品库存至少3件”无需“哪些”前缀，按 `damaged >= 3` 逐行筛选。[demo.py](../backend/app/ai/copilot/demo.py) 保留数量条件前的品名和规格，由授权目录唯一匹配。复测“只看桌面双层金属收纳架的次品库存至少2件”应检查工具参数为 `SKU-A100`，结果不混入 A200 或 A500。 |
| R6-S05、R6-S12 | 商品识别排除统计修饰词和疑问代词。“按仓库统计平均可用库存”“美国站最近七天哪款商品卖得最好”及其归一化文本不触发商品名查库。SQL 生成与结果仍需单独实测。 |

[test_agent10_p1_stock.py](../backend/tests/test_agent10_p1_stock.py) 新增确定性用例，使用内存行核对筛选、配对和显式 SKU 限定，未连接目录或库存数据库。上述 6 个业务文件及 1 个测试文件均通过 Python `ast.parse`。未运行测试、构建、接口、数据库、服务或模型。真实会话、授权目录、逐组工具参数和最终返回值待统一实测。

B_V3_ROUND7_P1_READY

## 11. 阶段 0 · V3 最小收口（窗口 B）

2026-12-22 · `work/liupeiyang` · **未实测**。本节对应[演进规划的阶段 0](../../02-汇报与资料/Agent10-V3收口与V4架构演进规划.md)及[第五轮联合问答记录](../../Agent10-V3-第五轮实测-20261222-1115/joint.jsonl)。

### JA04、JA08 与 JA05 的 SB 口径

[AdFacts](../backend/app/domains/sales_ads/service.py) 在判断无日报时是否提前返回之前，先从本次已授权、已按商品和活动条件筛选的集合中选出可用的 `DEMO_EXTRA` 活动。仅演示模式下的美国店铺、USD 活动、类型与编号匹配且请求币种和归因窗口未指定或分别为 USD、`7d_click` 时，才允许以 `DEMO_END` 补足缺失的截止日。有日报的活动不叠加周额分摊。无合格活动且无日报时，限定范围查询仍为空。显式访问未授权店铺沿用拒绝逻辑。

按既有分摊算法，`cmp-sb-100` 近 2 天花费与归因销售额预期为 27.43 与 109.15 USD，近 6 天预期为 82.29 与 327.43 USD。复测时分别与同周期混查中的 SB 行对照。[广告工具](../backend/app/ai/agents/sales_ads/tools.py)及 [scoped_metrics](../backend/app/ai/copilot/metrics.py) 透传来源，[联合答复](../backend/app/ai/copilot/render.py)展示“V2.14 SB 周额分摊”。分摊结果只在内存中生成，不写入日报。

**JA08 缺少公式的静态追踪**。第五轮 JA08、JVA08 均缺少可核实的 ACOS 数值和公式引用。`facts.py` 的活动摘要不负责联合问答公式取证。[evidence.py](../backend/app/ai/copilot/evidence.py) 第 19、55–110 行只采纳本轮授权候选中符合完整公式的有效行。旧路径广告工具返回 0 条，[verify_evidence](../backend/app/ai/graphs/copilot_graph.py) 第 587–607 行要求业务结果有 `items` 才会发起补检，因此首次未取得可用公式后也没有补检。历史记录未保存首次检索的完整候选，无法确定具体漏召回或过滤原因。修复数据路径后可满足补检的业务前提，仍需核对真实引用。公式缺失时保留部分答复，不补写文档证据。

### JP08 利润与头程费用

物流读取器实际注册在 [supply.py](../backend/app/ai/copilot/supply.py) 第 365–375 行，原“运费 / 物流费”匹配规则保留。[intent.decide](../backend/app/ai/copilot/intent.py) 在枚举业务工具前识别利润或毛利中的头程费计入、包含和扣除问题，返回 `(None, {})` 交给指标链路。JP08 预期查询英国站 SKU-A400 的 5 天贡献利润环比，同时核对利润公式和未计费用。单独询价、查询货件进度和延误仍按原物流逻辑处理。

[确定性测试](../backend/tests/test_agent10_p1_stock.py) 使用预先限定的内存活动和日报行，覆盖单查与混查、来源展示、日报优先、无权与不适用范围、利润分流和物流反例。仅做源码核对和 3 个改动 Python 文件的 `ast.parse`，语法检查通过。未运行测试、构建、接口、数据库、服务或模型。真实 SQL 选取的活动、知识库补检与联合输出待统一验证。

B_V3_STAGE0_WRAPUP_READY
