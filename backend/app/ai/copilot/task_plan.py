"""Request-local, validated execution graph for Agent 10. The model proposes, ERP binds inputs."""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field

from app.ai.schemas import CopilotTaskStatus, GraphStepTrace
from app.domains.inventory.operations import FBA_SETTLEMENT_STORES

from . import demo, intent, nl2sql
from .conditions import parse_rule
from .metrics import requested_stores
from .operations import TOOLS
from .planning import GUIDANCE, STOCK, STOCK_RISK, sku_codes, warehouse_ids

MAX_READS = 6
SIGNALS = {
    "todos": demo.TODO_REQUEST,
    "stock": STOCK,
    "restock": re.compile("补货|备货|进货|补多少"),
    "sales": re.compile("销量|卖|销售|成交"),
    "ads": re.compile("广告|投放|ACOS|ROAS", re.IGNORECASE),
    "returns": re.compile("售后|退款|退货"),
    "profit": re.compile("利润|赚|盈亏|毛利|亏损"),
    "logistics": re.compile("延误|物流|ETA|到仓|在途", re.IGNORECASE),
    "joint": GUIDANCE,
    "policy": re.compile("规则|凭证|流程|制度|政策|手册|SOP|规范|权限|如何|怎么|资料|审批", re.IGNORECASE),
    "brief": re.compile("晨报|经营|生意|概览|风险"),
}
RANK = re.compile(r"第([一二三四五六七八九1-9])(?:名|个|款|行)")
RANK_GROUP = re.compile(
    r"第[一二三四五六七八九1-9]名(?:(?:和|与|、|及|还有)第[一二三四五六七八九1-9]名)+(?:各自|分别)?的?(?:可用)?库存"
)
REFERENCE = re.compile(r"它|这款|该商品|这件商品|该产品|第[一二三四五六七八九1-9](?:名|个|款|行)")


