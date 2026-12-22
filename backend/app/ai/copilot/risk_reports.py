"""Coverage, replenishment, advertising and shipment checks on the same store and SKU."""

import math
import re
from collections import defaultdict
from datetime import date, timedelta

from app.demo_milestones import milestones
from app.domains.inventory.operations import FBA_SETTLEMENT_STORES, shipments
from app.domains.sales_ads.service import keywords

from .analysis_scope import label, number, threshold, top


def terms(c):
    c.check("ads", money=True)
    rows = [
        r
        for r in keywords(c.db, c.user, c.store, sku_code=c.sku)
        if r["term_type"] == "search_term" and r["orders"] == 0 and r["spend"] > 0
    ]
    return sorted(rows, key=lambda r: (r["currency"], -r["spend"]))


def search_terms(c):
    rows = terms(c)
    synced = milestones(c.db, "keyword_sync", [r["id"] for r in rows])
    c.show(
        "ad_keyword_facts",
        "有花费无订单的搜索词",
        [
            f"{r['keyword_text']} · {r['sku_code']} · {r['clicks']} 次点击 · {r['spend']:.2f} {r['currency']} · 0 单"
            + f" · 最后同步 {synced.get(r['id'], '未知')}"
            for r in rows
        ],
    )
    if any(r["id"] not in synced for r in rows):
        c.missing("部分搜索词缺少快照同步时间。")


def ads(c):
    c.period()
    inventory = "库存" in c.q
    compare_sales = "销量" in c.q or "转化率" in c.q
    by_campaign = "活动" in c.q and not inventory
    data = c.advertising(by_campaign)
    stock = c.coverage() if inventory else {}
    sold = c.sales_pair() if compare_sales else {}
    counters, matches = defaultdict(int), []
    pct = number(c.q, r"超过(\d+)%", 0)
    for k, (old, now) in sorted(data.items(), key=lambda x: -x[1][1][0]):
        if len(now[4]) < c.days:
            c.missing(f"{k[2]} 本期日报不完整。")
            continue
        name = f"{label(k)} · {k[3]}" + (f" · {k[4]}" if by_campaign else "")
        amount = now[0]
        text = f"{name} · 花费 {amount:.2f}，{now[2]} 单，广告销售额 {now[1]:.2f}"
        if inventory:
            counters[k[:2] + (k[3],)] += 1
            rank = counters[k[:2] + (k[3],)]
            if rank > top(c.q):
                continue
            r = stock.get((k[0], k[2]))
            if not r or r["cover_days"] is None:
                c.missing(f"{k[2]} 无可比覆盖数据。")
                continue
            if r["cover_days"] >= threshold(c.q):
                continue
            text += f"，花费第 {rank}，{r['warehouse_code']} 可售 {r['cover_days']} 天"
        if re.search("上涨|增长|增加|多花|下降", c.q):
            if len(old[4]) < c.days or old[0] <= 0:
                c.missing(f"{k[2]} 缺少可比的上期花费。")
                continue
            amount -= old[0]
            if amount * 100 <= old[0] * pct:
                continue
            text += f"，多花 {amount:.2f}（{amount / old[0]:.2%}）"
            if compare_sales:
                before, after = sold.get(k[:3], ((0, 0), (0, 0)))
                drop = bool(before[0] and after[0] and after[0] < before[0])
                lower = old[3] and now[3] and now[2] * old[3] < old[2] * now[3]
                if not (drop or lower):
                    if not all((before[0], after[0], old[3], now[3])):
                        c.missing(f"{k[2]} 缺少可比销量或点击量。")
                    continue
                if drop:
                    text += f"，销量 {before[0]} → {after[0]} 件"
                if lower:
                    text += f"，转化率 {old[2] / old[3]:.2%} → {now[2] / now[3]:.2%}"
            elif now[1] >= old[1]:
                continue
            else:
                text += f"，上期广告销售额 {old[1]:.2f}"
        matches.append((k[1], k[3], -amount, text))
    c.show(
        "ad_daily_facts",
        "广告活动" if by_campaign else "商品广告表现",
        [x[-1] for x in sorted(matches)],
        f"已核对 {len(data)} 组广告数据，没有满足全部筛选条件的记录。",
    )
    c.notes.append("按原币与归因窗口分别排序。")


