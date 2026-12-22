"""Small, permission-bound projections for conversational reads. No generated tool arguments."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select

from app.ai.copilot.conditions import ATOM
from app.ai.copilot.metrics import requested_stores
from app.ai.copilot.observations import stock_level
from app.ai.copilot.phrasing import request_body
from app.ai.copilot.planning import sku_codes, warehouse_ids
from app.ai.copilot.product_context import ProductSet, inspection_groups, read_inventory_group
from app.ai.copilot.stock_selection import (
    HOLD_FIELDS, inspection_expression, inspection_predicate, stock_candidate, strip_display_suffix,
)
from app.ai.registry import tool_registry
from app.ai.schemas import AIScenarioResponse, CopilotRecord, CopilotRecordList
from app.core.security import UserContext
from app.domains.procurement.service import decision_day
from app.models import entities as m


@dataclass(frozen=True)
class Spec:
    key: str
    title: str
    pattern: re.Pattern
    module: str
    cost: bool
    scopes: str


TOOLS: dict[str, Spec] = {}


def reader(key, title, pattern, module, *, cost=False, scopes=""):
    """Only registered readers are callable. 's', 'w', 'p' denote store, warehouse, product."""

    def register(fn):
        spec = Spec(key, title, re.compile(pattern, re.I), module, cost, scopes)
        TOOLS[key] = spec

        @tool_registry.register(
            name="copilot_" + key, owner="core", domain=module or "core", description=title, mode="read_only"
        )
        def read(db, user, question, sku_code=None, store_id=None, warehouse_id=None, ref_ids=None,
                 inspection_set=None):
            if module:
                user.require_module_access(module)
            if cost and not (user.can_view_cost and user.can_view_money):
                raise PermissionError("当前岗位无成本和金额查看权限。")
            ctx = Query(db, user, question, sku_code, store_id, warehouse_id, ref_ids=ref_ids,
                        inspection_set=inspection_set)
            ctx.validate(spec)
            fn(ctx)
            return ctx.result(spec)

        return fn

    return register


@dataclass
class Query:
    db: object
    user: UserContext
    q: str
    sku: str | None
    store: str | None
    wh: str | None
    day: date = field(default_factory=decision_day)
    lines: list = field(default_factory=list)
    evidence: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    records: list[CopilotRecord] = field(default_factory=list)
    partial: bool = False
    product: m.SKU | None = None
    ref_ids: tuple[str, ...] | None = None
    stock_levels: list[dict] = field(default_factory=list)
    inspection_set: ProductSet | None = None
    missing_items: list[str] = field(default_factory=list)

    @property
    def stores(self):
        if self.store:
            return [self.store]
        return [s for s in self.db.scalars(select(m.Store.id)) if self.user.can_access_store(s)]

    @property
    def warehouses(self):
        if self.wh:
            return [self.wh]
        return [w for w in self.db.scalars(select(m.Warehouse.id)) if self.user.can_access_warehouse(w)]

    def validate(self, spec):
        if self.store:
            self.user.require_store_access(self.store)
        if self.wh:
            self.user.require_warehouse_access(self.wh)
        if "s" in spec.scopes and not self.stores:
            raise PermissionError("没有授权店铺。")
        if "w" in spec.scopes and not self.warehouses:
            raise PermissionError("没有授权仓库。")
        for flag, value, label in [
            ("s", self.store, "站点"),
            ("w", self.wh, "仓库"),
            ("p", self.sku, "商品"),
        ]:
            if value and flag not in spec.scopes:
                raise ValueError(f"{spec.title}不支持按{label}筛选，请去掉该条件或改查明细。")
        if self.sku:
            from app.domains.catalog.service import CatalogScope

            self.product = self.db.scalar(select(m.SKU).where(m.SKU.sku_code == self.sku))
            if not self.product:
                raise ValueError("未找到对应商品，请核对内部 SKU。")
            CatalogScope(self.db, self.user).require_sku(self.product)
            if self.store and not self.db.scalar(
                select(m.Listing.id)
                .where(m.Listing.sku_id == self.product.id, m.Listing.store_id == self.store)
                .limit(1)
            ):
                raise ValueError("该商品在所选店铺没有刊登记录。")

    def require_product(self):
        if not self.product:
            raise ValueError("请提供要查询的商品名称或内部 SKU。")
        return self.product

    def fact(self, source, metric, text, *, currency=None, period=None, row=None):
        if len(self.evidence) == 20:
            self.missing("仅展示前 20 项，请缩小查询范围。")
            return
        if row is None:
            self.lines.append(str(text))
        else:
            self.records.append(row)
        self.evidence.append(
            dict(
                source_type="domain_tool",
                source_id=source,
                metric=metric,
                value=str(text),
                currency=currency,
                time_range=period,
            )
        )

    def missing(self, msg):
        self.partial = True
        if msg not in self.notes:
            self.notes.append(msg)

    def preview(self, rows):
        if len(rows) > 10:
            self.notes.append(f"已列出前 10 条，其余 {len(rows) - 10} 条可到对应模块查看。")
        return rows[:10]

    def record(self, source, module, tab, ref_id, title, detail, *, currency=None, store=None, warehouse=None,
               balance=None):
        row = CopilotRecord(module=module, tab=tab, ref_id=ref_id, title=title, detail=detail,
                            currency=currency, store_id=store or self.store, warehouse_code=warehouse)
        before = len(self.records)
        self.fact(source, ref_id, f"{title} · {detail}", currency=currency, row=row)
        if balance is not None and len(self.records) > before:
            self.stock_levels.append(stock_level(balance, inspection=True))

    def result(self, spec):
        if not self.lines and not self.records and not self.partial:
            self.missing("当前授权范围内没有匹配记录，无法确认结果。")
        records = None
        if self.records:
            records = CopilotRecordList(heading="\n".join(self.lines) or f"{spec.title} · 列出 {len(self.records)} 条明细",
                                        items=self.records, notes=self.notes)
        rows = [f"{i}. {row.title} · {row.detail}" for i, row in enumerate(self.records, 1)]
        return AIScenarioResponse(
            record_list=records,
            stock_levels=self.stock_levels,
            scenario="global_copilot",
            agent_id="Agent 10",
            owner="core",
            route="erp_cross_domain",
            summary="【演示数据】" + spec.title + "\n" + "\n".join([*self.lines, *rows, *self.notes]),
            evidence=self.evidence,
            limitations=self.notes,
            missing_items=self.missing_items,
            answer_status="partial" if self.partial else "answered",
            data_as_of=self.day.isoformat(),
            confidence=(0.55 if self.evidence else 0) if self.partial else 0.95,
            model_used="local-business-tools",
            graph_trace=[
                dict(
                    node="tool:copilot_" + spec.key,
                    status="partial" if self.partial else "ok",
                    summary=self.missing_items[0] if self.missing_items else spec.title,
                )
            ],
        )


_HOLD = r"(?:没?有|没|无)?(?:待检|次品|预留)(?:数量|库存|品|量)?(?:(?:为|是|等于|=)[零0])?"
_WHICH = r"(?:哪些|哪几款|哪几个)(?:商品|产品|仓库|SKU)?"
INSPECTION_FOLLOW = re.compile(
    rf"^(?:(?:其中|(?:刚才|上轮|上次|上述)?(?:这些|那些|这批|这组)(?:商品|产品|仓库|SKU)?[里中]?)"
    rf"[，,]?{_WHICH}(?:还|也|同时|都)*|{_WHICH}(?:还|也|同时)+)"
    rf"{_HOLD}(?:(?:和|以及|及|或者?|、|并且|且|同时){_HOLD})*(?:呢|呀|啊|吗)?[？?。！!]*$", re.I
)
INSPECTION_REFRESH = re.compile(
    r"(?:重新|再)?按(?:上次|上轮|刚才|原来)的?(?:待检|库存)?(?:筛选)?条件(?:重新|再)?(?:查|查询|筛选)(?:一遍|一下)?[。？?]?"
)
_QUANTITY_FOLLOW = re.compile(
    rf"^(?:(?:其中|上述|(?:刚才|上轮|上次)?(?:这些|那些|这批|这组))(?:商品|产品|仓库|SKU)?[里中]?[，,]?"
    rf"(?:{_WHICH})?(?:还|也|同时|都)*|{_WHICH}(?:还|也|同时)+|还有|仍有)"
    r"(?:只看|筛选|有|没有|无|仍有)*(?=次品|待检|预留|在途|可用|可售|库存)", re.I
)


def inspection_quantity_reference(question):
    """Keep explicit comparisons on a referenced set ahead of aggregate SQL."""
    text = strip_display_suffix(request_body(question))
    return bool(_QUANTITY_FOLLOW.match(text) and ATOM.search(text))


def inspection_reference(question):
    """Identify a fixed-set request before interpreting individual quantities."""
    text = strip_display_suffix(re.sub(r"\s+", "", request_body(question)))
    return bool(INSPECTION_FOLLOW.fullmatch(text) or inspection_quantity_reference(text))


def inspection_refresh_question(prior):
    """Reapply a standalone predicate, never replay a template from a nested selection."""
    rule = prior.get("inspection_rule")
    if (not prior.get("inspection_pairs") or not rule
            or not (rule.get("expression") or rule.get("fields"))
            or any(name not in HOLD_FIELDS for name in rule.get("fields", []))):
        raise ValueError("上次没有可独立重查的完整待检筛选，请重新说明查询条件。")
    if rule.get("expression"):
        return "只看满足" + rule["expression"] + "的商品"
    joiner = "或" if rule["either"] else "和"
    zeros = rule.get("zero_fields", rule["fields"] if rule["zero"] else [])
    return "只看" + joiner.join(("没有" if name in zeros else "有") + name for name in rule["fields"]) + "库存的商品"


def scope(q, params, previous, *, collection=False):
    stores = requested_stores(q, params.get("store_id"))
    whs = warehouse_ids(q)
    if params.get("warehouse_id"):
        whs.add(params["warehouse_id"])
    codes = sku_codes(q)
    selected = (params.get("sku_code") or "").strip().upper()
    if selected and not (codes and re.search("换|那.*呢", q)):
        codes.add("SKU-" + selected if re.fullmatch(r"A\d{3}", selected) else selected)
    if not collection and inspection_reference(q):
        prior = previous.get("demo_scope") or {}
        filters = prior.get("filters")
        if (prior.get("domain") != "inspection" or not isinstance(filters, dict)
                or not filters or not prior.get("inspection_pairs")):
            raise ValueError("上轮待检清单缺失、已过期或不完整，请重新查询后再筛选。")
        for key, values in (("store_id", stores), ("warehouse_id", whs), ("sku_code", codes)):
            if filters.get(key) is not None and not isinstance(filters[key], str):
                raise ValueError("原筛选条件已失效，请重新查询待检库存。")
            if filters.get(key):
                values.add(filters[key])
    if max(len(stores), len(whs), len(codes)) > 1:
        raise ValueError("请一次选择一个商品、店铺和仓库，核对文字与所选条件是否一致。")
    if re.search(r"日本|德国|加拿大|法国|澳洲|澳大利亚|[日德法加澳]站|[日德法加澳]仓", q):
        raise ValueError("请核对可查询的站点或仓库。")
    sku = next(iter(codes), None)
    if (
        not sku
        and re.search(r"^(?:那|它|这款|该商品|在途)", q)
        and not re.search(r"哪些|全部|所有|各商品|全店|全局|全站", q)
    ):
        sku = previous.get("sku_code")
    return dict(sku_code=sku, store_id=next(iter(stores), None), warehouse_id=next(iter(whs), None))


@reader("drafts", "待审批草稿", r"(?:AI|采购|补货|广告|待审|待批).*草稿|草稿.*(?:待审|审批|待批)", "")
def drafts(c):
    from app.ai.gateway import _draft_approver, _draft_visible

    purchasing = "采购" in c.q or "补货" in c.q
    c.user.require_module_access("procurement" if purchasing else "ai_workbench")
    _draft_approver(c.user)
    now = datetime.now(timezone.utc)
    items = []
    for d in c.db.scalars(select(m.AIActionDraft).where(m.AIActionDraft.status == "pending_approval")
                          .order_by(m.AIActionDraft.expires_at, m.AIActionDraft.id)):
        if (purchasing or c.user.role == "buyer") and d.action_type != "create_purchase_order":
            continue
        if "广告" in c.q and not d.action_type.startswith("ad_"):
            continue
        if d.expires_at.replace(tzinfo=timezone.utc) >= now and _draft_visible(c.db, c.user, d):
            items.append(d)
    c.fact(
        "ai_action_drafts",
        "待审批且未过期",
        f"当前可见、待审批且未过期的草稿共 {len(items)} 份。",
    )
    for d in c.preview(items):
        module, tab = ("procurement", "drafts") if c.user.role == "buyer" else ("ai_workbench", "approvals")
        expires = d.expires_at.replace(tzinfo=timezone.utc).astimezone(timezone(timedelta(hours=8)))
        c.record("ai_action_drafts", module, tab, d.id, d.title,
                 f"{d.id} · 待审批 · 北京时间 {expires:%Y-%m-%d %H:%M} 到期")
    c.notes.append("不含普通待办和独立的 Listing 审核。")


def _inspection_rows(rows, warehouse, codes, sku=None):
    """Enforce the authorized group again on the fresh inventory response."""
    if codes is None:
        return [row for row in rows if (not sku or row["sku_code"] == sku)
                and (not warehouse or row["warehouse_id"] == warehouse)]
    scoped = [row for row in rows if row["warehouse_id"] == warehouse and row["sku_code"] in codes]
    if not codes or {row["sku_code"] for row in scoped} != codes:
        raise ValueError("上轮商品与仓库的对应关系已变化，请重新查询待检库存。")
    return scoped


@reader(
    "inspection",
    "待检与不可售库存",
    r"待检(?:品|区|库存|数量|有|多少|几件)|(?:多少|还有|剩|库存).*待检|次品库存|预留库存|待检[？?。]?$"
    rf"|{INSPECTION_FOLLOW.pattern}",
    "inventory",
    scopes="swp",
)
def inspection(c):
    predicate = inspection_predicate(c.q)
    expression = inspection_expression(predicate)[1] if predicate.get("expression") else None
    if inspection_quantity_reference(c.q) and not expression:
        raise ValueError("无法确认本轮库存数量条件，请明确指标和数量。")
    if inspection_reference(c.q) and not c.inspection_set:
        raise ValueError("请重新查询待检库存后再筛选。")
    if c.inspection_set:
        groups = inspection_groups(c.db, c.user, c.inspection_set, c.sku, c.store, c.wh)
    else:
        groups = {(c.store, c.wh): None}
    items = []
    visible = set(c.db.scalars(select(m.Listing.sku_id).where(m.Listing.store_id.in_(c.stores))))
    full_scope = not c.store and (c.user.role == "admin" or "*" in c.user.allowed_store_ids)
    for index, ((store, warehouse), codes) in enumerate(groups.items()):
        selection = {"sku_codes": tuple(sorted(codes))} if codes and not c.sku else {"sku_code": c.sku}
        report, stop = read_inventory_group(
            c.db, c.user, nested_first=index == 0, warehouse_id=warehouse,
            store_id=store, decision_date=c.day, **selection,
        )
        if stop:
            gap = f"{stop}，待检库存还有 {len(groups) - index} 组未核实。"
            c.missing_items.append(gap)
            c.missing(gap)
            break
        items.extend(_inspection_rows(report["items"], warehouse, codes, c.sku))

    def quantity(row, key):
        return f"{row[key]} 件" if row.get(key) is not None else "未知"

    for row in items:
        if (not full_scope and row["sku_id"] not in visible) or not c.user.can_access_warehouse(
            row["warehouse_id"]
        ):
            continue
        if expression:
            row = stock_candidate(row, expression)
            if row is None:
                continue
            matches, _ = expression.evaluate(row)
            if matches is None:
                c.missing("部分分仓缺少筛选数量，不能按零库存处理。")
            if not matches:
                continue
        c.record(
            "inventory_balances", "inventory", "balances", row["sku_code"],
            f"{row['warehouse_code']} · {row['sku_code']}",
            f"待检 {quantity(row, 'inspection_hold')}，次品 {quantity(row, 'damaged')}，"
            f"预留 {quantity(row, 'reserved')}，可用 {quantity(row, 'available')}。",
            warehouse=row["warehouse_code"], balance=row,
        )
    if expression and not c.records and items and not c.partial:
        c.fact("inventory_balances", "匹配分仓", "未找到符合条件的分仓库存。")
    if c.records:
        c.notes.append("待检和次品均不计入可用库存。")


@reader(
    "calendar",
    "自然周比较",
    r"(?:上周|这周|本周).*(?:利润|赚|生意|销售|销量)|(?:利润|赚|生意|销售|销量).*(?:本周|这周|上周)",
    "sales",
    scopes="sp",
)
def calendar(c):
    from collections import defaultdict
    from datetime import timedelta

    from app.domains.sales_ads.service import SOLD

    profit = bool(re.search("利润|赚", c.q))
    if profit:
        c.user.require_module_access("finance")
        if not c.user.can_view_cost or not c.user.can_view_money:
            raise PermissionError("当前岗位无权查看利润。")
    if not c.user.can_view_money:
        raise PermissionError("当前岗位无金额查看权限。")
    start = c.day - timedelta(days=c.day.weekday())
    previous = start - timedelta(days=7)
    T, O, L = m.FinancialTransaction, m.SalesOrder, m.SalesOrderItem
    if profit:
        stmt = select(T.store_id, T.currency, T.txn_date, T.txn_type, T.amount).where(
            T.store_id.in_(c.stores),
            T.txn_date.between(previous, c.day),
            T.txn_type.in_(["revenue", "cogs", "platform_fee", "ad_spend", "refund"]),
        )
        if c.product:
            stmt = stmt.where(T.sku_id == c.product.id)
    else:
        stmt = (
            select(O.store_id, O.currency, O.order_date, L.ordered_qty, L.unit_price)
            .join(L, L.order_id == O.id)
            .where(O.store_id.in_(c.stores), O.order_date.between(previous, c.day), O.status.in_(SOLD))
        )
        if c.product:
            stmt = stmt.where(L.sku_id == c.product.id)
    days = defaultdict(dict)
    for sid, cur, day, kind, amount in c.db.execute(stmt):
        value = (
            (amount if kind == "revenue" else -amount)
            if profit
            else (kind if "销量" in c.q else kind * amount)
        )
        group = days[sid, cur]
        group[day] = group.get(day, 0) + value
    for (sid, cur), group in days.items():
        end = max(group)
        if end < start:
            c.missing(f"{sid} {cur} 本周尚无可比数据。")
            continue
        n = (end - start).days + 1
        week = [start + timedelta(days=i) for i in range(n)]
        last = [d - timedelta(days=7) for d in week]
        if any(d not in group for d in week + last):
            c.missing(f"{sid} {cur} 有缺日，不能按零补齐。")
            continue
        before, after = sum(group[d] for d in last), sum(group[d] for d in week)
        metric = "已入账贡献利润" if profit else "销量" if "销量" in c.q else "订单销售额"
        unit = "件" if metric == "销量" else cur
        c.day = min(c.day, end)
        c.record(
            "financial_transactions" if profit else "sales_orders",
            "finance" if profit else "sales", "profit" if profit else "orders", c.sku or "",
            f"{sid} {c.sku or ''} {metric}",
            f"上周同期 {previous} 至 {last[-1]} 为 {before:.2f} {unit}，"
            f"本周 {start} 至 {end} 为 {after:.2f} {unit}，变化 {after - before:+.2f} {unit}。",
            currency=cur, store=sid,
        )
    c.notes.append("按演示业务日所在自然周，从周一至最新有记录日与上周同星期比较。")
    if profit:
        c.notes.append(
            "贡献利润 = 销售净收入 − 商品成本 − 平台费用 − 广告费用 − 退款。未扣头程、仓储与管理费，不等于净利润。"
        )
