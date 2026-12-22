"""Render measured facts directly. A classifier cannot generate amounts or change decisions."""

import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from app.domains.inventory.demand import arrival
from app.domains.procurement.service import decision_day
from app.ai.schemas import CopilotRecord, CopilotRecordList, CopilotStock, StockMetric
from .planning import LOW_COVER, SELLING_OUT, STOCK_AGE, STOCK_RISK


def profit_explanation(groups):
    """Summarize only a single reconciled comparison. Do not mix currencies or infer intent."""
    if len(groups) != 1:
        return ""
    group = groups[0]
    if not group.get("comparable") or group.get("simulation") or not group.get("effects"):
        return ""
    delta = Decimal(group["delta"])
    if delta >= 0 or Decimal(group["residual"]) != 0:
        return ""
    changes = {
        "ad_spend": "广告费增加", "refund": "退款增加", "cogs": "商品成本增加",
        "platform_fee": "平台费增加", "revenue": "销售净收入减少",
    }
    unit = {"USD": "美元", "GBP": "英镑"}.get(group["currency"], group["currency"])
    effects = sorted((Decimal(v), k) for k, v in group["effects"].items() if k in changes and Decimal(v) < 0)
    if not effects:
        return ""
    top = "、".join(f"{changes[k]} {abs(v):.2f} {unit}" for v, k in effects[:2])
    return f"{group['sku_code']} 的贡献利润比上期少了 {abs(delta):.2f} {unit}，主要因为{top}。"


def ad_totals(rows):
    totals = defaultdict(lambda: [Decimal(0), Decimal(0), 0])
    for row in rows:
        key = (row["store_id"], row["currency"], row["attribution_window"])
        totals[key][0] += Decimal(str(row["spend"]))
        totals[key][1] += Decimal(str(row["attributed_sales"]))
        totals[key][2] += 1
    for (store, cur, window), (spend, sales, n) in totals.items():
        if n > 1:
            acos = f"{100 * spend / sales:.2f}%" if sales else "无法计算"
            yield (
                cur,
                f"{store} · {window} · {n} 个活动合计花费 {spend:.2f} {cur}，归因销售额 {sales:.2f} {cur}，ACOS {acos}。",
            )


def coverage_warning(row):
    """Reuse the inventory reader's classification for both list and single-SKU answers."""
    if row.get("stock_pool") != "B_FBA" or row.get("cover_days") is None:
        return ""
    if row.get("risk_tag") == "stockout_critical":
        return "现货覆盖不足 7 天，有断货风险，优先核对补货"
    if row.get("risk_tag") == "low_coverage":
        return "现货覆盖不足 14 天，请关注到货时间"
    return ""


def arrival_note(row, *, concise=False):
    if not row.get("inbound") or row.get("stock_pool") != "B_FBA":
        return ""
    if (not row.get("inbound_eta") or not row.get("demand_qty") or not row.get("sales_window_days")
            or row.get("available") is None or row.get("cover_days") is None):
        return "缺少到仓日期或有效销量，无法判断是否赶得上。"
    today = decision_day()
    rate = row["demand_qty"] / row["sales_window_days"]
    timing = arrival(today, date.fromisoformat(str(row["inbound_eta"])[:10]), row["available"], rate)
    gap = timing["stockout_gap_days"]
    if gap is None:
        return "到仓日期已到或逾期，请先确认实收与上架。"
    label = f"预计赶不上，缺口约 {gap:g} 天" if gap > 0 else "预计能覆盖到计划到仓日"
    basis = "" if concise else f"按 {today} 业务日及近 {row['sales_window_days']} 天销量估算，"
    return f"{basis}{label}，未计上架等待。"


