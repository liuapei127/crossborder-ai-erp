"""Recommendations use reconciled ledger effects and only the current group's evidence."""
from decimal import Decimal

from app.domains.finance_rma.profit import LABELS
from app.domains.finance_rma.profit_evidence import AD, ORDER, REFUND


GROWTH = {
    "revenue": ("验证销售增长能否持续", "下期对照销量和成交均价。先核实可售库存与单件贡献，再评估扩大投放。"),
    "refund": ("跟踪退款回落能否持续", "若退款回到上期水平，重新测算本期贡献利润，再评估是否增加投入。"),
    "ad_spend": ("验证节省广告费后的转化", "按相同归因窗口复查订单量、广告归因销售额和单件贡献，避免因缩量高估效率。"),
    "cogs": ("确认成本节省能否延续", "分开核对销量与单位成本，确认采购价及结转批次后再评估毛利空间。"),
    "platform_fee": ("验证平台费节省是否稳定", "核对费率、订单结构和结算周期，排除一次性费用冲回。"),
}
DECLINE = {
    "revenue": ("拆分销量与成交价的影响", "对照两期订单件数和成交均价，分别排查缺货、折扣和转化变化。"),
    "refund": ("定位退款增加的订单", "按退款原因归类核对原单，先处理金额影响较大的原因，下期复查同类退款。"),
    "ad_spend": ("复核增量广告费的回报", "先核对广告账单，再按同一归因窗口比较花费和归因销售额，定位低效活动。"),
    "cogs": ("区分销量增长与单位成本上升", "逐批核对采购价和成本结转，确认单位成本上涨后再评估议价空间。"),
    "platform_fee": ("核查平台费变动", "按订单核对收费项目与费率，单列补扣费和异常收费。"),
}


def source_actions(row, tool, fact):
    """Additional choices only when the underlying source reconciled."""
    if fact["gaps"]:
        return fact["actions"]
    effects = {k: Decimal(v) for k, v in row["effects"].items()}
    if tool == ORDER and fact.get("groups"):
        if not any(effects.values()):
            return ["monitor_unit_margin", "test_conversion"]
        if effects["revenue"] > 0 and row["profit_delta"] > 0:
            if fact["groups"]["current"]["qty"] > fact["groups"]["previous"]["qty"]:
                return ["verify_volume_growth", "monitor_unit_margin"]
            return ["monitor_unit_margin"]
    if tool == REFUND and effects["refund"] > 0:
        return ["review_refund_lag", "track_refund_recurrence"]
    if tool == AD and effects["ad_spend"] > 0 and fact.get("groups"):
        return [*fact["actions"], "verify_ad_savings"]
    return fact["actions"]


def ledger_plan(group):
    effects = {k: Decimal(v) for k, v in group["effects"].items()}
    delta = Decimal(group["delta"])
    currency = group["currency"]
    ids = dict(zip(LABELS, group["evidence_ids"], strict=True))
    trend = "上升" if delta > 0 else "下降" if delta < 0 else "持平"
    group["trend"] = trend
    priority = "P0" if delta < 0 else "P1" if delta else "P2"
    if not any(effects.values()):
        return dict(action="监测单件贡献与销量", priority=priority, evidence_ids=list(ids.values()),
                    rationale=f"两期贡献利润均为 {group['current']} {currency}，五项金额均未变化。"
                              "下期按周跟踪单件贡献和退款，若销量稳定而单件贡献下降，优先查成本和平台费。")
    if not delta:
        gain, loss = max(effects, key=effects.get), min(effects, key=effects.get)
        return dict(action=f"防止{LABELS[loss]}继续抵消收益", priority="P1",
                    evidence_ids=[ids[gain], ids[loss]],
                    rationale=f"贡献利润持平，但{LABELS[gain]}影响 {effects[gain]:+.2f}、"
                              f"{LABELS[loss]}影响 {effects[loss]:+.2f} {currency}。{DECLINE[loss][1]}")
    key = (max if delta > 0 else min)(effects, key=effects.get)
    action, check = (GROWTH if delta > 0 else DECLINE)[key]
    impact = effects[key]
    direction = "增加" if (impact > 0) == (key == "revenue") else "减少"
    cause = f"{LABELS[key]}{direction}"
    group["driver"] = cause
    why = f"贡献利润{trend} {abs(delta)} {currency}。{cause}对贡献利润的影响为 {impact:+.2f} {currency}。"
    if Decimal(group["current"]) < 0:
        why += "本期贡献利润为负，先核对单件收支能否覆盖成本。"
        priority = "P0"
    return dict(action=action, priority=priority, evidence_ids=list(ids.values()), rationale=why + check)


def synthesis(groups):
    """Prioritize follow-ups by trend, never by amounts across shops or currencies."""
    if len(groups) < 2:
        return ""
    if (len(groups) == 2 and groups[0]["sku_code"] == groups[1]["sku_code"]
            and groups[0]["store_id"] != groups[1]["store_id"]
            and {g.get("driver") for g in groups} == {"销售净收入增加", "退款减少"}):
        sales = next(g for g in groups if g["driver"] == "销售净收入增加")
        refund = next(g for g in groups if g["driver"] == "退款减少")
        return (f"{sales['sku_code']} 两站贡献利润均上升。先在{sales['store_name']}核对销量和单件贡献，"
                f"再评估能否扩大投放。{refund['store_name']}的改善主要来自退款减少，"
                "先等退货窗口结束，暂不据此上调销量预期。")
    plans = []
    for trend, verb in (("下降", "优先排查"), ("上升", "验证增长来源"), ("持平", "持续监测")):
        matches = [g for g in groups if g.get("trend") == trend]
        if not matches:
            continue
        names = [f"{g['store_name']} {g['sku_code']}（{g.get('driver', '贡献利润持平')}）" for g in matches[:3]]
        plans.append(verb + "：" + "、".join(names) + (f"等 {len(matches)} 组" if len(matches) > 3 else ""))
    if not plans:
        return ""
    if any(not g["comparable"] for g in groups):
        plans.append("其余不可比项目先补齐凭证")
    if len({g["store_id"] for g in groups}) > 1:
        plans.append("分站复核后再决定是否扩大投入，不按跨站金额分配预算")
    return "；".join(plans) + "。"
