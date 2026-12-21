"""Offer read-only questions. Every click goes through the normal scoped router."""
import re

from app.core.config import settings
from app.ai.rag.followup import resolve_followup
from . import product_context


def questions(result, user, params):
    if (not result.success or result.model_used == "history-redacted"
            or result.answer_status not in {"answered", "partial"}
            or result.route == "execution_history" or params.get("query_mode")):
        return []
    q = params.get("question") or ""
    can = user.can_access_module
    inventory = can("inventory") and bool(user.allowed_warehouse_ids or user.role == "admin")
    suggestions = []

    def offer(text):
        if text.rstrip("？") not in q and text not in suggestions:
            suggestions.append(text)

    if result.route == "conversation":
        if re.search("能做什么|能干什么|功能|能帮|怎么用|能力", q):
            if inventory:
                offer("哪些商品有断货风险？")
            if settings.copilot_demo_router:
                offer("我有哪些待办？")
            offer("FNSKU 和 MSKU 的区别是什么？")
        return suggestions
    if result.route == "knowledge_rag":
        if params.get("session_id") and result.evidence:
            for text in ("需要哪些材料？", "谁负责审批？", "怎么算的？", "下一步怎么做？"):
                if resolve_followup(text, q):
                    offer(text)
        return suggestions[:2]

    parts = result.copilot_parts or [result]
    records = [row for part in parts if part.record_list for row in part.record_list.items]
    sources = {item.source_id for item in result.evidence}
    modules = {row.module for row in records if not row.todo_id}
    try:
        selection = product_context.latest([{**params, "result": result, "question": q}])
    except ValueError:
        selection = None
    codes = {ref.code for ref in selection.members} if selection else set()
    if selection and len(codes) == 1:
        code = next(iter(codes))
        if not re.fullmatch(r"SKU-[A-Z0-9]+(?:-[A-Z0-9]+)*", code):
            return []
        stores = {r.store_id or selection.store_id for r in selection.members}
        site = {"store-amz-us": "美国站 ", "store-amz-uk": "英国站 "}.get(next(iter(stores)), "") if len(stores) == 1 else ""
        subject = site + code
        stock = [r.stock for r in records if r.stock and r.ref_id == code]
        wh = {"wh-fba-us": "美西仓", "wh-fba-uk": "英国仓", "wh-sz-cn": "深圳仓"}.get(
            selection.warehouse_id, "FBA " if selection.fba_only else "")
        if inventory and stock:
            if any(s.inbound and not s.local for s in stock) and not re.search("赶上|来得及|到仓", q):
                offer(f"{subject} {wh}在途库存能赶上吗？")
            if (settings.copilot_demo_router and can("procurement") and user.role in {"admin", "buyer", "approver"}
                    and user.can_view_cost and user.can_view_money and any(not s.local for s in stock)):
                offer(f"{subject} {wh}需要补多少件？")
        elif inventory and "get_sku_inventory" not in sources:
            offer(f"{subject} 的分仓库存是多少？")
        if settings.copilot_demo_router and can("sales") and "get_sku_sales_metrics" not in sources:
            offer(f"{subject} 近 7 天销量怎么样？")
        if can("ads") and user.can_view_money and "get_ad_metrics" not in sources:
            offer(f"{subject} 近 7 天广告 ACOS 是多少？")
        if can("finance") and user.can_view_cost and user.can_view_money and "finance" not in modules:
            offer(f"{subject} 近 7 天贡献利润变化多少？")
        if inventory and stock and "库龄" not in q:
            offer(f"{subject} {wh}平均库龄是多少？")
    elif selection and inventory and settings.copilot_demo_router and params.get("session_id"):
        if not any(r.stock for r in records):
            offer("这些商品的库存怎么样？")
        if not re.search("断货|快卖完|不足 7 天", q):
            offer("这些商品中哪些有断货风险？")
        for row in records:
            if (row.stock and row.stock.risk == "stockout_critical"
                    and re.fullmatch(r"SKU-[A-Z0-9]+(?:-[A-Z0-9]+)*", row.ref_id)):
                offer(f"{row.ref_id} 的分仓库存是多少？")
                if len(suggestions) >= 3:
                    break
    if settings.copilot_demo_router:
        if any(r.todo_id for r in records):
            if "未读" not in q:
                offer("我有哪些未读待办？")
            offer("哪些待办需要我审批？")
        if "finance" in modules and can("finance") and user.can_view_cost and not codes:
            offer("哪些请款单待付款？")
        if "rma" in modules and can("rma"):
            offer("退款需要哪些凭证？")
        if "logistics" in modules and inventory and can("logistics"):
            offer("在途货件延误会影响哪些商品的库存？")
        if "procurement" in modules and can("procurement") and user.can_view_cost:
            offer("有哪些待审批采购草稿？")
        if "ads" in modules and can("ads") and user.can_view_money and not codes:
            offer("近 7 天按 SKU 汇总广告花费，按花费降序")
        if result.sql_result and result.sql_result.rows and not codes:
            if "可用库存" in result.sql_result.columns and inventory:
                offer("哪些商品有断货风险？")
            if "销量" in result.sql_result.columns and can("sales"):
                offer("近 7 天按 SKU 汇总销量，按销量降序取前 5 名")
    return suggestions[:3]
