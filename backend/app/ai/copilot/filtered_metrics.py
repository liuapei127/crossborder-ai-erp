"""Filter authorized metrics before building records, counts and evidence."""
import re

from app.ai import chat_history
from app.ai.registry import tool_registry
from app.ai.schemas import GraphStepTrace
from app.domains.finance_rma.profit import FORMULA, EXCLUDED
from app.domains.sales_ads.service import keywords

from . import demo, product_context
from .metrics import PERIOD
from .operations import Query, Spec, scope
from .stock_selection import WHICH

DOWN = re.compile("下降|下滑|减少|降低|变少|下跌|跌了|表现不好|走低")
UP = re.compile("上升|增长|上涨|增加|提高|变多|涨了")
LOSS = re.compile("亏损|亏钱|亏本|为负|负利润|赔钱|不赚钱|利润小于0|利润低于0")
NO_ORDERS = re.compile("没(?:有)?(?:出单|成交|转化|订单)|无(?:转化|成交|订单)|零(?:成交|转化|订单)|0单|未出单")


def request(q):
    if re.search("为什么|原因|怎么|分析|诊断|制度|手册|审批|订单利润|利润.*订单|净利润|上架|库存", q):
        return None
    listing = WHICH.search(q) or re.search("列举|筛查|表现不好|的商品|的产品|的活动", q)
    if re.search("广告|投放|搜索词|关键词|ACOS", q, re.I):
        if LOSS.search(q) and not re.search("贡献利润|利润下降", q):
            return "ads", "loss"
        if NO_ORDERS.search(q) and (listing or "词" in q):
            return "ads", "terms" if "词" in q else "campaigns"
        if listing and re.search("ACOS", q, re.I):
            if UP.search(q) or DOWN.search(q):
                return "ads", "up" if UP.search(q) else "down"
            if re.search("偏高|过高|异常|高ACOS", q, re.I):
                return "ads", "high"
        return None
    if not listing or re.search("订单|采购|退款|退货|排名|前[一二三四五六七八九十0-9]", q):
        return None
    if re.search("利润|亏损|盈利|赚钱|亏钱", q):
        if LOSS.search(q):
            return "profit", "loss"
        if re.search("为正|盈利|赚钱", q):
            return "profit", "profit"
        domain = "profit"
    elif "销量" in q or "表现不好" in q:
        domain = "sales"
    else:
        return None
    if DOWN.search(q) or UP.search(q):
        return domain, "down" if DOWN.search(q) else "up"
    if domain == "sales" and re.search("零销量|销量为[零0]|没有销量|没销量", q):
        return domain, "zero"
    return None


def matches(domain, kind, row):
    if domain == "sales":
        now, old = row.get("recent_7d_qty"), row.get("prev_7d_qty")
        if row.get("incomplete") or now is None or old is None:
            return None
        if kind == "zero":
            return now == 0
    elif domain == "profit":
        now, old = row.get("contribution_profit"), row.get("prev_contribution_profit")
        if not row.get("comparable") or now is None or old is None:
            return None
        if kind in ("loss", "profit"):
            return now < 0 if kind == "loss" else now > 0
    else:
        if kind in ("campaigns", "terms"):
            if row.get("orders") is None or row.get("spend") is None:
                return None
            return row["orders"] == 0 and row["spend"] > 0
        if kind == "high":
            return row.get("is_anomalous") if row.get("acos_pct") is not None else None
        now, old = row.get("acos_pct"), row.get("prev_acos_pct")
        if now is None or old is None:
            return None
    return now < old if kind == "down" else now > old


def _record(c, source, domain, kind, row):
    sid, sku, cur = row["store_id"], row["sku_code"], row.get("currency")
    title = f"{sku} · {sid}"
    if domain == "sales":
        now, old = row["recent_7d_qty"], row["prev_7d_qty"]
        c.record(source, "sales", "orders", sku, title, f"本期 {now} 件，上期 {old} 件，变化 {now-old:+} 件", store=sid)
    elif domain == "profit":
        now, old = row["contribution_profit"], row["prev_contribution_profit"]
        c.record(source, "finance", "profit", sku, title,
                 f"{row['recent_range']} · 本期 {now:.2f} {cur}，上期 {old:.2f} {cur}，变化 {now-old:+.2f} {cur}",
                 currency=cur, store=sid)
    elif kind == "terms":
        c.record(source, "ads", "keywords", sku, row["keyword_text"],
                 f"{title} · {row['campaign_id']} · 花费 {row['spend']:.2f} {cur}，{row['clicks']} 次点击，0 单",
                 currency=cur, store=sid)
    else:
        metric = "0 单" if kind == "campaigns" else f"ACOS {row['acos_pct']}%"
        if kind in ("up", "down"):
            metric += f"，上期 {row['prev_acos_pct']}%"
        c.record(source, "ads", "campaigns", row["campaign_id"], row.get("campaign_name") or row["campaign_id"],
                 f"{title} · {row['attribution_window']} · 花费 {row['spend']:.2f} {cur}，{metric}",
                 currency=cur, store=sid)