def balances(c):
    from .planning import warehouse_ids

    rows = c.stock()
    requested = warehouse_ids(c.q)
    if requested:
        rows = [r for r in rows if r["warehouse_id"] in requested]
    if re.search("海外仓|另一个|分销仓", c.q):
        rows = [r for r in rows if r["warehouse_type"] != "local_cn"]
    if not rows:
        c.missing("缺少所选商品或仓库的授权库存。")
        return
    if "占用" in c.q or re.search("可售数?却?为[零0]", c.q):
        c.show(
            "get_sku_inventory",
            "账面有货、可售为零",
            [
                f"{r['sku_code']} · {r['warehouse_code']} · 在库 {r['on_hand']}，占用 {r['reserved']}，"
                f"残次 {r['damaged']}，待检 {r['inspection_hold']} 件"
                for r in rows
                if r["on_hand"] > 0 and r["available"] == 0
            ],
        )
        c.notes.append("库存余额没有单独的冻结数量字段。")
    elif "没卖" in c.q or "零销量" in c.q:
        c.period()
        sales = c.sales(c.start)
        active = {r.sku_code for r in sales}
        totals = defaultdict(int)
        for r in rows:
            if r["sku_code"] not in active and r["on_hand"]:
                totals[r["sku_code"]] += r["on_hand"]
        c.show(
            "sales_orders",
            "有库存、未见有效订单",
            [
                f"{k} 在库 {v} 件"
                for k, v in sorted(totals.items(), key=lambda x: -x[1])
            ],
        )
        if len({r.order_date for r in sales}) < c.days:
            c.notes.append(
                f"期间仅 {len({r.order_date for r in sales})} 天有订单记录，缺记录不能直接判为无需求。"
            )
    elif c.sku and not re.search("不足|不到|风险", c.q):
        for r in rows:
            cover = r["cover_days"]
            c.fact(
                "get_sku_inventory",
                "分仓可用量",
                f"{r['sku_code']} · {r['warehouse_name']} · 可用 {r['available']} 件，"
                + (
                    "中转库存不能直接销售。"
                    if r["warehouse_type"] == "local_cn"
                    else f"当前可售 {r['available']} 件，覆盖 {cover if cover is not None else '未知'} 天。"
                ),
            )
        c.notes.append("在途货物不计入当前可售量。")
    else:
        low, high = threshold(c.q), number(c.q, r"(\d+)天以上", 30)
        checks = []
        for r in rows:
            if r["cover_days"] is None or r["cover_days"] >= low:
                continue
            other = [
                f"{t['warehouse_code']} {t['cover_days']} 天"
                for t in rows
                if t["sku_code"] == r["sku_code"]
                and t["warehouse_id"] != r["warehouse_id"]
                and t["cover_days"] is not None
                and t["cover_days"] >= high
            ]
            if re.search("另一个|另一仓", c.q) and not other:
                continue
            checks.append(
                (
                    r["cover_days"],
                    f"{r['sku_code']} · {r['warehouse_code']} · {r['available']} 件，"
                    f"可售 {r['cover_days']} 天"
                    + ("，另有 " + "、".join(other) if other else ""),
                )
            )
        c.show(
            "get_sku_inventory",
            f"可售不足 {low} 天，按售罄先后排序",
            [t for _, t in sorted(checks)],
        )
        if any(r["cover_days"] is None for r in rows):
            c.missing("未计算覆盖天数的仓库无法参与比较。")


def replenishment(c):
    from .restock_guard import validate_restock_constraints

    c.check("procurement", money=True, cost=True)
    c.user.require_scenario("smart_replenishment")
    if not c.sku:
        raise ValueError("补货量测算需要一个明确的商品。")
    validate_restock_constraints(clause=c.q)
    p = c.query("get_replenishment_calculation", warehouse_id=c.wh)
    if p.get("blocks"):
        c.missing("；".join(p["blocks"]))
        return
    c.fact(
        "get_replenishment_calculation",
        "补货量",
        f"{c.sku} 建议补 {p['recommended_qty']} 件，预计 {p['estimated_amount']:.2f} {p['currency']}。"
        f"海外可售 {p['overseas_available']} 件，国内可用 {p['domestic_available']} 件，在途有效 {p['effective_inbound']} 件。",
    )
    c.fact("get_replenishment_calculation", "供需平衡", p["formula"])
    c.notes.append("采购建议不代表已下单。")


