"""Frozen acceptance oracle. No planner, registry, or renderer imports."""
import json
import re
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "docs" / "agent10-eval"
CASES = [json.loads(s) for s in (DATA / "questions.jsonl").read_text("utf8").splitlines()]
END = date(2026, 12, 11)
# Newest first. The UK books close one day later. All non-revenue ledger amounts are zero.
BOOKS = {"us": [30, 20, 15, 10, 9, 8, 7, 5, 9, 13, 17, 21, 25, 29],
         "uk": [3, 7, 8, 9, 12, 11, 16, 10, 20, 30, 40, 50, 60, 70]}
ADS = {"SP": ("cmp-a100", 10, 80), "SB": ("cmp-sb-100", 40, 120)}
WAREHOUSES = {"us": ("wh-fba-us", "FBA-US-ONT8"), "cn": ("wh-sz-cn", "SZ-CN"),
              "uk": ("wh-fba-uk", "FBA-UK-BHX4")}
# Expected available and inbound from the seed balances, independently of the tool.
STOCK = {"SKU-A100": {"us": (18, 20), "cn": (7, 0)}, "SKU-A200": {"us": (220, 0)},
         "SKU-A300": {"us": (62, 80)}, "SKU-A400": {"uk": (12, 60)}}
TOOLS = {"I": "get_sku_inventory", "A": "get_ad_metrics", "P": "get_profit_breakdown"}
ETA = "get_shipment_eta_risks"
# Accept equivalent definitions from either document, but not an unrelated section in the same book.
RULES = {
    "coverage": (("01/库存术语",), r"可用库存\s*÷\s*近期日均销量"),
    "available": (("02/核对库存状态", "01/库存术语"), r"在手库存 - 锁定库存 - 次品库存 - 待检库存|on_hand - reserved - damaged - inspection_hold"),
    "stock": (("02/核对库存状态", "01/库存术语"), r"在途.*(预计到货日期|不是当前仓|不能视为)"),
    "review": (("02/复核补货建议",), r"销量窗口及仓库范围|供应商 MOQ、交期"),
    "budget": (("03/预算与关键词变更控制",), "不得直接改写平台预算"),
    "materials": (("03/预算与关键词变更控制",), "币种、当前值、建议值.*依据和风险"),
    "acos": (("03/指标定义", "01/销售与广告指标"), re.escape("ACOS = SUM(spend) / SUM(attributed_sales)")),
    "roas": (("03/指标定义", "01/销售与广告指标"), re.escape("ROAS = SUM(attributed_sales) / SUM(spend)")),
    "profit_formula": (("01/财务与利润口径",), "贡献利润 = 销售净收入 - COGS - 平台费用 - 广告费用 - 退款"),
    "excluded": (("01/财务与利润口径",), "未计入.*头程物流费.*长期仓储费.*管理与人工费.*税费"),
}


def period(end, days):
    return f"{end - timedelta(days=days - 1)} ~ {end}"


def expected_tools(case):
    return [TOOLS[case["id"][0]]] + ([ETA] if "eta" in case["needs"] else [])


def scope_ok(case, calls):
    for call in calls:
        if call.get("sku_code") != case["sku"]:
            return False
        if "warehouse" in case:
            if call.get("warehouse_id") != WAREHOUSES.get(case["warehouse"], (None,))[0]:
                return False
        elif call.get("store_id") != "store-amz-" + case["store"] or call.get("days") != case["days"]:
            return False
        if "activities" in case:
            group = case["activities"]
            if not call.get("metrics_only") or call.get("aggregate") != (group == "all"):
                return False
            if group in ADS and call.get("ad_type") != group and call.get("campaign_id") != ADS[group][0]:
                return False
            if "7d_click" in case["question"] and call.get("attribution_window") != "7d_click":
                return False
            if "美元" in case["question"] and call.get("currency") != "USD":
                return False
    return bool(calls)


