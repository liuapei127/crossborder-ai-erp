"""Join booked amounts to authorized sources. Never send customer free text to the planner."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256

from sqlalchemy import select

from app.domains.finance_rma.profit import ZERO, check_access
from app.domains.sales_ads.service import AdReport, DEMO_END, ratio
from app.models.entities import (
    AdCampaign, AdDailyFact, FinancialTransaction as Tx, Refund, ReturnOrder, SalesOrder, SalesOrderItem,
)

AD = "get_profit_ad_evidence"
REFUND = "get_profit_refund_evidence"
ORDER = "get_profit_order_evidence"
MODULES = {AD: "ads", REFUND: "rma", ORDER: "sales"}
FACTORS = {"ad_spend": AD, "refund": REFUND, "revenue": ORDER, "cogs": ORDER, "platform_fee": ORDER}
REASONS = {"size_mismatch": "尺寸不符", "packaging_damaged": "包装破损", "quality_defect": "质量问题",
           "not_as_described": "描述不符", "buyer_remorse": "买家改变主意", "cancel_refund": "取消退款",
           "refund_only_exception": "仅退款", "unknown": "其他或待核"}


def _entries(db, user, row, tool):
    check_access(user, row["store_id"])
    user.require_module_access(MODULES[tool])
    end = date.fromisoformat(row["as_of"])
    start = end - timedelta(days=row["days"] - 1)
    return start, list(db.scalars(select(Tx).where(
        Tx.store_id == row["store_id"], Tx.sku_id == row["sku_id"], Tx.currency == row["currency"],
        Tx.txn_type.in_([f for f, t in FACTORS.items() if t == tool]),
        Tx.txn_date.between(start - timedelta(days=row["days"]), end),
    ).order_by(Tx.txn_date, Tx.id)))


def _scope(model, row):
    return model.store_id == row["store_id"], model.currency == row["currency"]


def fingerprint(db, user, row, tool):
    """Recheck only the relevant source columns, without re-running a planner tool."""
    start, entries = _entries(db, user, row, tool)
    refs = [tx.ref_id for tx in entries]
    digest = sha256()
    for tx in entries:
        digest.update(repr((tx.id, tx.ref_id, tx.ref_type, tx.amount, tx.txn_date)).encode())
    if tool == AD:
        statements = [
            select(AdDailyFact.id, AdDailyFact.campaign_id, AdDailyFact.attribution_window,
                   AdDailyFact.spend, AdDailyFact.attributed_sales, AdDailyFact.fact_date)
            .where(*_scope(AdDailyFact, row), AdDailyFact.sku_id == row["sku_id"],
                   AdDailyFact.fact_date.between(start-timedelta(days=row["days"]),date.fromisoformat(row["as_of"])))
            .order_by(AdDailyFact.id),
            select(AdCampaign.id, AdCampaign.ad_type).where(*_scope(AdCampaign,row),
                   AdCampaign.sku_id == row["sku_id"]).order_by(AdCampaign.id)]
    elif tool == REFUND:
        statements = [
            select(Refund.id, Refund.return_id, Refund.status, Refund.order_id, Refund.refund_type, Refund.sku_id)
            .where(*_scope(Refund,row), Refund.id.in_(refs)).order_by(Refund.id),
            select(ReturnOrder.id, ReturnOrder.reason_category, ReturnOrder.warehouse_id, ReturnOrder.order_id)
            .where(ReturnOrder.store_id == row["store_id"], ReturnOrder.sku_id == row["sku_id"],
                   ReturnOrder.id.in_(select(Refund.return_id).where(*_scope(Refund,row), Refund.id.in_(refs))))
            .order_by(ReturnOrder.id)]
    else:
        statements = [
            select(SalesOrder.id, SalesOrder.order_no, SalesOrderItem.ordered_qty, SalesOrderItem.unit_price)
            .join(SalesOrderItem, SalesOrderItem.order_id == SalesOrder.id)
            .where(*_scope(SalesOrder,row), SalesOrderItem.sku_id == row["sku_id"],
                   SalesOrder.id.in_(refs)).order_by(SalesOrderItem.id)]
    for stmt in statements:
        for record in db.execute(stmt):
            digest.update(repr(tuple(record)).encode())
    return digest.hexdigest()


def ad_evidence(db, user, row):
    start, entries = _entries(db, user, row, AD)
    facts = {f.id: (f, c) for f, c in db.execute(
        select(AdDailyFact, AdCampaign).join(AdCampaign, AdCampaign.id == AdDailyFact.campaign_id)
        .where(*_scope(AdDailyFact, row), *_scope(AdCampaign, row),
               AdDailyFact.sku_id == row["sku_id"], AdCampaign.sku_id == row["sku_id"],
               AdDailyFact.id.in_([x.ref_id for x in entries])))}
    buckets = defaultdict(lambda: [ZERO, ZERO, ZERO, ZERO])
    used, unmatched = set(), []
    for tx in entries:
        pair = facts.get(tx.ref_id)
        if (tx.ref_type != "ad_daily_fact" or not pair or tx.ref_id in used
                or pair[0].fact_date != tx.txn_date or pair[0].spend != tx.amount):
            unmatched.append(tx.id)
            continue
        f, c = pair
        used.add(f.id)
        bucket = buckets[c.id, c.ad_type, f.attribution_window]
        offset = 0 if tx.txn_date >= start else 2
        bucket[offset] += f.spend
        bucket[offset+1] += f.attributed_sales
    groups, notes, actions, gaps = [], [], [], []
    cur = row["currency"]
    if unmatched:
        gaps.append(f"{len(unmatched)} 条广告流水未匹配，不能归因至活动")
    for (cid, kind, window), (spend, sales, prior, prev_sales) in sorted(buckets.items()):
        acos, previous = ratio(spend, sales, 100), ratio(prior, prev_sales, 100)
        groups.append(dict(campaign_id=cid, ad_type=kind, window=window, spend=str(spend),
                           attributed_sales=str(sales), prev_spend=str(prior), prev_sales=str(prev_sales),
                           acos_pct=acos, prev_acos_pct=previous, roas=ratio(sales, spend)))
        change = "归因销售额非正，ACOS 不可比" if None in (acos, previous) else f"ACOS {previous:.2f}% → {acos:.2f}%"
        notes.append(f"{kind} {cid}（{window}）花费 {prior} → {spend} {cur}，归因销售 {prev_sales} → {sales} {cur}，{change}")
        if not unmatched and acos is not None and previous is not None and acos > previous:
            actions.append("review_campaign_conversion")
    # The V2.14 reporting overlay is valid only for its own complete week.
    supplement = []
    if row["as_of"] == str(DEMO_END) and row["days"] == 7:
        report = AdReport(db, user, row["store_id"], sku_code=row["sku_code"])
        if report.end == DEMO_END:
            reported = {(v["campaign_id"], v["attribution_window"]): Decimal(str(v["spend"]))
                        for v in report.campaign_rows(False) if v["currency"] == cur}
            booked = {(cid, win): vals[0] for (cid, _, win), vals in buckets.items()}
            for key in sorted(set(reported) | set(booked)):
                if reported.get(key, ZERO) != booked.get(key, ZERO):
                    supplement.append(dict(campaign_id=key[0], window=key[1],
                                           reported=str(reported[key]) if key in reported else None,
                                           matched=str(booked[key]) if key in booked else None))
                    gaps.append(f"{key[0]} {key[1]} 报表花费 {reported.get(key, '无记录')}，账本匹配 "
                                f"{booked.get(key, '无记录')} {cur}，分列待核，未调整利润")
    if gaps:
        actions.append("reconcile_ad_spend")
    return dict(groups=groups, supplemental=supplement, gaps=gaps, actions=list(dict.fromkeys(actions)),
                refs=sorted(used)[:30], note="；".join(notes[:5]) or "无可匹配广告活动")


def refund_evidence(db, user, row):
    start, entries = _entries(db, user, row, REFUND)
    refunds = {r.id: r for r in db.scalars(select(Refund).where(
        *_scope(Refund, row), Refund.status == "refunded", Refund.id.in_([x.ref_id for x in entries])))}
    returns = {r.id: r for r in db.scalars(select(ReturnOrder).where(
        ReturnOrder.store_id == row["store_id"], ReturnOrder.sku_id == row["sku_id"],
        ReturnOrder.id.in_([x.return_id for x in refunds.values() if x.return_id])))}
    amounts = defaultdict(lambda: ZERO)
    numbers = defaultdict(set)
    refs, missing = set(), 0
    for tx in entries:
        rf = refunds.get(tx.ref_id)
        if (tx.ref_type != "refund" or not rf or
                (rf.refund_type != "cancel_refund" and rf.sku_id != row["sku_id"])):
            missing += 1
            continue
        reason = rf.refund_type
        if reason == "return_refund":
            ret = returns.get(rf.return_id)
            if not ret or ret.order_id != rf.order_id:
                missing += 1
                continue
            if ret.warehouse_id:
                user.require_warehouse_access(ret.warehouse_id)
            reason = ret.reason_category
            refs.add(ret.return_no)
        key = ("current" if tx.txn_date >= start else "previous", reason if reason in REASONS else "unknown")
        amounts[key] += tx.amount
        numbers[key].add(rf.refund_no)
        refs.add(rf.refund_no)
    groups = [dict(period=k[0], reason=k[1], count=len(numbers[k]), amount=str(amounts[k]))
              for k in sorted(amounts, key=lambda k: (k[0], -amounts[k], k[1]))]
    count = sum(g["count"] for g in groups if g["period"] == "current")
    notes = [f"{'本期' if g['period']=='current' else '上期'}{REASONS[g['reason']]} {g['count']} 笔 "
             f"{g['amount']} {row['currency']}" for g in groups]
    actions = []
    if not missing and Decimal(row["effects"]["refund"]) < 0:
        for reason, code in [("size_mismatch", "verify_listing_dimensions"),
                             ("packaging_damaged", "check_packaging")]:
            if amounts["current", reason] > amounts["previous", reason]:
                actions.append(code)
        if count and not actions:
            actions.append("review_refunds")
    return dict(groups=groups, refund_count=count, refs=sorted(refs)[:30], actions=actions,
                gaps=[f"{missing} 条退款流水未匹配已确认原单"] if missing else [],
                note=f"本期已核实 {count} 笔退款。" + "；".join(notes))


def order_evidence(db, user, row):
    start, entries = _entries(db, user, row, ORDER)
    lines = defaultdict(list)
    for line, number in db.execute(select(SalesOrderItem, SalesOrder.order_no)
            .join(SalesOrder, SalesOrder.id == SalesOrderItem.order_id)
            .where(*_scope(SalesOrder, row), SalesOrderItem.sku_id == row["sku_id"],
                   SalesOrder.id.in_([x.ref_id for x in entries if x.ref_type == "sales_order"]))):
        lines[line.order_id].append((line, number))
    amounts, refs, seen = defaultdict(lambda: ZERO), set(), set()
    for tx in entries:
        key = (tx.txn_date >= start, tx.ref_id)
        seen.add(key)
        amounts[key, tx.txn_type] += tx.amount
    if any(tx.ref_type != "sales_order" for tx in entries) or any(
        not lines[oid] or sum(line.ordered_qty * line.unit_price for line, _ in lines[oid]) != amounts[(now, oid), "revenue"]
        for now, oid in seen
    ) or len({oid for _, oid in seen}) != len(seen):
        return dict(note="订单行与收入无法逐单核平", gaps=["不拆分量价影响"], refs=[], actions=[])
    groups = {}
    for flag, period in ((False, "previous"), (True, "current")):
        selected = [pair for now, oid in seen if now == flag for pair in lines[oid]]
        qty = sum(line.ordered_qty for line, _ in selected)
        refs.update(number for _, number in selected)
        totals = {k: Decimal(v) for k, v in row["periods"][period].items()}
        if not qty:
            return dict(note="无可比销量", gaps=["不拆分量价影响"], refs=[], actions=[])
        groups[period] = dict(qty=qty, price=ratio(totals["revenue"], qty), unit_cost=ratio(totals["cogs"], qty),
                              fee_pct=ratio(totals["platform_fee"], totals["revenue"], 100))
    old, new = groups["previous"], groups["current"]
    splits = {}
    for name in ("revenue", "cogs"):
        prior = Decimal(row["periods"]["previous"][name])
        volume = round((new["qty"] - old["qty"]) * prior / old["qty"], 2)
        if name == "cogs":
            volume = -volume
        splits[name] = dict(volume=str(volume), unit=str(Decimal(row["effects"][name]) - volume))
    note = (f"销量 {old['qty']} → {new['qty']} 件，均价 {old['price']} → {new['price']}，"
            f"单位成本 {old['unit_cost']} → {new['unit_cost']} {row['currency']}。"
            f"收入的销量/价格影响 {splits['revenue']['volume']}/{splits['revenue']['unit']}，"
            f"成本的销量/单位成本影响 {splits['cogs']['volume']}/{splits['cogs']['unit']} {row['currency']}")
    return dict(groups=groups, splits=splits, note=note, refs=sorted(refs)[:30], gaps=[],
                actions=["review_order_costs"] if any(Decimal(row["effects"][k]) < 0
                                                    for k in ("cogs", "platform_fee", "revenue")) else [])
