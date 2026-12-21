"""Answer inventory questions about a previously returned set of products."""
from __future__ import annotations

import re

from app.ai import chat_history
from app.ai.memory import append_session_turn
from app.ai.registry import tool_registry
from app.ai.schemas import AIScenarioResponse, CopilotRecord, CopilotRecordList, EvidenceItem, GraphStepTrace

from . import facts, intent, product_context, stock_selection
from .operations import scope
from .phrasing import bare_inventory
from .planning import GUIDANCE, LOW_COVER, SELLING_OUT, STOCK, sku_codes
from .task_plan import MAX_READS


_REVIEW = stock_selection.REVIEW
_IMPLICIT = re.compile(
    r"(?:那|再|请|帮我|看一下|看看|查一下|有)*(?:哪些|哪几款|哪几个|有没有)(?:是|还|最|先|需要|应该|要|优先)*"
    r"(?:补充|补货|补库存|有断货风险|快断货)(?:的|了|呢|吗)?[？?。]?"
)
SHORT_STOCK = re.compile(
    r"(?:那|再|请|帮我|分别|都|看一下|看看|看下|查一下|查查|查下|查)*"
    r"(?:库存|在途|可用库存|现货覆盖|库龄|还能卖几天)(?:呢|多少|怎么样|有多少|有多少件)?[？?。]?"
)
_OTHER_GOAL = re.compile(
    r"利润|广告|销售额|销量排名|订单|待办|采购单|供应商|成本|价格|报价|退货|退款|物流轨迹|"
    r"补多少|补几件|补货量|补充多少|购买数量|测算|下单|调拨|创建|生成|修改|删除|执行|审批|过账|"
    r"批次|第[一二三四五六七八九十\d]+(?:名|款|个)|前[一二三四五六七八九十\d]+(?:名|款|个)"
)


def _short_stock(q):
    return bool(SHORT_STOCK.fullmatch(q)) or bare_inventory(q)


def requested(q):
    if sku_codes(q) or re.search(r"(?:全部|所有|其他|其它)(?:商品|产品|SKU)|全店|全站", q, re.I):
        return False
    if _IMPLICIT.fullmatch(q) or _short_stock(q):
        return True
    return bool(product_context.GROUP.search(q) and (
        STOCK.search(q) or _REVIEW.search(q) or stock_selection.SLOW.search(q)
        or re.search("覆盖|待检|预留|次品|售罄|有现货", q)))


def answer(db, user, params, q, turns):
    try:
        products = product_context.latest(turns)
        # Bare "库存呢" may be the start of a fresh query. Preserve the
        # single-product and global paths unless a set is actually in focus.
        if _short_stock(q) and (
            params.get("sku_code") or not products
            or (not products.from_list and len({ref.code for ref in products.members}) < 2)
        ):
            return None
        if intent.WRITE.search(q.rstrip("。！! ")) or re.search(r"下单|创建采购|修改库存|过账", q):
            return intent.local("这里只能核对库存，未进行任何写入或下单。", refused=True)
        if not products:
            return intent.local("本次对话中没有可确认的商品清单。请先列出商品，或直接提供要核对的 SKU。")
        if counted := product_context.COUNTED_GROUP.search(q):
            from .analysis_scope import CHINESE
            size = counted[1]
            if str(CHINESE.get(size, size)) != str(len({ref.code for ref in products.members})):
                return intent.local("商品数量与上轮结果不一致，请指定要核对的商品或排名。")
        if _OTHER_GOAL.search(q) or GUIDANCE.search(q):
            return intent.local("可以按上轮清单核对库存和缺货风险。其他事项请单独查询，补货数量测算请指定商品和目标仓。")
        if params.get("sku_code"):
            return intent.local("当前选中了单个商品，请取消单品筛选后再核对上一组商品。")
        if re.search(r"[\d一二三四五六七八九十]+\s*(?:件|天)", LOW_COVER.sub("", q)) and not stock_selection.WHICH.search(q):
            return intent.local("请说明要筛选的指标和条件，例如“这些商品中哪些现货覆盖不足 7 天”。")
        user.require_module_access("inventory")
        filters = scope(q, params, {})
        groups = product_context.inventory_groups(db, user, products, filters["store_id"], filters["warehouse_id"])
        if len(groups) > MAX_READS:
            return intent.local(f"这组商品分布在超过 {MAX_READS} 个店仓组合，请指定店铺或仓库。")
        fba_only = products.fba_only or bool(re.search("FBA|海外仓", q, re.I))
        result = _read(db, user, products, groups, q, fba_only)
    except PermissionError as exc:
        return intent.local(str(exc), denied=True)
    except ValueError as exc:
        return intent.local(str(exc))

    # End any older single-item or SQL continuation. The durable trace carries
    # the new selection via typed record links, not cached inventory values.
    if params.get("session_id"):
        append_session_turn(
            user.user_id, user.role, params["session_id"], question=q, answer="",
            scope=chat_history.scope_key(user), demo_scope={"domain": "stock", "collection": True},
        )
    return result


