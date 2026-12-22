"""Answer inventory questions about a previously returned set of products."""
from __future__ import annotations

import re

from app.ai import chat_history
from app.ai.memory import append_session_turn, get_session_history
from app.ai.schemas import AIScenarioResponse, CopilotRecord, CopilotRecordList, EvidenceItem, GraphStepTrace, StockMetric

from . import facts, intent, product_context, stock_selection
from .context_builder import parse_stock_window
from .observations import stock_level
from .operations import inspection_quantity_reference, inspection_reference, scope
from .phrasing import bare_inventory
from .planning import GUIDANCE, LOW_COVER, STOCK, sku_codes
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


def _quantity(row, key):
    return f"{row[key]} 件" if row.get(key) is not None else "未知"


def requested(q):
    if inspection_quantity_reference(q):
        return True
    if sku_codes(q) or re.search(r"(?:全部|所有|其他|其它)(?:商品|产品|SKU)|全店|全站", q, re.I):
        return False
    if _IMPLICIT.fullmatch(q) or _short_stock(q) or inspection_reference(q):
        return True
    return bool(product_context.GROUP.search(q) and (
        STOCK.search(q) or _REVIEW.search(q) or stock_selection.SLOW.search(q)
        or re.search("覆盖|待检|预留|次品|售罄|有现货", q)))


def _inspection_quantity(db, user, params, q, expected_pairs):
    """Never let a missing live inspection selection fall through to the SQL planner."""
    session = params.get("session_id")
    if not session or not user.explicit_identity:
        return intent.local("请在原对话中按当前身份重新查询待检清单。")
    history = get_session_history(user.user_id, user.role, session)
    current_scope = chat_history.scope_key(user)
    if not history or any(turn.get("scope") != current_scope for turn in history):
        return intent.local("待检清单已失效，请按当前权限重新查询。")
    last = history[-1]
    prev = last.get("demo_scope") or {}
    if (prev.get("domain") != "inspection" or not prev.get("inspection_pairs")
            or (expected_pairs and prev.get("inspection_pairs") != expected_pairs)):
        return intent.local("本轮无法确认上次的待检清单，请重新查询后再筛选。")
    response, _ = intent.safe_decide(db, user, q, params, last)
    return response or intent.local("请明确需要在待检清单内筛选的库存条件。")


