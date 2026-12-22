"""Scope, read and explain one SKU at one store. Never issue a mutation or draft."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
import re
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai import chat_history
from app.ai.memory import append_session_turn
from app.ai.registry import tool_registry
from app.ai.runtime.budget import ExecutionBudget
from app.ai.runtime.goals import extract_restock_target_days, extract_sales_windows, has_unparseable_restock_target
from app.ai.runtime.runner import verify_user_scope
from app.ai.schemas import (
    AIScenarioResponse, CopilotRecord, CopilotRecordList, EvidenceItem, FindingItem,
    GraphStepTrace, RecommendationItem,
)
from app.core.security import UserContext, scheduled_user
from app.domains.catalog.service import CatalogScope
from app.domains.finance_rma.profit import LABELS as PROFIT_LABELS
from app.domains.procurement import markets
from app.domains.procurement.service import decision_day
from app.models.entities import Listing, SKU, Store, Warehouse

from .demo import normalize_period
from .intent_ir import IntentIR
from .ir_binder import _merge
from .ir_sql_binder import _check_sku, _scope
from .metrics import PERIOD
from .planning import GUIDANCE, sku_codes, warehouse_ids


@dataclass(frozen=True)
class BoundDiagnosticRequest:
    status: Literal["ready", "clarify", "fallback"]
    kind: Literal["comprehensive", "what_if"] | None = None
    sku_code: str | None = None
    store_id: str | None = None
    warehouse_id: str | None = None
    sales_window_days: int = 7
    domains: tuple[str, ...] = ()
    budget_change_pct: float | None = None
    sales_uplift_pcts: tuple[float, ...] = ()
    question: str = ""
    clarify_message: str = ""
    sources: dict[str, str] = field(default_factory=dict)


_TOOLS = {
    "profit": "get_profit_breakdown", "ads": "get_ad_metrics",
    "stock": "get_sku_inventory", "restock": "get_replenishment_calculation",
}
_LABELS = {"profit": "贡献利润归因", "ads": "广告投放", "stock": "FBA 库存覆盖", "restock": "补货测算"}
_REVIEW = {
    "restock": ("去采购复核", "procurement", "restock"),
    "ads": ("去广告核对", "ads", "campaigns"),
    "profit": ("去利润明细", "finance", "profit"),
    "stock": ("去分仓库存", "inventory", "balances"),
}
_STOP = "建议暂缓加预算，先核实下一批货的可售日与断货缺口"
_PROFIT_NOTE = "贡献利润未计入头程、仓储及管理费，不等同于最终净利润；广告花费已计入贡献利润，不重复扣减。"
_RESTOCK_NOTE = ("补货建议量（7 天销量 / 30 天目标覆盖 / 15 天头程）用于解决未来周期采购需求，"
                 "不等同于眼前断货空窗缺口；本轮仅只读测算，未创建草稿。")
_SIM_NOTE = "历史广告归因销售额不能直接当作新增销售额；缺少增量订单转化弹性与单件广告前边际贡献，不编造利润预测。"
_CHANGE = re.compile(
    r"(?P<subject>日销量?|预算|假设|如果)[^%％，。；!?！？]{0,12}?"
    r"(?P<direction>增加|提高|上涨|上调|提升|减少|下降|下调|降低|涨|增|加|提|降|减|[+-])"
    r"(?P<values>[+-]?\d+(?:\.\d+)?[%％](?:(?:和|与|、|或|及|,|，)[+-]?\d+(?:\.\d+)?[%％])*)"
)


def _allowed(user: UserContext) -> dict[str, bool]:
    money = user.can_view_money
    cost = money and user.can_view_cost
    access = user.can_access_module
    return {
        "profit": cost and (access("finance") or (user.role == "pm" and access("ai_workbench"))),
        "ads": money and access("ads"),
        "stock": access("inventory") and (user.role == "admin" or bool(user.allowed_warehouse_ids)),
        "restock": cost and access("procurement") and user.role in {"admin", "buyer", "approver"},
    }


def _changes(question, assumptions):
    # An explicit edit in the current turn takes precedence over inferred assumptions.
    for text in (question, "，".join(assumptions)):
        changes = {"budget": [], "sales": []}
        for match in _CHANGE.finditer(re.sub(r"\s+", "", text)):
            segment = match.string[match.start():match.start("direction")]
            key = "budget" if "预算" in segment else "sales"
            sign = -1 if match["direction"] in {"减少", "下降", "下调", "降低", "降", "减", "-"} else 1
            for token in re.findall(r"[+-]?\d+(?:\.\d+)?", match["values"]):
                value = float(token) if token.startswith(("+", "-")) else sign * float(token)
                if value not in changes[key]:
                    changes[key].append(value)
        if changes["budget"] or changes["sales"]:
            return changes
    return None


def _scenario(changes):
    budgets, sales = changes["budget"], changes["sales"]
    if any(not -90 < value <= 200 for value in budgets + sales):
        raise ValueError("请将变动幅度设在 (-90%, +200%] 内，日销必须保持为正。")
    if len(budgets) > 1 or any(value > 100 for value in budgets):
        raise ValueError("请一次指定一个预算变动幅度，大于 -90% 且不超过 +100%；日销假设范围为 (-90%, +200%]。")
    if sales:
        return None, tuple(dict.fromkeys([0.0, *sales]))
    pct = budgets[0]
    return pct, (0.0, -10.0, -20.0) if pct < 0 else (0.0, 10.0, 20.0)


def _store_for_sku(db, user, code):
    catalog = CatalogScope(db, user)
    ids = db.scalars(select(Listing.store_id).join(SKU, SKU.id == Listing.sku_id).where(
        SKU.sku_code == code, Listing.store_id.in_(catalog.stores)
    ).distinct().limit(2)).all()
    if not ids:
        raise ValueError("当前授权店铺没有该商品的刊登记录，请核对商品和站点。")
    if len(ids) > 1:
        raise ValueError("该商品在多个授权站点有刊登，请指定目标站点（如美国站或英国站）以开展综合诊断，避免跨币种混算。")
    return ids[0]


def _entities(db, user, ir, question, params, previous, sources):
    current = _scope(db, user, ir, params, question, sources)
    code, store, wh = (current[k] for k in ("sku_code", "store_id", "warehouse_id"))
    if previous is not None:
        old_code, old_store, old_wh = (previous.get(k) for k in ("sku_code", "store_id", "warehouse_id"))
        if not isinstance(old_code, str) or not old_code or (code and code != old_code):
            raise ValueError("请先为本轮商品重新进行综合诊断，再修改试算假设。")
        if not code:
            code, sources["sku_code"] = old_code, "previous_turn"
        if not store and old_store:
            store, sources["store_id"] = old_store, "previous_turn"
        if not wh and old_wh and store == old_store:
            wh, sources["warehouse_id"] = old_wh, "previous_turn"
        if any(value is not None and (not isinstance(value, str) or not value.strip()) for value in (store, wh)):
            raise ValueError("上轮诊断范围不完整，请重新指定商品和店仓。")
        if store:
            user.require_store_access(store)
        if wh:
            user.require_warehouse_access(wh)
        code = _check_sku(db, user, code, store)
    if not code:
        raise ValueError("请提供一个明确的内部 SKU（例如 SKU-A100）和目标站点，以便开展跨模块综合诊断。")
    if not store:
        store, sources["store_id"] = _store_for_sku(db, user, code), "catalog"
    user.require_store_access(store)
    if wh:
        warehouse = db.get(Warehouse, wh)
        shop = db.get(Store, store)
        if not warehouse or not shop or not markets.serves(warehouse, [shop]):
            raise ValueError("所选仓库不服务目标店铺，请核对仓库和站点。")
    return code, store, wh


def _days(ir, question, params, previous, domains, sources):
    page = params.get("sales_window_days")
    if page is not None and type(page) is not int:
        raise ValueError("请使用整数指定统计天数。")
    days = _merge("sales_window_days", page, [ir.sales_window_days], sources)
    targets = extract_restock_target_days(question) if "restock" in domains else []
    if "restock" in domains:
        tool_registry.validate_parameters(
            _TOOLS["restock"], target_cover_days=ir.target_cover_days, extra_targets=tuple(targets),
            unparseable_target=has_unparseable_restock_target(question),
        )
    windows = set(extract_sales_windows(question))
    windows.update(int(n) for n in PERIOD.findall(normalize_period(question)) if int(n) not in targets)
    if len(windows) > 1 or (windows and days is not None and days not in windows):
        raise ValueError("请为综合诊断指定一个一致的统计周期，并区分补货目标覆盖天数。")
    if days is None and windows:
        days, sources["sales_window_days"] = windows.pop(), "question"
    if days is None and previous is not None and "days" in previous:
        days, sources["sales_window_days"] = previous["days"], "previous_turn"
        if type(days) is not int:
            raise ValueError("上轮统计周期已失效，请重新诊断。")
    if days is None:
        days = 7
    if type(days) is not int or not 1 <= days <= 30:
        raise ValueError("综合诊断仅支持 1 至 30 天的统计周期。")
    if "stock" in domains:
        tool_registry.validate_parameters(_TOOLS["stock"], sales_window_days=days, metric="coverage_days")
    return days


def bind_diagnostic_ir(
    db: Session, user: UserContext, ir: IntentIR, *, question: str, params: dict[str, Any],
    last: dict[str, Any] | None = None,
) -> BoundDiagnosticRequest:
    """Resolve references and capabilities only. No ERP tools or cached balances."""
    if ir.is_write_request:
        return BoundDiagnosticRequest("clarify", clarify_message=(
            "综合诊断与情景试算仅支持只读分析，未创建草稿或修改预算。请通过下方业务复核入口人工确认。"))
    if params.get("query_mode"):
        return BoundDiagnosticRequest("fallback")
    previous = last.get("demo_scope") if isinstance(last, dict) else None
    changes = None
    if (isinstance(previous, dict) and previous.get("domain") == "diagnostic"
            and ir.task_kind in {"followup", "hypothetical_calc", "diagnostic"}):
        changes = _changes(question, ir.assumptions)
    domains = tuple(d for d in _TOOLS if d in ir.domains)
    multiple = len(ir.sku_codes) > 1 or len(ir.product_names) > 1 or len(sku_codes(question)) > 1
    if changes:
        if (("scope" in last and last["scope"] != chat_history.scope_key(user))
                or last.get("session_id", params.get("session_id")) != params.get("session_id")
                or last.get("user_id", user.user_id) != user.user_id):
            return BoundDiagnosticRequest("clarify", clarify_message="上轮诊断已失效，请按当前身份和权限重新诊断。")
        user.require_module_access("inventory")
        domains = ("stock",)
    elif (ir.task_kind not in {"diagnostic", "fact_query"} or len(domains) < 2 or multiple
          or ir.has_condition or ir.condition_threshold_days is not None or ir.group_by
          or ir.top_n is not None or ir.filters or GUIDANCE.search(question)):
        return BoundDiagnosticRequest("fallback")
    if ir.ambiguities or multiple:
        return BoundDiagnosticRequest("clarify", clarify_message="请明确一个商品、目标站点和本次诊断的条件。")
    allowed = _allowed(user)
    if not any(allowed[d] for d in domains):
        raise PermissionError("当前岗位无权查看所请求的跨模块经营数据。")
    if user.role != "admin" and not user.allowed_store_ids:
        raise PermissionError("当前账号没有授权店铺。")
    try:
        sources = {}
        prior = previous if changes else None
        code, store, wh = _entities(db, user, ir, question, params, prior, sources)
        days = _days(ir, question, params, prior, domains, sources)
        budget_pct, uplifts = _scenario(changes) if changes else (None, ())
        return BoundDiagnosticRequest(
            "ready", kind="what_if" if changes else "comprehensive", sku_code=code,
            store_id=store, warehouse_id=wh, sales_window_days=days, domains=domains,
            budget_change_pct=budget_pct, sales_uplift_pcts=uplifts, question=question, sources=sources,
        )
    except ValueError as exc:
        return BoundDiagnosticRequest("clarify", clarify_message=str(exc))


def _number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _date(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _rows(result, bound):
    for row in result.get("items") or ():
        if (row.get("sku_code", bound.sku_code) == bound.sku_code
                and row.get("store_id", bound.store_id) == bound.store_id
                and row.get("days", bound.sales_window_days) == bound.sales_window_days):
            yield row


@dataclass
class _Report:
    bound: BoundDiagnosticRequest
    lines: list[str] = field(default_factory=list)
    evidence: list[EvidenceItem] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    critical: list[str] = field(default_factory=list)
    trace: list[GraphStepTrace] = field(default_factory=list)

    def gap(self, text):
        if text not in self.missing:
            self.missing.append(text)

    def fact(self, domain, metric, value, unit, as_of, period, note, *, currency=None, warehouse=None):
        key = f"E{len(self.evidence) + 1}"
        formula = domain == "simulation"
        self.evidence.append(EvidenceItem(
            evidence_id=key, scope=f"{self.bound.sku_code}@{warehouse or self.bound.store_id}",
            source_type="formula" if formula else "domain_tool",
            source_id="what_if_simulation" if formula else _TOOLS[domain],
            metric=metric, value=float(value) if isinstance(value, Decimal) else value,
            unit=unit, currency=currency, as_of=str(as_of or "日期待核"),
            time_range=str(period or "周期待核"), calculation_note=note,
        ))
        return key


def _profit(report, result):
    for row in _rows(result, report.bound):
        cur = row.get("currency")
        amount = _number(row.get("contribution_profit"))
        period = row.get("recent_range") or result.get("recent_range")
        if not cur or amount is None or row.get("comparable") is False:
            report.gap("贡献利润归因（" + "、".join(row.get("issues") or ["金额、币种或可比依据不足"]) + "）")
            continue
        stamp = row.get("as_of") or result.get("as_of")
        note = "销售净收入 - COGS - 平台费用 - 广告费用 - 退款。" + _PROFIT_NOTE
        key = report.fact("profit", "贡献利润", amount, "金额", stamp, period, note, currency=cur)
        line = f"[{key}] 利润周期 {period or '待核'}，贡献利润 {amount:.2f} {cur}"
        previous = _number(row.get("prev_contribution_profit"))
        if previous is not None:
            change = amount - previous
            delta = report.fact("profit", "贡献利润变化", change, "金额", stamp, period,
                                f"本期减上期（{row.get('prev_range') or '上期日期待核'}），同币种比较。", currency=cur)
            line += f"，上期 {previous:.2f} {cur}，变化 {change:+.2f} {cur} [{delta}]"
        impacts = []
        for field_name, effect in (row.get("effects") or {}).items():
            value = _number(effect)
            if field_name in PROFIT_LABELS and value:
                impacts.append((PROFIT_LABELS[field_name], value))
        for label, value in sorted(impacts, key=lambda pair: -abs(pair[1]))[:2]:
            effect_id = report.fact("profit", f"{label}对利润变化的影响", value, "金额", stamp, period,
                                    "取自同店铺、同币种的两期入账差额，费用增长按负向影响展示。", currency=cur)
            line += f"，{label}影响 {value:+.2f} {cur} [{effect_id}]"
        report.lines.append(line + "。")


def _ads(report, result):
    groups = defaultdict(list)
    for row in _rows(result, report.bound):
        groups[row.get("currency"), row.get("attribution_window")].append(row)
    sources = "、".join(result.get("sources") or [])
    basis = f"含演示数据（{sources}）" if sources else "广告日报"
    period, stamp = result.get("date_range"), result.get("as_of")
    for (cur, window), rows in groups.items():
        values = [(_number(r.get("spend")), _number(r.get("attributed_sales"))) for r in rows]
        if not cur or not window or any(None in pair for pair in values):
            report.gap("广告投放（币种、归因窗口或汇总金额不完整）")
            continue
        spend, sales = (sum(column) for column in zip(*values))
        note = f"{basis}，归因窗口 {window}。同店铺、同币种、同窗口先汇总再计算 ACOS。"
        cost_key = report.fact("ads", "广告花费", spend, "金额", stamp, period, note, currency=cur)
        sales_key = report.fact("ads", "广告归因销售额", sales, "金额", stamp, period, note, currency=cur)
        line = (f"[{cost_key}][{sales_key}] 广告周期 {period or '待核'}，归因窗口 {window}，"
                f"花费 {spend:.2f} {cur}，归因销售额 {sales:.2f} {cur}，{basis}。")
        if sales > 0:
            acos = spend * 100 / sales
            ratio = report.fact("ads", "ACOS", round(acos, 2), "%", stamp, period,
                                note + "花费合计 / 归因销售额合计 × 100%。", currency=cur)
            line += f" ACOS {acos:.2f}% [{ratio}]。"
        else:
            report.gap(f"ACOS（{cur} · {window} 归因销售额非正，无法计算）")
        report.lines.append(line)


def _inventory_window(bound):
    return bound.sales_window_days if bound.sales_window_days in (7, 14, 30) else 7


def _fba_rows(result, bound, user):
    for row in _rows(result, bound):
        if row.get("stock_pool") != "B_FBA":
            continue
        wid = row.get("warehouse_id")
        if not wid:
            matches = warehouse_ids(row.get("warehouse_code") or "")
            wid = next(iter(matches)) if len(matches) == 1 else None
        if not wid or (bound.warehouse_id and wid != bound.warehouse_id):
            continue
        user.require_warehouse_access(wid)
        if row.get("sales_window_days", _inventory_window(bound)) != _inventory_window(bound):
            continue
        yield row


def _rate(row):
    # balances() rounds recent_daily_sales to two decimals. The complete demand sample
    # preserves the exact ratio, even when the displayed coverage has one decimal.
    qty, days = _number(row.get("demand_qty")), _number(row.get("sales_window_days"))
    if row.get("demand_issues"):
        return None
    if qty is not None and days and days > 0:
        return qty / days
    return _number(row.get("recent_daily_sales"))


def _stock(report, result, user):
    bound = report.bound
    for row in _fba_rows(result, bound, user):
        wh = row.get("warehouse_code") or row["warehouse_id"]
        today = _date(row.get("business_day") or result.get("business_day")) or decision_day()
        through = row.get("sales_through") or result.get("as_of") or "待核"
        period = f"库存业务日 {today}，近 {_inventory_window(bound)} 天销量截至 {through}"
        available, inbound = _number(row.get("available")), _number(row.get("inbound"))
        cover, rate, eta = _number(row.get("cover_days")), _rate(row), _date(row.get("inbound_eta"))
        precise = available / rate if available is not None and rate and rate > 0 else None
        if cover is None:
            cover = precise
        ids, parts = [], []
        for label, value, unit, note in (
            ("FBA 可用库存", available, "件", "在手减预留、次品与待检，不含在途。"),
            ("在途", inbound, "件", f"预计到仓 {eta or '待核'}，到仓不等于可售。"),
            ("日均销量", rate, "件/天", "同仓有效销量除以样本天数。"),
            ("现货覆盖", cover, "天", "仅用 FBA 可用库存除以日均销量，不含在途。"),
        ):
            if value is None:
                report.gap(f"{wh} {label}（数据不足）")
                continue
            ids.append(report.fact("stock", label, value, unit, today, period, note, warehouse=wh))
            parts.append(f"{label} {value:.2f} {unit}" if label == "日均销量" else f"{label} {value:g} {unit}")
        risk = cover is not None and cover < 7
        if inbound and inbound > 0:
            parts.append(f"预计到仓 {eta or '待核'}")
            if not eta or eta <= today or cover is None:
                report.gap(f"{wh} 售罄前能否到仓（请核对到仓和上架日期）")
            else:
                gap = Decimal((eta - today).days) - (precise if precise is not None else cover)
                if gap > 0:
                    risk = True
                    parts.append(f"预计售罄早于到仓，缺口约 {gap:.2f} 天")
                else:
                    parts.append("预计可覆盖到计划到仓日，未计上架等待")
        if risk:
            report.critical.extend(ids)
        report.lines.append(f"{''.join(f'[{key}]' for key in ids)} {wh} · {period}，" + "，".join(parts) + "。")


def _restock(report, result):
    bound = report.bound
    if (result.get("sku_code", bound.sku_code) != bound.sku_code
            or (result.get("selling_store_ids") and bound.store_id not in result["selling_store_ids"])):
        report.gap("补货测算（返回范围不匹配）")
        return
    blocks = list(result.get("blocks") or [])
    if (result.get("demand_scope") or {}).get("resolved") is False:
        blocks.append("需求范围未确定")
    if blocks:
        report.gap("补货测算受限（" + "、".join(dict.fromkeys(blocks)) + "）")
        return
    qty = _number(result.get("recommended_qty"))
    if qty is None:
        report.gap("补货测算（缺少可核实的建议数量）")
        return
    stamp = result.get("data_as_of") or result.get("decision_date")
    period = f"截至 {stamp or '待核'}，近 7 天销量 / 30 天目标覆盖 / 15 天头程"
    key = report.fact("restock", "补货建议量", qty, "件", stamp, period, _RESTOCK_NOTE)
    line = f"[{key}] 补货测算截至 {stamp or '待核'}，建议采购 {qty:g} 件"
    amount, currency = _number(result.get("estimated_amount")), result.get("currency")
    if amount is not None and currency:
        money = report.fact("restock", "预计采购金额", amount, "金额", stamp, period,
                            "按补货工具的采购成本口径估算，尚未下单。", currency=currency)
        line += f"，预计 {amount:.2f} {currency} [{money}]"
    report.lines.append(line + "，待采购复核。")


def _simulate(report, result, user):
    bound = report.bound
    rows = list(_fba_rows(result, bound, user))
    rates, quantities = [_rate(row) for row in rows], [_number(row.get("available")) for row in rows]
    dates = {row.get("sales_through") or result.get("as_of") for row in rows}
    if (not rows or len(dates) != 1 or any(q is None or q < 0 for q in quantities)
            or any(r is None or r < 0 for r in rates) or sum(rates) <= 0):
        report.gap("缺少同一截止日的 FBA 可用库存或有效正日销，无法推演覆盖天数，请核对商品、仓库和销量样本。")
        return False
    available, daily = sum(quantities), sum(rates)
    base = available / daily
    wh = "、".join(row.get("warehouse_code") or row["warehouse_id"] for row in rows)
    today = _date(rows[0].get("business_day") or result.get("business_day")) or decision_day()
    period = f"库存业务日 {today}，近 {_inventory_window(bound)} 天销量截至 {dates.pop() or '待核'}"
    qty_key = report.fact("stock", "FBA 可用库存", available, "件", today, period, "本轮重新读取，不含在途。", warehouse=wh)
    rate_key = report.fact("stock", "基准日均销量", daily, "件/天", today, period, "按有效销量样本计算，试算前不取整。", warehouse=wh)
    pct = bound.budget_change_pct
    if pct is not None:
        label = "上调" if pct > 0 else "下调" if pct < 0 else "不变"
        report.lines.append(f"预算{label} {pct:+g}% 仅为假设，未修改预算。日销变化单独设定，不预设等比例增长。")
    report.lines.extend([
        f"[{qty_key}][{rate_key}] {wh} · {period}。可用 {available:g} 件，基准日销 {daily:.4f} 件。",
        "", "| 日销假设 | 日销（件） | 覆盖（天） | 较基准（天） | 依据 |",
        "|---|---:|---:|---:|---|",
    ])
    for change in bound.sales_uplift_pcts:
        factor = 1 + Decimal(str(change)) / 100
        new_daily = daily * factor
        cover = available / new_daily
        label = f"{change:+g}%" if change else "不变"
        key = report.fact("simulation", f"日销{label}的覆盖天数", round(cover, 2), "天", today, period,
                          f"可用库存 /（基准日销 × {factor}），与基准相差 {cover - base:+.2f} 天。", warehouse=wh)
        report.lines.append(f"| {label} | {new_daily:.2f} | {cover:.2f} | {cover - base:+.2f} | [{key}] |")
    report.lines.extend(["", "可继续修改假设，例如“把日销假设改成涨 15%”。"])
    report.notes.append(_SIM_NOTE)
    return True


def _read(report, db, user, budget, domain):
    bound = report.bound
    args = dict(db=db, user=user, sku_code=bound.sku_code, store_id=bound.store_id)
    if domain in {"profit", "ads"}:
        args["days"] = bound.sales_window_days
        if domain == "ads":
            args["metrics_only"] = True
    else:
        args["warehouse_id"] = bound.warehouse_id
        if domain == "stock":
            args["sales_window_days"] = _inventory_window(bound)
        else:
            user.require_scenario("smart_replenishment")
    name = _TOOLS[domain]
    budget.consume_read()
    try:
        result = tool_registry.invoke(name, **args)
    except (TimeoutError, ConnectionError):
        report.gap(f"{_LABELS[domain]}（工具超时或连接中断）")
        report.trace.append(GraphStepTrace(node=f"tool:{name}", status="timeout", summary=report.missing[-1]))
        return None
    finally:
        verify_user_scope(db, user, load_user=scheduled_user)
    if result is None:
        report.gap(f"{_LABELS[domain]}（工具未返回可核实的数据）")
        report.trace.append(GraphStepTrace(node=f"tool:{name}", status="partial", summary=report.missing[-1]))
        return None
    report.trace.append(GraphStepTrace(node=f"tool:{name}", summary=f"已读取{_LABELS[domain]}"))
    return result


def _review_links(user, bound):
    allowed = _allowed(user)
    items = [
        CopilotRecord(module=module, tab=tab, title=title, ref_id=bound.sku_code,
                      store_id=bound.store_id, detail=f"{bound.sku_code} · {bound.store_id} · 人工核对")
        for domain, (title, module, tab) in _REVIEW.items()
        if allowed[domain] and user.can_access_module(module)
    ]
    return CopilotRecordList(heading="业务复核入口", items=items, supplement=True) if items else None


def _answer(report, user, status):
    bound = report.bound
    simulation = bound.kind == "what_if"
    title = "日销与覆盖天数试算" if simulation else "综合经营诊断"
    lead = _STOP + "。" if report.critical else ""
    lines = [f"【演示数据】{lead}{bound.sku_code} · {bound.store_id} · {title}", *report.lines]
    findings, actions = [], []
    if report.critical:
        reason = "FBA 可售覆盖不足 7 天，或当前库存预计无法维持到下一批到仓。到仓后还需确认上架时间。"
        findings.append(FindingItem(title="P0 · 断货风险", severity="high", detail=reason,
                                    sku_code=bound.sku_code, evidence_ids=report.critical))
        actions.append(RecommendationItem(action=_STOP, priority="P0", rationale=reason,
                                          requires_approval=True, evidence_ids=report.critical))
    if report.missing:
        lines.append("未核实：" + "；".join(report.missing) + "。")
    missing = list(report.missing)
    limits = [*report.missing, *report.notes]
    if report.critical:
        limits.insert(0, "P0 复核约束：" + _STOP + "。")
    if simulation and status == "answered":
        missing.extend(["增量订单转化弹性", "单件广告前边际贡献"])
    stamps = sorted({e.as_of for e in report.evidence if e.as_of})
    suggestions = []
    if report.evidence and _allowed(user)["stock"]:
        suggestions = ["如果预算增加 20% 呢？", "对比日销涨 10% 和 25%", "把日销假设改成涨 15%"]
    return AIScenarioResponse(
        scenario="global_copilot", agent_id="Agent 10", owner="core", route="diagnostic",
        answer_mode="decision", answer_status=status, summary="\n".join([*lines, *report.notes]),
        evidence=report.evidence, findings=findings, recommendations=actions, missing_items=missing,
        limitations=limits, data_as_of="、".join(stamps) or "待核实",
        confidence=0.9 if status == "answered" else 0.5 if report.evidence else 0,
        model_used="local-diagnostic", graph_trace=report.trace, follow_up_questions=suggestions,
        record_list=_review_links(user, bound) if report.evidence else None,
    )


def run_diagnostic(
    db: Session, user: UserContext, bound: BoundDiagnosticRequest, *,
    params: dict[str, Any], budget: ExecutionBudget,
) -> AIScenarioResponse:
    """Only execute validated requests. Missing permissions never produce synthetic zeroes."""
    if (bound.status != "ready" or bound.kind not in {"comprehensive", "what_if"}
            or not bound.sku_code or not bound.store_id):
        raise ValueError("请先明确诊断商品和目标店铺。")
    user.require_store_access(bound.store_id)
    if bound.warehouse_id:
        user.require_warehouse_access(bound.warehouse_id)
    simulation = bound.kind == "what_if"
    domains = ("stock",) if simulation else tuple(d for d in _TOOLS if d in bound.domains)
    allowed = _allowed(user)
    if not any(allowed[d] for d in domains):
        raise PermissionError("当前岗位无权查看所请求的跨模块经营数据。")
    if simulation and (not bound.sales_uplift_pcts or any(not -90 < x <= 200 for x in bound.sales_uplift_pcts)):
        raise ValueError("请核对日销假设范围 (-90%, +200%]。")
    report = _Report(bound)
    status = "answered"
    verify_user_scope(db, user, load_user=scheduled_user)
    stop = None
    for domain in domains:
        label = _LABELS[domain]
        if not allowed[domain]:
            report.gap(f"{label}（当前岗位无权查看）")
            continue
        if not stop:
            if budget.time_exhausted():
                stop = "时间预算耗尽"
            elif budget.reads_exhausted():
                stop = "读取次数已达上限"
            if stop:
                report.trace.append(GraphStepTrace(node="budget_guard", status="partial", summary=stop))
        if stop:
            report.gap(f"{label}（{stop}）")
            continue
        result = _read(report, db, user, budget, domain)
        if result is None:
            continue
        before = len(report.evidence), len(report.missing)
        if simulation:
            if not _simulate(report, result, user):
                status = "clarify"
        elif domain == "profit":
            _profit(report, result)
        elif domain == "ads":
            _ads(report, result)
        elif domain == "stock":
            _stock(report, result, user)
        else:
            _restock(report, result)
        if before == (len(report.evidence), len(report.missing)):
            report.gap(f"{label}（所选范围没有可核实的记录）")
    if not simulation:
        if "profit" in domains:
            report.notes.append(_PROFIT_NOTE)
        if "restock" in domains:
            report.notes.append(_RESTOCK_NOTE)
        else:
            report.notes.append("本轮仅只读分析，未创建草稿或修改预算。")
    if report.missing and status != "clarify":
        status = "partial"
    answer = _answer(report, user, status)
    if params.get("session_id") and answer.evidence:
        append_session_turn(
            user.user_id, user.role, params["session_id"], question=bound.question, answer="",
            scope=chat_history.scope_key(user), sku_code=bound.sku_code, warehouse_id=bound.warehouse_id,
            demo_scope=dict(domain="diagnostic", sku_code=bound.sku_code, store_id=bound.store_id,
                            warehouse_id=bound.warehouse_id, days=bound.sales_window_days,
                            data_as_of=answer.data_as_of),
        )
    return answer