def answer(db, user, params, q, mode):
    domain, kind = mode
    module = "finance" if domain == "profit" else domain
    user.require_module_access(module)
    if domain == "ads" and not user.can_view_money:
        raise PermissionError("当前岗位无权查询广告金额。")
    if domain == "profit" and not (user.can_view_money and user.can_view_cost):
        raise PermissionError("当前岗位无权查询贡献利润。")
    args = scope(q, params, {})
    c = Query(db, user, q, args["sku_code"], args["store_id"], args["warehouse_id"])
    if c.wh:
        raise ValueError("该指标按店铺和商品统计，不能按仓库筛选。")
    if domain == "ads" and kind == "loss":
        raise ValueError("当前没有按广告活动分摊的商品成本、平台费和退款，无法判定哪些活动亏损。"
                         "可以查询“哪些广告活动有花费但没有订单？”或“哪些商品贡献利润为负？”")
    if DOWN.search(q) and UP.search(q):
        raise ValueError("请分别查询上升和下降的记录。")
    periods = {int(n) for n in PERIOD.findall(demo.normalize_period(q))}
    if params.get("sales_window_days"):
        periods.add(params["sales_window_days"])
    days = next(iter(periods), 7)
    if len(periods) > 1 or not 1 <= days <= 30 or re.search("昨天|今天|上周|本周|本月|上月|截至|截止", q):
        raise ValueError("请指定一个近 1 至 30 天的统计周期。")
    if domain == "ads" and (days != 7 or (kind == "terms" and periods)):
        raise ValueError("活动对比目前使用近 7 天报表，搜索词使用现有快照，无法核实指定时间段。")
    if re.search(r"(?:下降|增加|增长|超过|大于|低于|不足|[><])\s*\d+\s*[%％件]", q):
        raise ValueError("当前仅支持按变化方向筛选，请去掉数值阈值或使用分组统计。")
    refs = None
    if product_context.GROUP.search(q):
        selection = product_context.latest(chat_history.recent_context(db, user, params.get("session_id")))
        if not selection:
            raise ValueError("无法确定上轮商品范围，请先查询商品清单。")
        refs = {(r.code, r.store_id or selection.store_id) for r in selection.members}
        for _, store in refs:
            if store:
                user.require_store_access(store)
        if selection.limited:
            c.notes.append("仅核对上轮列出的商品。")
    elif not c.sku and re.search(r"架子?|垫|绳|收纳袋|杯|套装|[“「]", q):
        c.sku = demo.product(db, user, q, {c.store} if c.store else set())
        if not c.sku:
            raise ValueError("无法确定需要筛选的商品，请提供内部 SKU。")
    tools = {"sales": "get_sku_sales_metrics", "profit": "get_profit_breakdown", "ads": "get_ad_metrics"}
    source = tools[domain]
    if kind == "terms":
        source = "ad_keyword_facts"
        terms = keywords(db, user, c.store, sku_code=c.sku)
        rows = [r for r in terms if r["term_type"] == "search_term" or "关键词" in q]
        period = "搜索词快照"
    else:
        report = tool_registry.invoke(source, db=db, user=user, sku_code=c.sku, store_id=c.store, days=days)
        rows = report["items"]
        period = report.get("date_range") or report.get("recent_range") or "统计日期待核实"
    rows = [r for r in rows if user.can_access_store(r["store_id"])
            and (not c.store or c.store == r["store_id"]) and (not c.sku or c.sku == r["sku_code"])
            and (refs is None or (r["sku_code"], None) in refs or (r["sku_code"], r["store_id"]) in refs)]
    checks = [(row, matches(domain, kind, row)) for row in rows]
    matched = [r for r, keep in checks if keep]
    unknown = sum(keep is None for _, keep in checks)
    labels = {"sales": "销量", "profit": "贡献利润", "ads": "ACOS"}
    criterion = {"down": labels[domain] + "下降", "up": labels[domain] + "上升", "loss": "贡献利润为负",
                 "profit": "贡献利润为正", "zero": "销量为零", "high": "ACOS 至少 40%",
                 "terms": "有花费、零成交的搜索词", "campaigns": "有花费、零成交的广告活动"}[kind]
    if not rows or unknown == len(rows):
        c.missing(f"缺少可核对的数据，无法筛选“{criterion}”。")
    else:
        lead = f"共 {len(matched)} 条记录符合“{criterion}”。" if matched else f"在可核对的记录中，未发现符合“{criterion}”的记录。"
        c.fact(source, criterion, f"{lead}统计范围为{period}。", period=period)
        if unknown:
            c.missing(f"另有 {unknown} 条数据不完整，未计入筛选。")
    for row in c.preview(matched):
        _record(c, source, domain, kind, row)
    if domain == "profit":
        c.notes.extend([FORMULA, "未计入" + "、".join(EXCLUDED) + "。贡献利润不等于最终净利润，按原币分别核对。"])
    if domain == "ads":
        c.notes.append("零成交或高 ACOS 不能单独证明亏损。历史花费不代表可节省金额，调整需人工审批。")
    result = c.result(Spec(domain, criterion, re.compile(""), module, domain == "profit", "sp"))
    result.graph_trace = [GraphStepTrace(node="tool:" + source, summary=f"核对 {len(rows)} 条，匹配 {len(matched)} 条。")]
    result.data_as_of = period
    return result