def answer(db, user, params, q, turns):
    try:
        prior = next((t for t in turns if t["result"].route not in {"conversation", "execution_history"}), None)
        if not prior and inspection_quantity_reference(q):
            return _inspection_quantity(db, user, params, q, None)
        if prior:
            previous = prior["result"]
            if inspection_reference(q):
                if not previous.success or previous.answer_status != "answered" or previous.copilot_parts:
                    return intent.local("无法确认上轮完整清单，请先重新查询后再筛选。")
                # Only the inspection reader can verify its live snapshot.
                # Other product lists still use the existing collection path.
                if any(s.node == "tool:copilot_inspection" for s in previous.graph_trace):
                    pairs = product_context.inspection_pairs(previous)
                    if not pairs:
                        return intent.local("上轮待检清单为空或不完整，请先重新查询。")
                    if inspection_quantity_reference(q):
                        return _inspection_quantity(db, user, params, q, pairs)
                    return None
            if (previous.record_list and not prior.get("warehouse_id") and any(
                (r.module, r.tab) == ("inventory", "balances") and not r.warehouse_code
                for r in previous.record_list.items
            )):
                return intent.local("上轮分仓记录缺少仓码，请重新查询库存。")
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
        if products.limited:
            return intent.local("上轮清单已截断或未完整核实，请缩小范围并重新查询。")
        if counted := product_context.COUNTED_GROUP.search(q):
            from .analysis_scope import CHINESE
            size = counted[1]
            if str(CHINESE.get(size, size)) != str(len({ref.code for ref in products.members})):
                return intent.local("商品数量与上轮结果不一致，请指定要核对的商品或排名。")
        if _OTHER_GOAL.search(q) or GUIDANCE.search(q):
            return intent.local("可以按上轮清单核对库存和缺货风险。其他事项请单独查询，补货数量测算请指定商品和目标仓。")
        if params.get("sku_code"):
            return intent.local("当前选中了单个商品，请取消单品筛选后再核对上一组商品。")
        user.require_module_access("inventory")
        basis = parse_stock_window(q, params.get("sales_window_days"))
        if basis["status"] == "ambiguous":
            return intent.local("请统一本轮问题和页面选择的销量窗口，支持 7、14 或 30 天。")
        if (basis["status"] != "resolved" and not stock_selection.WHICH.search(q)
                and re.search(r"[\d一二三四五六七八九十]+\s*(?:件|天)", LOW_COVER.sub("", q))
                and not stock_selection.inventory_expression(q)):
            return intent.local("请说明要筛选的指标和条件，例如“这些商品中哪些现货覆盖不足 7 天”。")
        stock_selection.validate_filter(q)
        filters = scope(q, params, {}, collection=True)
        groups = product_context.inventory_groups(db, user, products, filters["store_id"], filters["warehouse_id"])
        fba_only = products.fba_only or bool(re.search("FBA|海外仓", q, re.I))
        if fba_only:
            groups = product_context.overseas_groups(db, groups)
        if len(groups) > MAX_READS:
            return intent.local(f"这组商品分布在超过 {MAX_READS} 个店仓组合，请指定店铺或仓库。")
        result = _read(db, user, products, groups, q, fba_only, basis)
    except PermissionError as exc:
        return intent.local(str(exc), denied=True)
    except (TimeoutError, ConnectionError):
        return intent.local("清单范围或授权暂时无法核实，未展示库存，请稍后重试。")
    except ValueError as exc:
        return intent.local(str(exc))

    # End any older single-item or SQL continuation. The durable trace carries
    # the new selection via typed record links, not cached inventory values.
    if params.get("session_id"):
        append_session_turn(
            user.user_id, user.role, params["session_id"], question=q, answer="",
            scope=chat_history.scope_key(user),
            demo_scope={"domain": "stock", "collection": result.answer_status == "answered" and bool(result.record_list)},
        )
    return result