def sellout_note(row):
    if (row.get("stock_pool") != "B_FBA" or row.get("cover_days") is None
            or not row.get("demand_qty") or not row.get("sales_window_days") or row.get("available") is None):
        return ""
    if row["available"] <= 0:
        return "当前无可售库存。"
    # Use the unrounded demand rate. The displayed coverage is rounded to tenths.
    days = row["available"] * row["sales_window_days"] // row["demand_qty"]
    today = decision_day()
    if not 0 <= days <= (date.max - today).days:
        return ""
    return f"按近期销量预计 {today + timedelta(days=int(days))} 售罄。"


def stock_display(row, age=False, *, timing_in_lead=False, active_metric=None, window_source=None):
    local = row.get("stock_pool") == "A_LOCAL"
    cover = None if local else row.get("cover_days")
    outlook = ""
    if not local:
        if cover is None:
            issues = "、".join(dict.fromkeys(row.get("demand_issues") or []))
            outlook = (issues or "近期开单量为零或缺少有效销量") + "，暂时无法估算可售天数。"
        else:
            outlook = sellout_note(row)
        if not timing_in_lead and cover is not None:
            outlook += arrival_note(row, concise=True)
        if row.get("risk_tag") == "stockout_critical":
            outlook += "请尽快核实到仓和上架时间。" if row.get("inbound") else "请优先核对补货计划。"
    return CopilotStock(
        product=row.get("sku_title") or row["sku_code"], warehouse=row.get("warehouse_name") or row["warehouse_code"],
        available=row.get("available"), inbound=row.get("inbound"), eta=str(row["inbound_eta"]) if row.get("inbound_eta") else None,
        cover=cover, local=local, age=row.get("avg_age_days") if age else None,
        risk=row.get("risk_tag") or "unknown", outlook=outlook,
        sales_through=row.get("sales_through"), window=row.get("sales_window_days") or 7,
        business_day=str(decision_day()), active_metric=active_metric,
        window_source=window_source if row.get("sales_window_days") else "unknown",
    )


def stock_lead(rows, focus="available"):
    """Summarize just the displayed balances. A warehouse can serve several stores."""
    codes = {r["sku_code"] for r in rows}
    if not rows:
        return ""
    if len(codes) > 1:
        urgent = {r["sku_code"] for r in rows if r.get("risk_tag") == "stockout_critical"}
        return f"查到 {len(codes)} 款商品、{len(rows)} 条分仓记录。" + (
            f"其中 {len(urgent)} 款有断货风险。" if urgent else "")
    if len({r["warehouse_code"] for r in rows}) != len(rows):
        return "同仓库存按店铺列示，避免重复合计。"
    fba = [r for r in rows if r.get("stock_pool") == "B_FBA"]
    def total(items, field):
        if any(r.get(field) is None for r in items):
            return "待核实"
        return f"{sum(r[field] for r in items)} 件"
    parts = [f"{len(rows)} 个仓库可用库存合计 {total(rows, 'available')}" if len(rows) > 1
             else f"可用库存 {total(rows, 'available')}"]
    if fba and len(fba) < len(rows):
        parts.append(f"其中 FBA 可售 {total(fba, 'available')}")
    transit = f"在途 {total(rows, 'inbound')}"
    parts.insert(0 if focus == "inbound" else len(parts), transit)
    if focus == "cover":
        if len(fba) == 1:
            days = fba[0].get("cover_days")
            parts.insert(0, f"FBA 现货预计还能卖 {days} 天" if days is not None else "缺少有效销量，无法估算现货覆盖天数")
        elif all(row.get("stock_pool") == "A_LOCAL" for row in rows):
            parts.insert(0, "国内中转，现货覆盖不适用")
        elif len(fba) > 1:
            parts.insert(0, "现货覆盖天数按 FBA 仓分别列示")
    if focus == "age":
        if len(rows) > 1:
            parts.insert(0, "平均库龄按仓分别列示")
        else:
            age = rows[0].get("avg_age_days")
            parts.insert(0, f"平均库龄 {age} 天" if age is not None else "平均库龄未知")
    timing = arrival_note(fba[0], concise=True) if focus == "timing" and len(fba) == 1 else ""
    return timing + "，".join(parts) + "。"


