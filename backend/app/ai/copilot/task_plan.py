"""Request-local, validated execution graph for Agent 10. The model proposes, ERP binds inputs."""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field

from app.ai.runtime.goals import (
    COMPOSITE_CONNECTOR as _COMPOSITE_CONNECTOR,
    RANK,
    SIGNALS,
    SUPPORTED_RESTOCK_TARGET_DAYS,
    SUPPORTED_STOCK_WINDOWS,
    benign_residual as _benign_residual,
    clause_domains,
    direct_tool_match,
    evaluate_plan_goals,
    extract_periods,
    extract_plan_goals,
    extract_restock_target_days,
    extract_sales_windows,
    extract_stock_metric,
    has_unparseable_restock_target,
    isolate_task_clause,
)
from app.ai.schemas import CopilotTaskStatus, GraphStepTrace, StockMetric
from app.domains.inventory.operations import FBA_SETTLEMENT_STORES

from . import demo, intent, nl2sql
from .conditions import parse_rule
from .context_builder import parse_stock_window
from .metrics import requested_stores
from .operations import TOOLS
from .planning import STOCK_RISK, sku_codes, warehouse_ids
from .restock_guard import validate_restock_constraints

MAX_READS = 6
RANK_GROUP = re.compile(
    r"第[一二三四五六七八九1-9]名(?:(?:和|与|、|及|还有)第[一二三四五六七八九1-9]名)+(?:各自|分别)?的?(?:可用)?库存"
)
REFERENCE = re.compile(r"它|这款|该商品|这件商品|该产品|第[一二三四五六七八九1-9](?:名|个|款|行)")