def _read(db, user, products, groups, q, fba_only, basis):
    total_codes = {ref.code for ref in products.members}
    trace = [GraphStepTrace(
        node="resolve_sku", summary=f"关联历史查询 {products.trace_id} 中的 {len(total_codes)} 款商品，重新核对店仓权限。"
    )]
    rows, missing, dates, gaps = [], [], [], []
    seen_pairs, seen_codes, completed_groups = set(), set(), []
    empty_scope = fba_only and not groups
    window = basis["sales_window_days"]
    options = {"sales_window_days": window} if window is not None else {}
    for index, ((store, warehouse), selected) in enumerate(groups.items()):
        report, stop = product_context.read_inventory_group(
            db, user, sku_codes=tuple(sorted(selected)), store_id=store, warehouse_id=warehouse, **options,
        )
        if stop:
            gaps.append(f"{stop}，库存清单还有 {len(groups) - index} 组未核实。")
            trace.append(GraphStepTrace(node="budget_guard" if "时间预算" in stop else "stock_group_stop",
                                        status="partial", summary=gaps[-1]))
            break
        scoped = [r for r in report["items"] if r["sku_code"] in selected
                  and user.can_access_warehouse(r["warehouse_id"])
                  and (not warehouse or r["warehouse_id"] == warehouse)
                  and (not fba_only or r["stock_pool"] == "B_FBA")]
        if window is not None and any(r.get("sales_window_days") != window
                                      for r in scoped if r.get("stock_pool") == "B_FBA"):
            raise ValueError("库存工具未返回指定销量窗口的可核实记录，请重新确认统计周期。")
        dates.append(report["as_of"])
        rows.extend((store, row) for row in scoped)
        seen_pairs.update((row["sku_code"], row["warehouse_id"]) for row in scoped)
        seen_codes.update(row["sku_code"] for row in scoped)
        completed_groups.append((warehouse, tuple(sorted(selected))))
        trace.append(GraphStepTrace(node="tool:get_sku_inventory",
                                    summary=f"按 {len(selected)} 款商品重新查询，返回 {len(scoped)} 条分仓库存。"))

    for warehouse, selected in completed_groups:
        for code in selected:
            pair_missing = warehouse and (code, warehouse) not in seen_pairs
            unpaired_missing = not warehouse and code not in seen_codes
            if (pair_missing or unpaired_missing) and code not in missing:
                missing.append(code)

    review = bool(_REVIEW.search(q) or LOW_COVER.search(q))
    rows.sort(key=lambda pair: (
        pair[1]["cover_days"] is None, pair[1]["cover_days"] or 0, pair[1]["sku_code"], pair[1]["warehouse_code"]
    ))
    selection = stock_selection.select_stock(q, rows)
    if selection:
        rows = selection.rows
    critical = list(dict.fromkeys(r["sku_code"] for _, r in rows if r["risk_tag"] == "stockout_critical"))
    low = sorted({r["sku_code"] for _, r in rows if r["risk_tag"] == "low_coverage"} - set(critical))
    as_of = min(dates, default="")
    heading = f"沿用上轮清单的 {len(total_codes)} 款商品，查到 {len(rows)} 条分仓库存。"
    if empty_scope:
        heading = f"沿用上轮清单的 {len(total_codes)} 款商品，其中没有海外仓分仓配对。"
    elif gaps and not rows:
        heading = "清单未查完，无法确认符合条件的商品。"
    elif selection:
        heading = f"上轮清单共 {len(total_codes)} 款商品。" + selection.heading
    elif len(total_codes) == 1 and rows:
        heading += facts.stock_lead([row for _, row in rows])
    if review and not selection and not gaps:
        if critical:
            heading += "现货覆盖不足 7 天，优先核对补货：" + "、".join(critical) + "。"
        elif any(r["cover_days"] is not None for _, r in rows):
            heading += "有覆盖数据的记录中，未发现现货覆盖不足 7 天的商品。"
        else:
            heading += "缺少可用的覆盖天数，暂时无法判断哪些商品需要补货。"
        if low and "断货" not in q and not LOW_COVER.search(q):
            heading += "覆盖 7 至不足 14 天，关注到货：" + "、".join(low) + "。"
    notes = [*gaps, *(selection.notes if selection else [])]
    if empty_scope:
        notes.append("未把国内仓配对计入海外仓结果，也未按缺失商品处理。")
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
        detail = f"可用 {_quantity(row, 'available')}，在途 {_quantity(row, 'inbound')}"
        for label, key in stock_selection.HOLD_FIELDS.items():
            if label in q:
                detail += f"，{label} {_quantity(row, key)}"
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
                                     stock=facts.stock_display(
                                         row, "库龄" in q,
                                         active_metric=StockMetric.COVERAGE_DAYS if basis["status"] != "not_applicable" else None,
                                         window_source=basis["window_source"] or "default")))
        evidence.append(EvidenceItem(source_type="domain_tool", source_id="get_sku_inventory",
                                     metric=title, value=row["available"], unit="件",
                                     time_range=row.get("sales_through"), calculation_note=detail))
    no_coverage = not any(r["cover_days"] is not None for _, r in rows)
    partial = bool(gaps or missing or (
        selection.partial if selection else (not rows and not empty_scope) or (review and (unknown or no_coverage))
    ))
    trace.append(GraphStepTrace(node="synthesize", status="partial" if partial else "ok",
                                summary="清单仅部分核实。" if partial else "已按本轮授权库存核对清单。"))
    return AIScenarioResponse(
        scenario="global_copilot", agent_id="Agent 10", owner="core", route="erp_cross_domain",
        answer_status="partial" if partial else "answered", model_used="local-verified-facts",
        summary="【演示数据】" + "\n".join([heading, *(f"{r.title} · {r.detail}" for r in records), *notes]),
        record_list=CopilotRecordList(heading=heading, items=records, notes=notes) if records else None,
        stock_levels=[stock_level(row) for _, row in rows], missing_items=gaps + missing,
        data_as_of=as_of, evidence=evidence, graph_trace=trace, limitations=notes, confidence=0.55 if partial else 0.95,
    )