def logistics(c):
    c.check("logistics")
    c.check("inventory")
    stock = {(r["sku_code"], r["warehouse_id"]): r for r in c.stock()}
    rows = c.query("get_shipment_eta_risks", warehouse_id=c.wh, decision_date=c.day)[
        "items"
    ]
    rows = [
        r
        for r in rows
        if r["warehouse_id"] in c.warehouses
        and FBA_SETTLEMENT_STORES.get(r["warehouse_id"]) in c.stores
    ]
    if "签收" in c.q and "接收" in c.q:
        delivered = [
            r
            for r in shipments(c.db, c.user, c.sku, c.wh)
            if r["shipment_type"] == "fba_inbound"
            and r["status"] == "delivered"
            and FBA_SETTLEMENT_STORES.get(r["warehouse_id"]) in c.stores
        ]
        c.fact(
            "shipments",
            "签收核对",
            f"已交付的头程货件 {len(delivered)} 票，在途货件不计入签收。",
        )
        if delivered:
            c.missing("货件交付状态不能独立证明平台接收数量，需核对 FBA 接收明细。")
        return
    checks = []
    buffers = milestones(c.db, "shelf_days", [r["id"] for r in rows])
    for r in rows:
        eta, cover = r["estimated_eta"], r["cover_days"]
        buffer = buffers.get(r["id"])
        late = (c.day - date.fromisoformat(eta)).days if eta else None
        gap = r["stockout_gap_days"]
        text = f"{r['shipment_no']} · {r['sku_code']} · {r['warehouse_code']} · {r['qty']} 件"
        if re.search("没有预计|缺少预计|未填", c.q):
            if eta:
                continue
            text += "，未填到仓日，" + (
                "覆盖未知"
                if cover is None
                else f"可售 {cover} 天"
                + ("，优先追踪" if cover < threshold(c.q) else "")
            )
        elif re.search("逾期|已超过|过了预计", c.q):
            if (
                not late
                or late < 0
                or ("断货" in c.q and (cover is None or cover >= threshold(c.q)))
            ):
                continue
            text += f"，预计 {eta}，已逾期 {late} 天"
        elif c.sku and "上架" in c.q:
            if not eta or buffer is None:
                text += f"，预计到仓 {eta or '未知'}。还需接收、质检和上架等待时长。"
                c.missing("缺少到仓日或到仓至上架的预计时长。")
            else:
                ready = date.fromisoformat(eta) + timedelta(days=buffer)
                text += f"，预计 {eta} 到仓，接收、质检到上架预计需 {buffer} 天，预计 {ready} 可售。实际以平台上架记录为准。"
        else:
            if gap is None:
                c.missing(f"{r['shipment_no']} 缺到仓日期或日销。")
                continue
            b = stock.get((r["sku_code"], r["warehouse_id"]))
            if not b or not b["demand_qty"]:
                c.missing(f"{r['sku_code']} 缺少日销量。")
                continue
            wait = r["eta_days"] + (buffer or 0)
            rate = b["demand_qty"] / b["sales_window_days"]
            qty = math.ceil(wait * rate - b["available"])
            gap = max(0, wait - b["available"] / rate)
            if gap <= 0:
                continue
            explanation = (
                f"含预计上架等待 {buffer} 天" if buffer is not None else "未加上架等待"
            )
            text += f"，预计 {eta} 到仓，可售 {cover} 天，预计空缺 {gap:.1f} 天，缺约 {max(0, qty)} 件（{explanation}）。"
        checks.append((cover if cover is not None else 1e9, text))
    c.show(
        "get_shipment_eta_risks",
        f"业务日 {c.day} · 在途核对",
        [t for _, t in sorted(checks)],
        f"截至 {c.day} 已核对 {len(rows)} 票在途货件，无匹配项。",
    )
    if "逾期" in c.q or "已超过" in c.q:
        c.notes.append("以预计到仓日早于业务日为准，预计比原计划晚不等于已逾期。")
        if "断货" in c.q and not checks:
            c.notes.append(
                "没有同时断货预警且逾期未到的货件，无符合条件的优先催运对象。"
            )