_METRIC_ENUM = {
    "available": StockMetric.AVAILABLE,
    "coverage_days": StockMetric.COVERAGE_DAYS,
    "inbound": StockMetric.INBOUND,
    "average_age": StockMetric.AVERAGE_AGE,
}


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
        self.bound_args = {}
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

    def evaluate_goals(self, *, include_all_branches: bool = False, require_completed: bool = False):
        """Evaluate structured BusinessGoal items against current tasks and execution outcomes."""
        return evaluate_plan_goals(
            self,
            include_all_branches=include_all_branches,
            require_completed=require_completed,
        )

    def uncovered(self, *, include_all_branches: bool = False):
        """Identify explicit structured goals missing from the proposal. Never run a reader from this hint."""
        evals = self.evaluate_goals(include_all_branches=include_all_branches, require_completed=False)
        return list(dict.fromkeys(ev.goal.label for ev in evals if ev.status == "missing"))

    def condition_integrity(self) -> tuple[bool, int | None, str]:
        """Prove whether a conditional plan is complete, atomic, and safe for deterministic execution.

        Never treats `uncovered() == []` alone as a proof: verifies unique gate source,
        1-to-1 atomic structured goal coverage per branch, direct semantic tool match,
        preserved scope/window/target parameters, and absence of unaddressed residual text.
        """
        if not self.condition:
            return False, None, "非条件计划，保留原规划调用"
        if not self.tasks:
            return False, None, "尚无已校验任务"

        all_goals = extract_plan_goals(self.question, self.condition)
        scope_goals = [g for g in all_goals if g.branch == "scope"]
        yes_goals = [g for g in all_goals if g.branch == "yes"]
        no_goals = [g for g in all_goals if g.branch == "no"]
        if len(scope_goals) != 1 or len(yes_goals) != 1 or len(no_goals) != (1 if self.condition.no else 0):
            return False, None, "条件前提或分支包含多项独立业务目标，保留模型补查"

        gates = {t.gate for t in self.tasks.values() if t.gate}
        if len(gates) != 1:
            return False, None, "条件门控来源不唯一，保留原规划调用"
        stock_id = next(iter(gates))
        stock_task = self.tasks.get(stock_id)
        if stock_task is None or stock_task.tool != "stock" or stock_task.parents:
            return False, None, "条件库存步骤缺失或存在额外依赖，保留原规划调用"

        yes_tasks: list[Task] = []
        no_tasks: list[Task] = []
        for tid, task in self.tasks.items():
            if tid == stock_id:
                continue
            if task.gate != stock_id or task.parents != [stock_id] or tid not in self.branches:
                return False, None, "包含条件分支以外的任务或额外依赖，保留原规划调用"
            if self.branches[tid]:
                yes_tasks.append(task)
            else:
                no_tasks.append(task)

        expected_no = 1 if self.condition.no else 0
        if len(yes_tasks) != 1 or len(no_tasks) != expected_no:
            return False, None, "条件分支并非单目标一一对应，保留模型补查"

        scope_text = self.condition.scope
        if _COMPOSITE_CONNECTOR.search(scope_text):
            return False, None, "库存条件前提包含复合连接，保留模型核对"
        scope_domains = clause_domains(scope_text)
        if not scope_domains or set(scope_domains) != {"stock"}:
            return False, None, "库存前提包含其他业务目标，保留模型核对"
        if not direct_tool_match("stock", stock_task.quote):
            return False, None, "库存步骤引用未能直接匹配库存语义，保留模型核对"
        if not (
            sku_codes(scope_text) <= sku_codes(stock_task.quote)
            and warehouse_ids(scope_text) <= warehouse_ids(stock_task.quote)
            and requested_stores(scope_text, None) <= requested_stores(stock_task.quote, None)
            and extract_periods(scope_text) <= extract_periods(stock_task.quote)
        ):
            return False, None, "库存步骤引用遗漏商品、仓库、店铺或时间范围，保留模型核对"
        if not _benign_residual(scope_text, [stock_task.quote]):
            return False, None, "库存前提存在未覆盖的原文片段，保留模型核对"
        scope_skus = sku_codes(scope_text) or (sku_codes(self.params["sku_code"]) if self.params.get("sku_code") else set())
        scope_whs = warehouse_ids(scope_text) or ({self.params["warehouse_id"]} if self.params.get("warehouse_id") else set())
        if len(scope_skus) != 1 or len(scope_whs) != 1:
            return False, None, "库存前提缺少唯一的商品或仓库，保留模型核对"

        branch_pairs = [("条件成立", self.condition.yes, yes_tasks[0])]
        if self.condition.no:
            branch_pairs.append(("否则", self.condition.no, no_tasks[0]))
        for label, branch_text, task in branch_pairs:
            if _COMPOSITE_CONNECTOR.search(branch_text):
                return False, None, f"{label}分支包含复合目标或连接词，保留模型补查"
            domains = clause_domains(branch_text)
            if len(domains) != 1:
                return False, None, f"{label}分支未对应单一明确业务目标，保留模型补查"
            expected_tool = next(iter(domains))
            if task.tool != expected_tool and not (task.tool == "sql" and nl2sql.requested(branch_text, {})):
                return False, None, f"{label}分支工具（{task.tool}）与目标语义（{expected_tool}）不一致，保留模型补查"
            if not (direct_tool_match(task.tool, branch_text) and direct_tool_match(task.tool, task.quote)):
                return False, None, f"{label}分支引用未直接匹配所选工具，保留模型补查"
            if extract_periods(branch_text) != extract_periods(task.quote):
                return False, None, f"{label}分支引用遗漏或偏离时间范围，保留模型补查"
            if task.tool == "restock" and (
                extract_restock_target_days(branch_text) != extract_restock_target_days(task.quote)
                or extract_sales_windows(branch_text) != extract_sales_windows(task.quote)
                or has_unparseable_restock_target(branch_text)
            ):
                return False, None, f"{label}分支引用遗漏补货目标覆盖天数或销量窗口，保留模型补查"
            if not (
                sku_codes(branch_text) <= sku_codes(task.quote)
                and requested_stores(branch_text, None) <= requested_stores(task.quote, None)
                and warehouse_ids(branch_text) <= warehouse_ids(task.quote)
            ):
                return False, None, f"{label}分支引用遗漏商品、店铺或仓库筛选，保留模型补查"
            if not _benign_residual(branch_text, [task.quote]):
                return False, None, f"{label}分支仅引用部分原话，保留模型补查"

        if self.uncovered(include_all_branches=True):
            return False, None, "存在未覆盖的原始目标或分支语义不匹配，保留模型补查"

        return True, stock_id, ""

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

    def _bind_stock_parameters(self, t, args, question, code, stock_clause, *, is_input: bool):
        """Bind structured stock metric, sales_window_days, and window_source via parse_stock_window."""
        # Always strip untrusted external window/metric source keys before server-side resolution.
        for key in ("sales_window_days", "_stock_metric", "_stock_window_source", "active_metric", "target_cover_days"):
            args.pop(key, None)

        page_window = self.params.get("sales_window_days")
        if page_window is not None and (type(page_window) is not int or page_window not in SUPPORTED_STOCK_WINDOWS):
            raise ValueError("库存覆盖仅支持 7、14 或 30 天销量窗口，请统一页面与问题条件。")

        # Validate full original stock clause first so a short model quote never drops explicit windows.
        basis = parse_stock_window(stock_clause, page_window)
        if basis["status"] == "ambiguous":
            raise ValueError("请明确库存覆盖使用的销量窗口，支持 7、14 或 30 天。")

        # Detect quote-vs-clause conflicts (e.g., model quoted a different window than original scope).
        quote_basis = parse_stock_window(t.quote)
        if quote_basis["status"] == "ambiguous":
            raise ValueError("库存步骤引用包含冲突或不支持的销量窗口，请明确为 7、14 或 30 天。")
        if (
            quote_basis["status"] == "resolved"
            and basis["status"] == "resolved"
            and quote_basis["sales_window_days"] != basis["sales_window_days"]
        ):
            raise ValueError("库存步骤引用与原问题销量窗口不一致，请核对统计周期。")

        # Also catch explicit windows written in non-coverage stock clauses (e.g. unsupported 21d).
        clause_windows = extract_sales_windows(stock_clause)
        quote_windows = extract_sales_windows(t.quote)
        if basis["status"] == "not_applicable" and (clause_windows or quote_windows):
            all_wins = quote_windows or clause_windows
            if len(all_wins) > 1 or any(w not in SUPPORTED_STOCK_WINDOWS for w in all_wins):
                raise ValueError("请明确库存覆盖使用的销量窗口，支持 7、14 或 30 天。")
            if page_window is not None and page_window not in all_wins:
                raise ValueError("本轮问题与页面选择的销量窗口不一致，请统一为 7、14 或 30 天。")
            basis = {"status": "resolved", "sales_window_days": all_wins[0], "window_source": "question"}

        metric_key = extract_stock_metric(t.quote) or extract_stock_metric(stock_clause)

        if basis["status"] == "resolved":
            args["sales_window_days"] = basis["sales_window_days"]
            args["_stock_metric"] = StockMetric.COVERAGE_DAYS
            args["_stock_window_source"] = basis["window_source"]
            if is_input:
                question = f"{code or ''} 覆盖天数".strip()
        elif basis["status"] == "unspecified":
            args["_stock_metric"] = StockMetric.COVERAGE_DAYS
            args["_stock_window_source"] = "default"
            if is_input:
                question = f"{code or ''} 覆盖天数".strip()
        elif is_input and self.condition and "cover_days" in self.condition.expression.fields and page_window is not None:
            args["sales_window_days"] = page_window
            args["_stock_metric"] = StockMetric.COVERAGE_DAYS
            args["_stock_window_source"] = "page"
            question = f"{code or ''} 覆盖天数".strip()
        elif is_input:
            question = f"{code or ''} 库存".strip()
        elif metric_key in _METRIC_ENUM and code and not STOCK_RISK.search(question):
            args["_stock_metric"] = _METRIC_ENUM[metric_key]
        return question

    def _bind_restock_parameters(self, t, args, question, code, own_clause):
        """Bind and validate target_cover_days strictly from this restock task's own sub-clause."""
        args.pop("sales_window_days", None)
        args.pop("_stock_metric", None)
        args.pop("_stock_window_source", None)
        args.pop("active_metric", None)
        args.pop("target_cover_days", None)

        restock_clause = isolate_task_clause(own_clause, t.quote, "restock")
        # When the gated branch contains only restock/modifier phrases (no independent sibling goal),
        # inspect the full branch_clause as well so unusual punctuation never drops a constraint.
        branch_domains = clause_domains(own_clause)
        if t.gate and set(branch_domains) <= {"restock"}:
            check_clause = own_clause
        else:
            check_clause = restock_clause
        target_days = validate_restock_constraints(quote=t.quote, clause=check_clause)
        if target_days is not None:
            args["target_cover_days"] = target_days

        if not code:
            if t.gate:
                raise ValueError("请指定需要核对的商品。")
            return f"目标覆盖{target_days}天 补货测算" if target_days is not None else "补货测算"
        if target_days is not None:
            return f"{code} 目标覆盖{target_days}天 补货测算"
        return f"{code} 补货测算"

    def _bind_sales_like_window(self, t, args, question, own_clause):
        """Bind lookback sales window strictly from this task's own quote/sub-clause (never sibling/stock)."""
        task_clause = isolate_task_clause(own_clause, t.quote, t.tool)
        quote_windows = extract_sales_windows(t.quote)
        clause_windows = extract_sales_windows(task_clause)
        if len(quote_windows) > 1:
            raise ValueError("请明确这一步使用的单一时间范围。")
        days = quote_windows[0] if quote_windows else (clause_windows[0] if len(clause_windows) == 1 else None)

        page_window = self.params.get("sales_window_days")
        if days is not None:
            if t.tool in {"sales", "ads"} and not 1 <= days <= 30:
                raise ValueError("请指定 1 至 30 天的查询周期。")
            if page_window is not None and page_window != days:
                raise ValueError("本轮问题与页面选择的统计周期不一致，请统一后再查询。")
            args["sales_window_days"] = days
            if not extract_periods(question):
                question = f"近{days}天 " + question
        else:
            # Never let another branch's or stock scope's window bleed in; only keep explicit page selection.
            if page_window is None:
                args.pop("sales_window_days", None)
        return question

    def arguments(self, t, sku_reference, db, user):
        question = t.quote.strip()
        # Keep clause boundaries clean so a modifier in another branch never contaminates this step.
        prefix = self.question.partition(t.quote)[0]
        local = re.split(r"[；;。！？?\n]|另外|然后|再查|再看", prefix)[-1] + t.quote
        is_input = bool(self.condition and any(task.gate == t.id for task in self.tasks.values()))
        branch_clause = ""
        if is_input or t.gate:
            local = self.condition.scope
            if t.gate:
                branch_clause = self.condition.yes if self.branches[t.id] else self.condition.no
                local = self.condition.scope + " " + branch_clause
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

        # Bind structured time/metric/target parameters without losing explicit user constraints.
        if t.tool == "stock":
            if is_input and not code and args.get("sku_code"):
                code = _one(sku_codes(args["sku_code"]), "商品")
            stock_clause = self.condition.scope if is_input else (branch_clause if t.gate else t.quote)
            question = self._bind_stock_parameters(t, args, question, code, stock_clause, is_input=is_input)
            if not is_input and (
                t.gate
                or (re.search(r"要不要补|补货|断货|备货|滞销", t.quote) and not STOCK_RISK.search(question))
            ):
                if not code:
                    raise ValueError("请指定需要核对的商品。")
                if args.get("sales_window_days") is not None:
                    question = f"{code} 覆盖天数"
                else:
                    question = f"{code} 库存"
            if RANK.fullmatch(t.quote):
                question = f"{code} 库存"
        elif t.tool == "restock":
            if t.gate:
                own_clause = branch_clause
            else:
                # Include trailing modifier in the same sentence (e.g. "测算补货，目标是14天" when quote="测算补货")
                # while stopping at sentence/clause separators.
                rest_suffix = self.question.partition(t.quote)[2]
                own_clause = local + re.split(r"[；;。！？?\n]|另外|然后|再查|再看", rest_suffix)[0]
            question = self._bind_restock_parameters(t, args, question, code, own_clause)
        elif t.tool in {"sales", "ads", "profit", "sql"}:
            own_clause = branch_clause if t.gate else local
            question = self._bind_sales_like_window(t, args, question, own_clause)
            if t.tool == "sales" and re.search(r"要不要补|补货|断货|备货|滞销", t.quote):
                if not code:
                    raise ValueError("请指定需要核对的商品。")
                days_prefix = f"近{args['sales_window_days']}天 " if args.get("sales_window_days") else ""
                question = f"{code} {days_prefix}销量"
            if t.tool == "sql":
                args["query_mode"] = "nl2sql"
        else:
            args.pop("_stock_metric", None)
            args.pop("_stock_window_source", None)

        args["question"] = question
        self.codes[t.id] = code
        self.bound_args[t.id] = dict(args)
        return args
