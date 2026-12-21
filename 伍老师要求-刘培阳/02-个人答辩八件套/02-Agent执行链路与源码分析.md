# Agent执行链路与源码分析

刘培阳 · 跨境电商培训项目 V2.14 · 244426b · 演示数据

**「利润为什么下降？」**

美国店 SKU-A100（Stock Keeping Unit，库存单元），相邻两期各 7 个自然日，美元（USD）。财务输入「利润为什么下降？」。期初样例 A08-01：416.22 → 60.85，差额 −355.37。

路径以仓库为根。下文 Python 短路径从 backend/app/ 起算。历史记录：docs/Agent08-自主分析实施与Qwen验收.md；输入与预期：docs/Agent08-验收样例.jsonl。本次回归未调用真实模型。

## 现状时序：历史调用配合当前源码还原，非逐条日志

```mermaid
sequenceDiagram
    participant U as 财务 Finance
    participant A as 网关 Gateway
    participant G as 调查 Graph
    participant D as 账本 Ledger
    participant M as 千问 Model
    U->>A: 分析本行，7天
    A->>G: 校验身份与分析范围
    G->>D: 基线工具查询两期
    D-->>G: 五项金额与可比性
    G->>M: 影响值与允许工具
    M-->>G: 调查广告和退款
    G->>D: 只读查凭证
    D-->>G: 明细摘要及来源
    G->>M: 候选证据和动作
    M-->>G: 结束与引用编号
    G->>D: 复核基线与指纹
    G-->>A: 组装报告
    A-->>U: 贡献利润差额与依据
```

## 异常路径（T14 至 T20 离线验证，缺凭证另见 T07）

```mermaid
flowchart LR
 A[范围 Scope] --> B{参数有效 Valid}
 B -->|否| C[拒绝 Reject 422]
 B -->|是| D{授权 Allowed}
 D -->|否| E[禁止 Forbidden 403]
 D -->|是| F[核账 Ledger]
 F --> G{可比 Comparable}
 G -->|否| H[待核 Review]
 G -->|是| I[调查 Investigate]
 I -->|超时| J[保留核算 Fallback]
```

## 数据流

步骤|文件与函数|输入字段及示例值|做了什么判断|调用对象|输出字段及示例值|证据
---|---|---|---|---|---|---
1|frontend/src/modules/finance_rma/FinanceWorkspace.tsx|美国行、7天|取行范围|runAIScenario|sales_window_days=7|行按钮约189行
2|ai/gateway.py run_profit_scenario|sku_code=SKU-A100|严格类型、限流与权限|run_ai_scenario|profit_attribution|ProfitInput
3|ai/agents/finance_rma/tools.py run_agent_08|窗口7|进入财务调查|analyze_profit|days=7|_baseline
4|domains/finance_rma/profit.py compute_profit_breakdown|同店同币流水|两期是否可比|_period、profit_of|effects.ad_spend=−238.00|A08-01
5|ai/graphs/profit_attribution_graph.py plan|effects、available|选择授权明细|decide、execute|广告与退款，e6、e7|历史实测表
6|ai/agents/finance_rma/profit_report.py render|经核引用|区分完成和降级|AIScenarioResponse|profit_analysis.run_mode=model|test_live_qwen

账本按交易类型求和；净收入影响 +59.98、成本 −18.40、平台费 −9.00、广告 −238.00、退款 −149.95，合计 −355.37 美元。模型只选证据，不生成上述数字。广告凭证匹配花费 392.00 是本期金额，不能当成差额。

## 代码地图（原文节选）

### parse_profit_request · ai/agents/finance_rma/profit_contracts.py

```python
def parse_profit_request(data):
    body = ProfitInput.model_validate(data)
    return {**body.model_dump(exclude_none=True, exclude={"extra"}), **body.extra.model_dump(mode="json", exclude_none=True)}
```

网关把嵌套选项展平给场景。非法字段必须止于校验层；跳过它会丢失第二层约束。用 T14 看嵌套覆盖是否被挡。

### _period · domains/finance_rma/profit.py

```python
def _period(rows, days, issues, prefix):
    totals = dict.fromkeys(LABELS, ZERO)
    refs = defaultdict(set)
    dates = set()
    for r in rows:
        if r.txn_type not in LABELS:
            issues.append(prefix + "有未知交易类型")
            continue
        dates.add(r.txn_date)
        totals[r.txn_type] += r.amount
        refs[r.txn_type].add((r.ref_type, r.ref_id))
    if not rows:
        issues.append(prefix + "无入账记录")
    for key in ("cogs", "platform_fee"):
        if refs["revenue"] - refs[key]:
            issues.append(prefix + "缺少匹配的" + LABELS[key])
    if rows and len(dates) < days:
        issues.append(prefix + "流水覆盖不足，暂估")
```

核算按凭证匹配收入与成本，日期去重。缺配对写 issues，删掉会把缺成本误报成盈利。T07 注入孤立收入。

### profit_of · domains/finance_rma/profit.py

```python
def profit_of(values):
    return values["revenue"] - sum(values[k] for k in LABELS if k != "revenue")
```

核算把支出按正额扣除。该函数要求五键齐全，缺键会抛错，不判断授权。删去统一公式会使调用方各算各的。用 T04 检查符号。

### _read · ai/graphs/profit_attribution_graph.py

```python
def _read(bind, user, tool, row):
    if tool not in MODULES:
        raise PermissionError("该工具不在利润取证范围")
    user.require_module_access(MODULES[tool])
    with Session(bind) as db:
```

执行节点只接收服务端选定行并复核模块；越界直接中断。去掉检查就只剩规划阶段的过滤。用 T20 验证。

### decide · ai/graphs/profit_attribution_graph.py

```python
def decide(payload, timeout):
    model = get_qwen_chat_model(temperature=0, timeout=timeout, max_retries=0)
    if model is None:
        raise RuntimeError("model unavailable")
    prompt = PROMPT
    if not payload["available"]:
        prompt += "\n本轮只能 finish，列出相关证据 ID 并从相应 actions 中选择建议。"
    runnable = model.with_structured_output(Decision, method="function_calling")
    output = runnable.invoke([
        SystemMessage(content=prompt),
```

规划节点传入剩余预算和候选项，拿结构化决定。模型不可用交给 plan 处理；去掉约束就不能信任返回形状。T17、T18 检查。

## 现场改需求（未实施）

变更|先打开与判断|影响面|回归
---|---|---|---
窗口扩大至45天|profit_contracts.py 的 le 与 profit.py 的天数保护|网关外层请求、页面选项、覆盖判断|扩展 T16：45接受、46拒绝
模型超时要专门提示|profit_attribution_graph.py plan 的异常分类|render 与财务面板|T17 比对保留金额且无伪造引用
撤销订单明细权限|core/security.py 的 can_access_module、_eligible 和 _read|候选列表与实际执行、工作台|T20：明确点名时拒绝，普通问题不带订单

## 90 秒口述路线

前 20 秒指向财务行和请求体，解释为什么店铺与天数一起传。接着 25 秒在 _period 指出收入凭证匹配和缺日保护，现场把五个影响值相加。再用 25 秒指向 plan 和 _read，说明模型为什么只能选已授权工具，第二次调用为何只引用证据号。最后 20 秒看 render 的模式；最容易混淆的是账本缺数与模型失败。先看响应的 graph_trace、stop_reason 和 quality，按 trace_id 对照授权追踪记录，别仅看状态码。