AD_LIMIT = "归因销售额不等于利润。仅凭 ACOS 无法判定盈亏，历史花费不代表未来可节省金额。调整预算或否词需人工审批，本次未执行。"

_STOCK_FOCUS = {
    StockMetric.AVAILABLE: "available", StockMetric.COVERAGE_DAYS: "cover",
    StockMetric.INBOUND: "inbound", StockMetric.AVERAGE_AGE: "age",
}


def bounded_summary(state, stock_summary, stock_facts):
    status = state.get("answer_status")
    if state.get("intent") == "permission_denied" or (state.get("success") is False and status not in {"refused", "clarify"}):
        status = "denied"
    missing = list(dict.fromkeys(state.get("missing_items") or []))
    notes = list(dict.fromkeys(state.get("limitations") or []))
    trace = list(state.get("graph_trace") or [])
    if status in {"denied", "refused", "clarify"}:
        # A terminal guard cannot be overridden by results from an earlier step.
        message = {"denied": "当前授权不允许展示查询结果。", "refused": "无法执行该请求。",
                   "clarify": "请先补充查询条件。"}[status]
        return dict(answer_status=status, summary="【演示数据】" + message, confidence=0.0,
                    record_list=None, evidence=[], limitations=notes, missing_items=missing, graph_trace=trace)
    outputs = state.get("tool_outputs", {})
    inv = outputs.get("get_sku_inventory")
    ad = outputs.get("get_ad_metrics")
    q = state["question"]
    lines = []
    records = []
    overview = []
    presented = set()
    stock_notes = []
    evidence = list(state.get("evidence", []))
    partial = status == "partial" or bool(missing)
    as_of = state.get("data_as_of")

    def fact(source, label, value, cur=None, period=None):
        lines.append(value)
        evidence.append(
            dict(
                source_type="domain_tool",
                source_id=source,
                metric=label,
                value=value,
                currency=cur,
                time_range=period,
            )
        )

    if inv is not None:
        rows = inv["items"]
        as_of = inv.get("as_of")
        metric = state.get("stock_metric")
        window_source = state.get("stock_window_source") or "unknown"
        if metric != StockMetric.COVERAGE_DAYS or state.get("sales_window_days") is None:
            window_source = "default"
        focus = _STOCK_FOCUS.get(metric) or (
            "age"
            if STOCK_AGE.search(q) or "库龄" in q
            else "timing"
            if re.search("赶上|来得及|衔接|赶得上", q)
            else "inbound"
            if re.search("在途|来得及|到仓", q)
            else "cover"
            if re.search("撑|够|几天|多久|多少天|断货|卖没|覆盖天数|可售天数", q) or LOW_COVER.search(q) or SELLING_OUT.search(q)
            else "available"
        )
        matched = rows
        selection = inv.get("selection")
        if selection:
            lines.append(selection["heading"])
            overview.append(selection["heading"])
            notes.extend(selection["notes"])
            partial |= selection["partial"]
        if matched or not selection:
            stock = stock_summary(dict(inv, items=matched), focus).removeprefix("【演示数据】")
            lines.append(stock)
            presented.add(stock)
            _, *body = stock.splitlines()
            if matched and not selection:
                overview.append(stock_lead(matched, focus))
            # The stock table supplies the individual sales cutoffs and coverage basis.
            stock_notes = [line for line in body if not line.startswith(("- ", "销量统计截至", "现货覆盖按", "在途总量"))]
        partial |= not rows and not selection
        timing_in_lead = (focus == "timing" and len({r["sku_code"] for r in matched}) == 1
                          and sum(r.get("stock_pool") == "B_FBA" for r in matched) == 1)
        for row in matched:
            detail = stock_facts(row, focus)
            if note := arrival_note(row):
                fact(
                    "get_sku_inventory",
                    f"{row['sku_code']}@{row['warehouse_code']} 到仓覆盖",
                    f"{row['sku_code']} · {row['warehouse_code']} · {note}",
                    period=str(as_of),
                )
                detail += "。" + note
                presented.add(lines[-1])
            records.append(CopilotRecord(module="inventory", tab="balances", ref_id=row["sku_code"],
                store_id=state.get("store_id"),
                warehouse_code=row["warehouse_code"], title=f"{row['sku_code']} · {row['warehouse_code']}",
                detail=detail, stock=stock_display(row, focus == "age", timing_in_lead=timing_in_lead,
                                                   active_metric=metric, window_source=window_source)))
        if focus == "timing" and any(r.get("inbound") and (not r.get("inbound_eta") or not r.get("demand_qty"))
                                     for r in rows if r.get("stock_pool") == "B_FBA"):
            partial = True
        if not selection and (focus == "timing" or "到仓" in q) and not any(r.get("inbound") for r in rows):
            partial = True
            notes.append("未查到有效在途量，无法判断到仓衔接。")
    if ad is not None:
        lines.append(f"广告报表 · {ad['date_range']}，共 {len(ad['items'])} 条活动记录，按店铺、币种和归因窗口分列。")
        overview.append(lines[-1])
        partial |= not ad["items"]
        if len(ad["items"]) > 12:
            notes.append(f"展示前 12 条活动明细，共 {len(ad['items'])} 条。")
        for row in ad["items"][:12]:
            cur = row["currency"]
            ratio = "无法计算" if row["acos_pct"] is None else f"{row['acos_pct']}%"
            change = ""
            if re.search(r"变化|环比|上期|前期|涨跌|趋势", q):
                previous, current = row.get("prev_acos_pct"), row["acos_pct"]
                if previous is None or current is None:
                    change = "两期 ACOS 数据不足，无法比较。"
                else:
                    delta = Decimal(str(current)) - Decimal(str(previous))
                    change = f"前 7 天 ACOS {previous}%，变化 {delta:+.2f} 个百分点。"
            fact(
                "get_ad_metrics",
                row["campaign_id"],
                f"{row['store_id']} · {row['sku_code']} · {row['ad_type']} · {row['attribution_window']}，"
                f"花费 {row['spend']:.2f} {cur}，归因销售额 {row['attributed_sales']:.2f} {cur}，ACOS {ratio}。{change}",
                cur,
                ad["date_range"],
            )
            records.append(CopilotRecord(module="ads", tab="campaigns", ref_id=row["campaign_id"],
                                         store_id=row["store_id"], title=row["campaign_id"], detail=lines[-1]))
        for cur, text in ad_totals(ad["items"]):
            fact("get_ad_metrics", "同口径汇总", text, cur, ad["date_range"])
            overview.append(text)
        for waste in ad.get("zero_conversion", []):
            fact(
                "get_ad_metrics",
                "零成交搜索词",
                f"{waste['campaign_id']} 零成交搜索词 {'、'.join(waste['terms'])}，"
                f"历史花费合计 {waste['spend']:.2f} {waste['currency']}，先核对归因成熟度与相关性。",
                waste["currency"],
                ad["date_range"],
            )
            campaign = next((r for r in ad["items"] if r["campaign_id"] == waste["campaign_id"]), None)
            if campaign:
                records.insert(0, CopilotRecord(module="ads", tab="keywords", ref_id=campaign["sku_code"],
                    store_id=campaign["store_id"], title="零成交搜索词", detail=lines[-1]))
        if ad.get("protected_items"):
            lines.append("样本不足 10 次点击的词继续观察，不建议直接否定。")
        if any(r.get("risk_tag") == "stockout_critical" for r in (inv or {}).get("items", [])):
            lines.append("可售覆盖不足一周，先核对补货与上架节点，暂缓扩大投放。")
        elif re.search("预算|加钱|降投|砍|值吗|烧钱|亏", q):
            lines.append("建议先复核高花费零成交词、商品成本和库存覆盖，再决定是否调预算。")
        if not ad["items"]:
            partial = True
            notes.append("所选范围无可核对的活动报表。")
        notes.append(AD_LIMIT)
    if "get_return_insights" in outputs:
        rma = outputs["get_return_insights"]
        labels = {
            "size_mismatch": "尺寸不符",
            "unclassified": "未分类",
            "packaging_damaged": "包装破损",
            "buyer_remorse": "买家改变主意",
        }
        ranked = sorted(rma["category_distribution"].items(), key=lambda pair: -pair[1])
        counts = "、".join(f"{labels.get(k, k)} {v} 条" for k, v in ranked)
        lines.append(f"已记录 {rma['sample_count']} 条退货样本。" + (counts + "。" if counts else "") + "分类不能直接作为责任认定。")
        overview.append(lines[-1])
        records.extend(state.get("return_records", []))
        if rma["sample_count"] > 10:
            notes.append("列出前 10 条退货样本，其余请到退货单管理查看。")
        partial |= not rma["sample_count"]
    if "get_shipment_eta_risks" in outputs:
        shipments = outputs["get_shipment_eta_risks"]["items"]
        if "延误" in q:
            shipments = [r for r in shipments if (r.get("delay_days") or 0) > 0]
        delayed = sum((r.get("delay_days") or 0) > 0 for r in shipments)
        unknown = sum(r.get("delay_days") is None for r in shipments)
        lines.append(f"匹配的在途头程货件共 {len(shipments)} 票。" + (
            f"其中 {delayed} 票延误，{unknown} 票缺少时效数据。" if shipments else ""))
        overview.append(lines[-1])
        if len(shipments) > 10:
            notes.append("列出前 10 票货件，其余请到物流履约查看。")
        for shipment in shipments[:10]:
            late = shipment.get("delay_days")
            timing = "延误未知" if late is None else f"延误 {max(0, late)} 天"
            text = f"{shipment['sku_code']} · {shipment['qty']} 件 · 预计到仓 {shipment.get('estimated_eta') or '待定'} · {timing}"
            fact("get_shipment_eta_risks", shipment["shipment_no"], f"{shipment['shipment_no']} · {text}")
            records.append(CopilotRecord(module="logistics", tab="tracking", ref_id=shipment["id"],
                                         title=shipment["shipment_no"], detail=text))
    if not lines and not partial:
        return None
    if not lines:
        lines.append("本轮未能完整核实请求的业务数据。")
    if len(outputs.keys() - {"get_ad_metrics", "get_sku_inventory", "get_return_insights", "get_shipment_eta_risks"}):
        partial = True
        notes.append("其他指标未纳入本次汇总，请单独查询。")
    if missing:
        notes.append("未完成项目为" + "、".join(missing) + "。")
    notes = list(dict.fromkeys(notes))
    extra = {}
    if records:
        linked = {r.detail for r in records} | {f"{r.title} · {r.detail}" for r in records}
        other = [line for line in lines if line not in linked and line not in overview and line not in presented]
        extra["record_list"] = CopilotRecordList(heading="\n".join(overview), items=records,
                                                 notes=list(dict.fromkeys(stock_notes + other + notes)))
    return dict(
        **extra,
        summary="【演示数据】" + "\n".join(lines + notes),
        limitations=notes,
        missing_items=missing,
        evidence=evidence,
        model_used="local-verified-facts",
        answer_status="partial" if partial else "answered",
        confidence=0.55 if partial else 0.95,
        data_as_of=str(as_of or decision_day()),
        graph_trace=[
            *trace,
            dict(node="synthesize_answer", status="partial" if partial else "ok",
                 summary="仅列示已核实部分，仍有缺项。" if partial else "按本轮授权数据计算并列示"),
        ],
    )