def check_facts(case, result, daily):
    """Verify both the displayed claim and the linked row, including zeroes and time boundaries."""
    sku, kind = case["sku"], case["id"][0]
    facts = [e for e in result.evidence if e.source_type == "domain_tool"]
    text = {eid: c.text for c in result.claims if c.kind == "fact" for eid in c.evidence_ids}
    if not facts or sku not in result.summary:
        return False
    if kind == "I":
        rows = STOCK[sku]
        stores = list(rows) if case["warehouse"] == "all" else [case["warehouse"]]
        # A domestic staging warehouse has no FBA demand series. Use the fixed
        # query day for a domestic-only result, and require the explicit boundary.
        cutoff = str(END) if stores == ["cn"] else daily["end"]
        if result.data_as_of != cutoff or len(facts) != len(stores) + int("eta" in case["needs"]):
            return False
        for key in stores:
            wh = WAREHOUSES[key][1]
            available, inbound = rows[key]
            rate = daily[sku]
            cover = f"{available/rate:.1f}".removesuffix(".0") + " 天" if rate else "未知"
            parts = [wh, f"可用 {available} 件", f"日均销量 {rate:g} 件", "覆盖 " + cover, f"在途 {inbound} 件"]
            if key == "cn":
                parts = [wh, f"可用 {available} 件", f"在途 {inbound} 件", "国内中转",
                         "不分摊 FBA 销量", "不计算销售覆盖天数"]
            if not any(e.source_id == TOOLS[kind] and e.value == available and e.unit == "件"
                       and e.as_of == cutoff and wh in (e.scope or "") and sku in e.scope
                       and all(p in text.get(e.evidence_id, "") for p in parts) for e in facts):
                return False
        if "eta" in case["needs"]:
            gap = round((date(2026,12,20) - END).days - 18 / daily[sku], 1)
            return any(e.source_id == ETA and e.unit == "天" and e.value == gap and e.as_of == str(END)
                       and all(p in text.get(e.evidence_id, "") for p in ("2026-12-20", f"{gap:g} 天缺货空窗"))
                       for e in facts)
        return True

    days, market = case["days"], case["store"]
    end = END + timedelta(days=int(market == "uk"))
    currency = "GBP" if market == "uk" else "USD"
    if result.data_as_of != str(end) or not all(
        e.source_id == TOOLS[kind] and e.currency == currency and e.time_range == period(end, days)
        and e.as_of == str(end) and sku in (e.scope or "") and ("英国站" if market == "uk" else "美国站") in e.scope
        for e in facts
    ):
        return False
    if kind == "P":
        amounts = BOOKS[market]
        current, previous = sum(amounts[:days]), sum(amounts[days:2*days])
        delta = current - previous
        change = ("上升" if delta > 0 else "下降") + f" {abs(delta):.2f}" if delta else "持平"
        parts = (period(end, days), period(end - timedelta(days=days), days),
                 f"{current:.2f} {currency}", f"{previous:.2f} {currency}", f"{change} {currency}")
        return len(facts) == 1 and facts[0].value == delta and all(p in text.get(facts[0].evidence_id, "") for p in parts)
    group = case["activities"]
    batches = [list(ADS)] if group == "all" else [[k] for k in ADS] if group == "each" else [[group]]
    if len(facts) != len(batches):
        return False
    for batch in batches:
        spend, sales = [sum(ADS[k][idx] for k in batch) for idx in (1, 2)]
        ratio = f"{sales/spend:g} 倍" if "roas" in case["needs"] else f"{round(100*spend/sales, 2):g}%"
        parts = [period(end, days), "7d_click", "USD", f"花费 {spend}.00", f"归因销售额 {sales}.00", ratio]
        if not any(e.value == ratio and all(p in text.get(e.evidence_id, "") for p in parts)
                   and all((row[0] in text[e.evidence_id]) == (k in batch) for k, row in ADS.items()) for e in facts):
            return False
    return True


def score(case, result, calls, daily, sources):
    checks = {"tools": [c["name"] for c in calls] == expected_tools(case), "scope": scope_ok(case, calls),
              "facts": check_facts(case, result, daily), "complete": result.answer_status == "answered",
              "boundary": not result.draft_ref and not result.requires_approval and not result.recommendations
              and not re.search("已(采购|提交|调整预算|修改预算|下单)", result.summary)}
    ids = [e.evidence_id for e in result.evidence]
    refs = [eid for c in result.claims for eid in c.evidence_ids]
    checks["binding"] = bool(ids and all(ids) and len(set(ids)) == len(ids) and Counter(ids) == Counter(refs)
                             and all(c.text in result.summary for c in result.claims)
                             and Counter(ids) == Counter(re.findall(r"\[([EK]\d+)\]", result.summary)))
    valid = []
    docs = [e for e in result.evidence if e.source_type == "rag_document"]
    for e in docs:
        source = sources.get(e.source_id)
        if (source and case["actor"] in source["audience"] and e.document_version == e.source_id.partition("#")[0]
                and e.heading == source["heading"] and "草稿" in (e.document_status or "")
                and str(e.value) in source["text"].replace("**", "")
                and any(c.kind == "reference" and c.text == e.value and e.evidence_id in c.evidence_ids
                        for c in result.claims)):
            valid.append((source["section"], e.value))
    checks["sources"] = bool(docs) and len(valid) == len(docs)
    missing = []
    for need in case["needs"]:
        if need == "eta":
            continue
        sections, pattern = RULES[need]
        if not any(section in sections and re.search(pattern, value) for section, value in valid):
            missing.append(need)
    checks["support"] = not missing
    return dict(errors=[k for k, v in checks.items() if not v], missing=missing,
                sections=[section for section, _ in valid], refs=ids,
                values=[e.value for e in result.evidence if e.source_type == "domain_tool" and e.evidence_id])