def _read(db, user, products, groups, q, fba_only):
    codes = set().union(*groups.values())
    trace = [GraphStepTrace(
        node="resolve_sku", summary=f"关联历史查询 {products.trace_id} 中的 {len(codes)} 款商品，重新核对店仓权限。"
    )]
    rows, missing, dates = [], [], []
    for (store, warehouse), selected in groups.items():
        report = tool_registry.invoke(
            "get_sku_inventory", db=db, user=user, sku_codes=tuple(sorted(selected)),
            store_id=store, warehouse_id=warehouse,
        )
        scoped = [r for r in report["items"] if r["sku_code"] in selected
                  and user.can_access_warehouse(r["warehouse_id"])
                  and (not warehouse or r["warehouse_id"] == warehouse)
                  and (not fba_only or r["stock_pool"] == "B_FBA")]
        dates.append(report["as_of"])
        rows.extend((store, row) for row in scoped)
        missing.extend(sorted(selected - {r["sku_code"] for r in scoped}))
        trace.append(GraphStepTrace(node="tool:get_sku_inventory",
                                    summary=f"按 {len(selected)} 款商品重新查询，返回 {len(scoped)} 条分仓库存。"))

    review = bool(_REVIEW.search(q) or LOW_COVER.search(q))
    rows.sort(key=lambda pair: (
        pair[1]["cover_days"] is None, pair[1]["cover_days"] or 0, pair[1]["sku_code"], pair[1]["warehouse_code"]
    ))
    selection = stock_selection.select_stock(q, rows)
    if selection:
        rows = selection.rows
    critical = list(dict.fromkeys(r["sku_code"] for _, r in rows if r["risk_tag"] == "stockout_critical"))
    low = sorted({r["sku_code"] for _, r in rows if r["risk_tag"] == "low_coverage"} - set(critical))
    as_of = min(dates)
    heading = f"沿用上轮清单的 {len(codes)} 款商品，查到 {len(rows)} 条分仓库存。"
    if selection:
        heading = f"上轮清单共 {len(codes)} 款商品。" + selection.heading
    elif len(codes) == 1 and rows:
        heading += facts.stock_lead([row for _, row in rows])
    if review and not selection:
        if critical:
            heading += "现货覆盖不足 7 天，优先核对补货：" + "、".join(critical) + "。"
        elif any(r["cover_days"] is not None for _, r in rows):
            heading += "有覆盖数据的记录中，未发现现货覆盖不足 7 天的商品。"
        else:
            heading += "缺少可用的覆盖天数，暂时无法判断哪些商品需要补货。"
        if low and "断货" not in q and not LOW_COVER.search(q):
            heading += "覆盖 7 至不足 14 天，关注到货：" + "、".join(low) + "。"
    notes = list(selection.notes) if selection else []
    if products.limited:
        notes.append("仅核对上一轮实际列出的商品，不含未展示的结果。")
    if missing:
        notes.append("所选范围未查到库存记录，不能按零库存处理：" + "、".join(sorted(set(missing))) + "。")
    if any(row["stock_pool"] == "A_LOCAL" for _, row in rows):
        notes.append("国内中转库存不计入 FBA 可售量，不计算可售天数。")
    if review and rows and any(r.get("risk_tag") == "stockout_critical" for _, r in rows):
        notes.append("请结合到仓及上架时间复核，未下单。")
    records, evidence = [], []
    unknown = False
    for store, row in rows:
        code, wh, cover = row["sku_code"], row["warehouse_code"], row["cover_days"]
        title = f"{code} · {wh}"
        detail = f"可用 {row['available']} 件，在途 {row['inbound']} 件"
        if row.get("inbound"):
            detail += f"（预计到仓 {row.get('inbound_eta') or '待定'}）"
        if "库龄" in q:
            detail += f"，平均库龄 {row['avg_age_days']} 天"
        if row["stock_pool"] == "A_LOCAL":
            detail += "。国内中转库存不计入 FBA 可售量。"
        elif cover is None:
            unknown = True
            detail += "。缺少有效销量，无法判断现货覆盖天数。"
        else:
            detail += f"，现货覆盖 {cover} 天。"
            if risk := facts.coverage_warning(row):
                detail += risk + "。"
        detail += facts.sellout_note(row) + facts.arrival_note(row)
        records.append(CopilotRecord(module="inventory", tab="balances", ref_id=code, store_id=store,
                                     warehouse_code=wh, title=title, detail=detail,
                                     stock=facts.stock_display(row, "库龄" in q)))
        evidence.append(EvidenceItem(source_type="domain_tool", source_id="get_sku_inventory",
                                     metric=title, value=row["available"], unit="件",
                                     time_range=row.get("sales_through") or as_of, calculation_note=detail))
    trace.append(GraphStepTrace(node="synthesize", summary="按本轮库存和销量核对覆盖天数，未沿用历史数量。"))
    no_coverage = not any(r["cover_days"] is not None for _, r in rows)
    partial = bool(missing or (selection.partial if selection else not rows or (review and (unknown or no_coverage))))
    return AIScenarioResponse(
        scenario="global_copilot", agent_id="Agent 10", owner="core", route="erp_cross_domain",
        answer_status="partial" if partial else "answered", model_used="local-verified-facts",
        summary="【演示数据】" + "\n".join([heading, *(f"{r.title} · {r.detail}" for r in records), *notes]),
        record_list=CopilotRecordList(heading=heading, items=records, notes=notes) if records else None,
        data_as_of=as_of, evidence=evidence, graph_trace=trace, limitations=notes, confidence=0.55 if partial else 0.95,
    )