def budget(c):
    if not c.sku:
        raise ValueError("请指定要核对广告预算的内部 SKU。")
    c.period()
    ledger, coverage, spend = c.ledger(), c.coverage(), c.advertising()
    for k, (old, now) in spend.items():
        if not now[4]:
            continue
        p, r = ledger.get(k[:3]), coverage.get((k[0], k[2]))
        c.fact(
            "ad_daily_facts",
            "投放表现",
            f"{label(k)} · {k[3]} · 花费 {now[0]}，广告销售额 {now[1]}，"
            + (
                f"ACOS {now[0] / now[1]:.2%}。"
                if now[1]
                else "广告销售额为零，ACOS 不可算。"
            ),
        )
        if p:
            c.fact(
                "get_profit_breakdown",
                "贡献利润",
                f"上期 {p['prev_contribution_profit']:.2f} → 本期 {p['contribution_profit']:.2f} {k[1]}。",
            )
        if r:
            c.fact(
                "get_sku_inventory",
                "补货约束",
                f"{r['warehouse_code']} 可售 {r['available']} 件，覆盖 {r['cover_days']} 天，"
                f"在途 {r['inbound']} 件，预计到仓 {r['inbound_eta'] or '待确认'}。",
            )
        if not p or not r:
            c.missing("缺少同店利润或库存，需先补齐。")
    c.notes.append(
        "批准前对比增量广告费和增量订单的广告前贡献，核对加投后日销、补货量、到仓及上架时间。"
        "若覆盖不到上架日或预计增量利润为负，暂缓加投。未调整广告预算。"
    )


def priorities(c):
    c.period()
    actions = []
    for (sid, sku), row in c.coverage().items():
        days = row["cover_days"]
        if days is not None and days < 7:
            actions.append(
                (
                    0,
                    days,
                    (
                        f"{sku} · {row['warehouse_code']} 仅够 {days} 天。采购和物流今天中午前"
                        f"核实 {row['inbound']} 件在途及上架日，运营同步控量。明天看可售天数与预计缺口是否缩小。"
                    ),
                )
            )
    zero = terms(c)
    for r in zero[:5]:
        actions.append(
            (
                1,
                0,
                (
                    f"广告岗今天下班前复核 {r['sku_code']} 的搜索词 {r['keyword_text']}，"
                    f"已花 {r['spend']:.2f} {r['currency']}、{r['clicks']} 次点击无单。先核归因再提报调整，明天看新增无单花费和转化。"
                ),
            )
        )
    ledger = c.ledger()
    for k, r in ledger.items():
        if r["refund_delta"] > 0:
            actions.append(
                (
                    2,
                    k[1],
                    f"售后今天下班前追溯 {label(k)} 退款增加 {r['refund_delta']:.2f}，明天复核退款笔数和原因。",
                )
            )
    limit = top(c.q)
    if not 1 <= limit <= 10:
        raise ValueError("请指定要优先跟进的 1 至 10 项。")
    if not actions:
        c.missing("当前未找到有依据的库存、广告或退款风险候选。")
        return
    # Keep all three domains in the evidence pool before selecting a shortlist.
    sources = ("get_sku_inventory", "ad_keyword_facts", "get_profit_breakdown")
    pools = [sorted(item for item in actions if item[0] == i) for i in range(3)]
    candidates = [pool[j] for j in range(20) for pool in pools if j < len(pool)][:20]
    for domain, _, text in candidates:
        c.fact(sources[domain], "经营候选", text)
    # Deterministic fallback only. The model sees the candidate pool, not this order.
    fallback = sorted(candidates)[:limit]
    c.lines = [f"按规则建议优先处理 · {len(fallback)} 条", *["- " + a[-1] for a in fallback]]
    c.notes.append("按库存覆盖不足七天、零成交搜索词和退款增加筛查。搜索词为快照，负责人和时限为建议，未派单。")
    if len(actions) > len(candidates):
        c.notes.append("仅比较各类风险中的前 20 条候选。")
    if len(zero) > 5:
        c.notes.append("零成交搜索词仅取按币种和花费排序的前 5 条。")