class Task(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: int = Field(ge=1, le=MAX_READS)
    tool: str = Field(min_length=1, max_length=40)
    quote: str = Field(min_length=1, max_length=500)
    after: list[int] = Field(default_factory=list, max_length=MAX_READS - 1)
    source: int | None = Field(default=None, ge=1, le=MAX_READS)
    gate: int | None = Field(default=None, ge=1, le=MAX_READS)

    @property
    def parents(self):
        return sorted(set(self.after) | {n for n in (self.source, self.gate) if n is not None})


def _grounded(task, question):
    """Only allow readers related to the quoted goal, including its evidence requirements."""
    tool, text = task.tool, task.quote
    if not text.strip() or text not in question or intent.WRITE.search(text):
        return False
    if tool in TOOLS:
        if tool == "orders" and re.search(r"(?<!采购)订单", text):
            return True
        anchor = intent.ANCHORS.get(tool)
        return bool(TOOLS[tool].pattern.search(text) or (anchor and re.search(anchor, text)))
    if tool == "sql":
        return nl2sql.requested(text, {})
    if tool in {"sales", "stock"} and re.search(r"要不要补|补货|断货|备货|滞销", text):
        return True
    return bool(tool in SIGNALS and SIGNALS[tool].search(text))


def _check_graph(tasks):
    unresolved = {i: set(t.parents) for i, t in tasks.items()}
    while unresolved:
        ready = {i for i, parents in unresolved.items() if not parents}
        if not ready:
            raise ValueError("任务存在循环依赖或引用了不存在的步骤。")
        unresolved = {i: parents - ready for i, parents in unresolved.items() if i not in ready}


def _one(values, label):
    if len(values) > 1:
        raise ValueError(f"请明确这一步使用的{label}。")
    return next(iter(values), None)


class Plan:
    def __init__(self, question, params, readers):
        self.question = question
        self.params = params
        self.readers = readers
        self.tasks = {}
        self.progress = {}
        self.outputs = {}
        self.codes = {}
        self.trace = []
        self.condition = parse_rule(question)
        self.branches = {}

    def event(self, node, summary, status="ok"):
        self.trace.append(GraphStepTrace(node=node, summary=summary, status=status))

    def _expand_ranks(self, batch):
        # A shared suffix ("第一名和第二名各自的库存") belongs to every explicitly named rank.
        group = RANK_GROUP.search(self.question)
        if not group:
            return batch
        source = _one([t.id for t in batch if t.tool == "sql"], "排名来源")
        children = [
            t
            for t in batch
            if t.tool == "stock"
            and t.source in {source, None}
            and (RANK.search(t.quote) or t.quote in group[0])
        ]
        if not source or not children:
            return batch
        ranks = [m[0] for m in RANK.finditer(group[0])]
        if len(children) > len(ranks) or any(t.gate for t in children):
            raise ValueError("请明确每项查询对应的商品排名。")
        used = {t.id for t in batch} | self.tasks.keys()
        free = iter(sorted(set(range(1, MAX_READS + 1)) - used))
        expanded = [t for t in batch if t not in children]
        for index, rank in enumerate(ranks):
            child = children[index] if index < len(children) else children[0]
            number = child.id if index < len(children) else next(free, None)
            if not number:
                raise ValueError("比较的商品过多，请缩小排名范围。")
            expanded.append(child.model_copy(update={"id": number, "quote": rank, "source": source}))
        return expanded

    def update(self, batch):
        # Validate the entire change before accepting any new reader or changed edge.
        proposed = self.tasks.copy()
        if not batch or len({t.id for t in batch}) != len(batch):
            raise ValueError("任务列表为空或编号重复。")
        if not self.tasks:
            batch = self._expand_ranks(batch)
        for t in batch:
            prior = proposed.get(t.id)
            if prior and (self.progress[t.id].status != "pending" or prior.quote != t.quote):
                raise ValueError("不能重做已处理的任务或替换原始问题。")
            grouped_rank = (
                t.tool == "stock"
                and RANK.fullmatch(t.quote)
                and t.source
                and any(t.quote in group[0] for group in RANK_GROUP.finditer(self.question))
            )
            if t.tool not in self.readers or not (grouped_rank or _grounded(t, self.question)):
                raise ValueError("子任务未能匹配原问题和可用的只读工具。")
            proposed[t.id] = t
        if proposed == self.tasks or len({(t.tool, t.quote, t.source) for t in proposed.values()}) != len(
            proposed
        ):
            raise ValueError("发现重复查询，已停止重复执行。")
        _check_graph(proposed)
        branches = {}
        if self.condition:
            gates = {t.gate for t in proposed.values() if t.gate}
            if len(gates) != 1:
                raise ValueError("同一条件组必须共用一次库存查询。")
            stock_id = next(iter(gates))
            for t in proposed.values():
                if t.gate:
                    if t.source not in (None, stock_id) or set(t.after) - {stock_id}:
                        raise ValueError("条件分支只能依赖同一次库存查询。")
                    branches[t.id] = self.condition.branch(t.quote)
                elif t.id != stock_id and (t.quote not in self.condition.scope or t.tool == "restock"):
                    raise ValueError("不能绕过条件执行后续查询。")
            if set(branches.values()) != ({True, False} if self.condition.no else {True}):
                raise ValueError("请同时列出所有条件分支，并为每个分支绑定库存步骤。")
        for t in proposed.values():
            if t.gate and (not self.condition or proposed[t.gate].tool != "stock"):
                raise ValueError("库存条件必须绑定有效的库存步骤。")
            if t.source and proposed[t.source].tool not in {"sql", "stock", "sales", "restock", "product"}:
                origin = proposed[t.source]
                spec = TOOLS.get(origin.tool)
                # Only a server-bound, explicit SKU can link document readers.
                if not spec or "p" not in spec.scopes or len(sku_codes(origin.quote)) != 1:
                    raise ValueError("不能从该步骤识别商品。")
        for t in batch:
            title = self.readers[t.tool]
            if rank := RANK.search(t.quote):
                title = rank[0] + " · " + title
            if t.id in branches:
                title = ("满足时" if branches[t.id] else "否则") + " · " + title
            self.progress[t.id] = CopilotTaskStatus(id=t.id, title=title, after=t.parents, status="pending")
        self.event(
            "replan" if self.tasks else "decompose",
            "、".join(f"{t.id}. {self.readers[t.tool]}" for t in batch),
        )
        self.tasks = proposed
        self.branches = branches

    def state(self):
        return [
            {
                **t.model_dump(exclude_none=True),
                "status": self.progress[i].status,
                "note": self.progress[i].note,
            }
            for i, t in self.tasks.items()
        ]

    def uncovered(self):
        """Identify explicit goals missing from the proposal. Never run a reader based on this hint."""
        remaining = (
            self.question
            if not self.condition
            else f"{self.condition.scope} {self.condition.yes} {self.condition.no}"
        )
        for task in self.tasks.values():
            remaining = remaining.replace(task.quote, " ")
        needs = [
            ("stock", "库存"),
            ("sales", "销量"),
            ("todos", "待办"),
            ("quotes", "供应商报价"),
            ("orders", "待发货订单"),
            ("rate", "汇率"),
        ]
        tools = {task.tool for task in self.tasks.values()}
        return [word for tool, word in needs if word in remaining and tool not in tools]

    def stop(self, i, message, status="blocked"):
        step = self.progress[i]
        step.status, step.note = status, message
        self.event("task_status", f"第 {i} 项 · {message}", status)

    def ready(self):
        # Propagate failures only along dependency edges. Independent reads remain runnable.
        while True:
            changed = False
            ready = []
            for i, t in self.tasks.items():
                if self.progress[i].status != "pending":
                    continue
                states = {self.progress[n].status for n in t.parents}
                if states & {"blocked", "clarify", "refused", "skipped"}:
                    self.stop(
                        i,
                        "前置步骤未完成，未继续查询。",
                        "skipped" if states <= {"answered", "skipped"} else "blocked",
                    )
                    changed = True
                elif "pending" not in states:
                    if t.gate and not self._gate(t):
                        changed = True
                    else:
                        ready.append(i)
            if not changed:
                return ready

    def _gate(self, t):
        stock = self.progress[t.gate]
        if not stock.condition:
            try:
                stock.condition = self.condition.evaluate(self.outputs[t.gate].stock_levels)
            except ValueError as exc:
                self.stop(t.id, str(exc))
                return False
            report = stock.condition
            verdict = {True: "成立", False: "不成立", None: "无法确定"}[report.matched]
            self.event("condition", f"{report.subject} · 条件「{report.expression}」{verdict}。")
        matched = stock.condition.matched
        if matched is None:
            self.stop(t.id, "缺少判断所需的库存数据，未执行分支。")
            return False
        passed = matched == self.branches[t.id]
        verdict = "成立" if matched else "不成立"
        if not passed:
            self.stop(t.id, f"条件{verdict}，跳过此项。", "skipped")
            return False
        self.progress[t.id].note = f"条件{verdict}，执行此项。"
        return True

    def arguments(self, t, sku_reference, db, user):
        question = t.quote.strip()
        # A modifier in a separate request must never change this query's scope.
        prefix = self.question.partition(t.quote)[0]
        local = re.split(r"[；;。！？?\n]|另外|然后|再查|再看", prefix)[-1] + t.quote
        is_input = self.condition and any(task.gate == t.id for task in self.tasks.values())
        if is_input or t.gate:
            local = self.condition.scope
            if t.gate:
                branch = self.condition.yes if self.branches[t.id] else self.condition.no
                local += " " + branch
            if len(sku_codes(local)) > 1 or len(warehouse_ids(local)) > 1:
                raise ValueError("条件查询需要明确同一商品和仓库。")
        args = {**self.params, "question": question}
        spec = TOOLS.get(t.tool)
        product_scope = "p" in spec.scopes if spec else t.tool not in {"brief", "todos", "policy"}
        code = _one(sku_codes(question), "商品")
        source = t.source or (t.gate if product_scope else None)
        if not source and REFERENCE.search(question):
            candidates = [n for n in t.parents if self.outputs[n].sql_result or self.codes.get(n)]
            source = _one(candidates, "商品来源")
            if not source:
                raise ValueError("请明确引用哪一项商品或排名。")
        if source:
            result = self.outputs[source]
            resolved = (
                sku_reference(result.sql_result, question) if result.sql_result else self.codes.get(source)
            )
            if not resolved or (code and resolved != code):
                raise ValueError("上一步无法唯一确定商品，请指定一个内部 SKU 或排名。")
            code = resolved
            if t.source:
                self.progress[t.id].note += f"按第 {source} 项的 {code} 查询。"
            self.event("resolve_sku", f"第 {t.id} 项使用第 {source} 项的 {code}，重新核对权限")
        if product_scope and not code:
            code = _one(sku_codes(local), "商品")
        if not code and t.tool in {"stock", "sales", "profit", "ads", "restock", "returns"}:
            # The planner may quote just “库存” or “销量”. Resolve the named subject
            # from the user's clause, not from a shortened model quote or prior answer.
            suffix = self.question.partition(t.quote)[2]
            if re.match(r"^\s*[：:]", suffix):
                local += re.split(r"[；;。！？?\n]|另外|然后|再查|再看", suffix)[0]
            clauses = re.split(r"(?<=库存)和|(?<=销量)和|(?<=广告)和|(?<=利润)和|[，,、]", local)
            scope = clauses[-1].strip()
            if not re.search("全店|全站|全部|所有|哪些|各商品|各产品", scope):
                if re.fullmatch(r"(?:近\s*\d+\s*天)?的?(?:库存|销量|利润|广告|在途|补货|退货)[？?。]?", scope):
                    scope = local
                stores = requested_stores(local, args.get("store_id"))
                if scope and not sku_codes(scope):
                    code = demo.product(db, user, demo.normalize_period(scope), stores)
                    if code:
                        self.event("catalog_match", f"第 {t.id} 项按原问题匹配授权商品 {code}")
        if code:
            if args.get("sku_code") and code not in sku_codes(args["sku_code"]):
                raise ValueError("商品与当前选择不一致。")
            args["sku_code"] = code
            if not sku_codes(question):
                question = (
                    REFERENCE.sub(code, question, count=1)
                    if REFERENCE.search(question)
                    else code + " " + question
                )
        if t.tool in {"stock", "restock", "logistics"} or (spec and "w" in spec.scopes):
            wh = _one(warehouse_ids(t.quote) or warehouse_ids(local), "仓库")
            if wh and args.get("warehouse_id") not in (None, wh):
                raise ValueError("仓库与当前选择不一致。")
            if wh:
                args["warehouse_id"] = wh
        if t.tool in {"sales", "ads", "profit", "sql"} or (spec and "s" in spec.scopes):
            store = _one(requested_stores(t.quote, None) or requested_stores(local, None), "店铺")
            if t.gate and t.tool == "sales" and not store:
                wh = _one(warehouse_ids(self.condition.scope), "仓库") or args.get("warehouse_id")
                store = FBA_SETTLEMENT_STORES.get(wh)
                if store:
                    self.event("resolve_sku", "按条件仓库对应的授权站点查询销量。")
            if store and args.get("store_id") not in (None, store):
                raise ValueError("店铺与当前选择不一致。")
            if store:
                args["store_id"] = store
        if t.tool in {"sales", "ads", "profit", "sql"}:

            def periods(q):
                return set(re.findall(r"(?:最近|近|过去)\s*(\d+)\s*天", demo.normalize_period(q)))

            days = _one(periods(t.quote) or periods(local), "时间范围")
            if days and not periods(t.quote):
                question = f"近{days}天 " + question
        # Use verified scopes for semantic prerequisites, not a generated query.
        if is_input:
            if not code and args.get("sku_code"):
                code = _one(sku_codes(args["sku_code"]), "商品")
            question = (code or "") + " 库存"
        elif t.tool in {"stock", "sales", "restock"} and (
            (t.gate and t.tool != "sales")
            or re.search(r"要不要补|补货|断货|备货|滞销", t.quote)
            and t.tool in {"stock", "sales"}
            # Risk is a filter on inventory rows. Keep the predicate and optional SKU.
            and not (t.tool == "stock" and STOCK_RISK.search(question))
        ):
            if not code:
                raise ValueError("请指定需要核对的商品。")
            question = code + " " + {"stock": "库存", "sales": "销量", "restock": "补货测算"}[t.tool]
        if t.tool == "stock" and RANK.fullmatch(t.quote):
            question = code + " 库存"
        if t.tool == "restock" and "补货测算" not in question:
            question += " 补货测算"
        if t.tool == "sql":
            args["query_mode"] = "nl2sql"
        args["question"] = question
        self.codes[t.id] = code
        return args
