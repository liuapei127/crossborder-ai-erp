"""Sales lines, posted profit and ad performance, with original units and denominators."""

import re
from collections import Counter, defaultdict
from decimal import Decimal as D

from sqlalchemy import select

from app.domains.finance_rma.profit import LABELS
from app.models import entities as m

from .analysis_scope import ONE, label, number, threshold, top


def orders(c):
    c.period()
    rows = c.sales(c.start)
    quantities = Counter()
    for row in rows:
        qty = row.ordered_qty
        if re.search("没发货|未发货|待发货", c.q):
            qty -= row.shipped_qty
            if row.status not in ("paid", "partially_shipped") or qty <= 0:
                continue
        quantities[row.order_date, row.order_no] += qty
    if re.search("多件|一单|件以上", c.q):
        selected = {k: v for k, v in quantities.items() if v > 1}
        if not quantities:
            c.missing("无订单分母，不能计算占比。")
            return
        c.fact(
            "sales_orders",
            "多件订单",
            f"多件订单 {len(selected)}/{len(quantities)} 单，占 {len(selected) / len(quantities):.2%}。"
            f"共 {sum(selected.values())}/{sum(quantities.values())} 件，占 {sum(selected.values()) / sum(quantities.values()):.2%}。",
        )
        details = [f"{no}（{qty} 件）" for (_, no), qty in selected.items()]
        for i in range(0, min(len(details), 50), 5):
            c.fact("sales_orders", "多件订单号", "、".join(details[i : i + 5]))
        if len(details) > 50:
            c.notes.append("占比按全部有效订单计算，列出前 50 单。")
    else:
        c.show(
            "sales_orders",
            "已付款未发货，按下单日先后",
            [
                f"{no} · 待发 {qty} 件 · 距下单 {(c.day - d).days} 天"
                for (d, no), qty in sorted(quantities.items())
            ],
        )
        c.notes.append("只有下单日期，同一天无法区分付款先后。")


def daily(c):
    c.period()
    rows = c.sales(c.start)
    if not rows:
        c.missing("所选期间没有有效销售订单。")
        return
    daily_qty, detail = Counter(), defaultdict(Counter)
    for r in rows:
        daily_qty[r.order_date] += r.ordered_qty
        detail[r.order_date][r.fulfillment_channel] += r.ordered_qty
    dates = [c.start + n * ONE for n in range(c.days)]
    c.fact(
        "sales_orders",
        "逐日销量",
        f"{c.sku or '授权商品'} · "
        + "，".join(
            f"{d:%m-%d} {daily_qty[d]} 件" if d in daily_qty else f"{d:%m-%d} 无记录"
            for d in dates
        ),
    )
    drops = [
        (daily_qty[d - ONE] - daily_qty[d], d)
        for d in dates[1:]
        if d in daily_qty and d - ONE in daily_qty
    ]
    if not drops:
        c.missing("没有连续两天的可比订单。")
    elif max(drops)[0] <= 0:
        c.fact("sales_orders", "日变化", "可比日期中没有环比下降。")
    else:
        for size, d in drops:
            if size == max(drops)[0]:
                changes = detail[d - ONE] - detail[d]
                c.fact(
                    "sales_orders",
                    "最大降幅",
                    f"{d} 较前一天减少 {size} 件，按履约类型分解："
                    + "、".join(f"{k.upper()} 减少 {v} 件" for k, v in changes.items()),
                )


def by_name(c):
    c.check("catalog")
    name = re.split(r"(?:对应|是什么|是哪个|属于|的SKU)", c.q, flags=re.IGNORECASE)[0]
    name = re.sub(r"^(?:请问|帮我查|查询)|[-－—的款\s]", "", name)
    stmt = (
        select(m.SKU.sku_code, m.SKU.title)
        .join(m.Listing, m.SKU.id == m.Listing.sku_id)
        .where(m.Listing.store_id.in_(c.stores))
        .distinct()
    )
    matches = [
        (code, title)
        for code, title in c.rows(stmt)
        if name and name in re.sub(r"[-－—的款\s]", "", title)
    ]
    if len(matches) != 1:
        raise ValueError("请明确商品全名和规格，当前无法唯一匹配授权 SKU。")
    c.sku, title = matches[0]
    c.period()
    totals = Counter()
    for r in c.sales(c.start):
        totals[r.store_id] += r.ordered_qty
    c.fact("listings", "商品映射", f"{title} 对应 {c.sku}。")
    c.show("sales_orders", "分店销量", [f"{s} · {v} 件" for s, v in totals.items()])


def trends(c):
    from .metrics import requested_stores

    c.period()
    c.check("catalog")
    stores = requested_stores(c.q, None) or set(c.stores)
    if not stores.issubset(c.stores) or len(stores) < 2:
        raise ValueError("请指定两个可见的站点。")
    listed = defaultdict(set)
    stmt = select(m.Listing.store_id, m.SKU.sku_code).join(
        m.SKU, m.SKU.id == m.Listing.sku_id
    )
    for store, sku in c.rows(stmt.where(m.Listing.store_id.in_(stores))):
        if not c.sku or c.sku == sku:
            listed[sku].add(store)
    qty = Counter()
    for r in c.sales(c.start):
        qty[r.sku_code, r.store_id, r.order_date] += r.ordered_qty
    for sku, sites in listed.items():
        if sites != stores:
            continue
        comparable, divergence = 0, None
        for n in range(1, c.days):
            d = c.start + n * ONE
            if not all((sku, s, t) in qty for s in sites for t in (d - ONE, d)):
                continue
            comparable += 1
            changes = [qty[sku, s, d] - qty[sku, s, d - ONE] for s in sites]
            if len({(a > 0) - (a < 0) for a in changes}) > 1:
                divergence = d
                break
        if not comparable:
            c.missing(
                f"{sku} 缺少连续可比日，"
                + "、".join(
                    f"{s} 有效订单合计 {sum(v for (code, sid, _), v in qty.items() if sid == s and code == sku)} 件"
                    for s in sorted(sites)
                )
                + "。无记录不能推断走势和分歧日。"
            )
        else:
            c.fact(
                "sales_orders",
                "走势比较",
                f"{sku} "
                + (
                    f"两站走势不一致，首次日变化方向分歧在 {divergence}。"
                    + "，".join(
                        f"{s} {qty[sku, s, divergence - ONE]} → {qty[sku, s, divergence]} 件"
                        for s in sorted(sites)
                    )
                    if divergence
                    else f"{comparable} 组可比日期同向。"
                ),
            )
    if not any(sites == stores for sites in listed.values()):
        c.missing("没有找到在所选站点共同刊登的商品。")


def new_products(c):
    c.check("catalog")
    monday = c.day - ONE * c.day.weekday()
    c.end = c.day
    rows = c.sales(monday - ONE * 7)
    dates = defaultdict(set)
    for r in rows:
        dates[r.store_id, r.sku_code].add(r.order_date)
    active = [k for k, ds in dates.items() if max(ds) >= monday and min(ds) >= monday]
    listings = set(
        c.rows(
            select(m.Listing.store_id, m.SKU.sku_code)
            .join(m.SKU, m.SKU.id == m.Listing.sku_id)
            .where(m.Listing.store_id.in_(c.stores))
            .distinct()
        )
    )
    absent = [k for k in listings if not any(d < monday for d in dates[k])]
    c.fact(
        "sales_orders",
        "自然周",
        f"上周 {monday - 7 * ONE} 至 {monday - ONE}，本周 {monday} 至 {c.day}。",
    )
    c.show("sales_orders", "上周无订单、本周有单", [" · ".join(k) for k in active])
    c.show("listings", "上周缺少有效订单记录", [" · ".join(k) for k in absent])
    c.notes.append("无订单记录不等于已确认零销量。")


def sales_change(c):
    c.period()
    data = c.sales_pair()
    if "销售额" in c.q and "前一天" in c.q:
        for sid, cur in sorted({k[:2] for k in data}):
            diffs = [
                (b[1] - a[1], k[2]) for k, (a, b) in data.items() if k[:2] == (sid, cur)
            ]
            old, now = (
                sum(v[i][1] for k, v in data.items() if k[:2] == (sid, cur))
                for i in (0, 1)
            )
            delta, code = min(diffs)
            c.fact(
                "sales_orders",
                "销售额变化",
                f"{sid} · {c.prev} {old:.2f} → {c.end} {now:.2f} {cur}，"
                f"变化 {now - old:+.2f} {cur}。"
                + (
                    f"降幅最大 {code}，减少 {-delta:.2f} {cur}。"
                    if delta < 0
                    else "没有下降商品。"
                ),
            )
        return
    pct = number(c.q, r"(?:超过|大于|高于)(\d+)%", 0)
    minimum = number(c.q, r"至少(?:少卖|减少|少)了?(\d+)件", 0)
    growing = bool(re.search("增长|上涨|上升", c.q))
    profit = c.ledger() if "利润" in c.q else {}
    stock = c.coverage() if "库存" in c.q else {}
    matched = []
    for k, ((old, before), (now, after)) in data.items():
        if not old or not now:
            c.missing(f"{label(k)} 缺一侧有效订单，没有按零计算变化。")
            continue
        item = profit.get(k)
        if "利润" in c.q and (
            not item or any("本期无入账" in s for s in item["issues"])
        ):
            c.missing(f"{label(k)} 缺本期财务数据。")
            continue
        if "销售额" in c.q and "利润" in c.q:
            if any("上期无入账" in s for s in item["issues"]):
                c.missing(f"{label(k)} 缺上期财务数据。")
            elif after > before and item["profit_delta"] < 0:
                matched.append(
                    (
                        k[1],
                        item["profit_delta"],
                        (
                            f"{label(k)} 销售额 {before:.2f} → {after:.2f}，"
                            f"贡献利润 {item['prev_contribution_profit']:.2f} → {item['contribution_profit']:.2f}，减少 {-item['profit_delta']:.2f}。"
                        ),
                    )
                )
            continue
        diff = now - old if growing else old - now
        if diff * 100 <= old * pct or diff < minimum:
            continue
        desc = f"{label(k)} · {old} → {now} 件，变化 {(now - old) / old:+.2%}"
        if item:
            if item["contribution_profit"] <= 0:
                continue
            desc += f"，贡献利润 {item['contribution_profit']:.2f}"
        rank = -diff
        if "库存" in c.q:
            row = stock.get((k[0], k[2]))
            if not row or row["cover_days"] is None:
                c.missing(f"{k[2]} 缺海外仓覆盖天数。")
                continue
            rank = row["cover_days"]
            if rank >= threshold(c.q):
                continue
            desc += f"，{row['warehouse_code']} 可售 {rank} 天"
        matched.append((k[1], rank, desc))
    c.show("sales_orders", "满足全部条件的商品", [s for _, _, s in sorted(matched)])
    if "库存" in c.q:
        c.notes.append(
            "各币种内优先核对覆盖最短的商品。"
            if matched
            else "没有符合全部条件的优先补货候选。"
        )


def ranking(c):
    c.period()
    data, ledger = c.sales_pair(), c.ledger()
    limit = top(c.q)
    loss = bool(re.search("为负|亏损|亏多少", c.q))
    for sid, cur in sorted({key[:2] for key in data}):
        rows = sorted(
            [
                (b[1], k, b[0])
                for k, (_, b) in data.items()
                if k[:2] == (sid, cur) and b[0]
            ],
            reverse=True,
        )
        total = sum(v for v, _, _ in rows)
        if not total:
            c.missing(f"{sid} 无有效销售额分母。")
            continue
        subset = rows[:limit]
        lines, profits = [], []
        for amount, k, units in subset:
            r = ledger.get(k)
            if not r or "本期无入账记录" in r["issues"]:
                c.missing(f"{label(k)} 缺财务流水。")
                continue
            p = D(str(r["contribution_profit"]))
            profits.append(p)
            if not loss or p < 0:
                lines.append(
                    f"{k[2]} 销售额 {amount:.2f}，贡献利润 {p:.2f}"
                    + (f"，平均每件亏 {-p / units:.2f} {cur}" if loss else "")
                )
        if not loss:
            part = sum(v for v, _, _ in subset)
            c.fact(
                "sales_orders",
                "集中度",
                f"{sid} 销售额前 {len(subset)} 款合计 {part:.2f}/{total:.2f} {cur}，占 {part / total:.2%}。"
                + (
                    f"合计贡献利润 {sum(profits):.2f} {cur}。"
                    if len(profits) == len(subset)
                    else ""
                ),
            )
        c.show(
            "get_profit_breakdown",
            f"{sid} · {cur}",
            lines,
            f"{sid} 销售额前 {len(subset)} 款中无负利润商品。",
        )


def profit_report(c):
    c.period()
    ledger = c.ledger()
    if not ledger:
        c.missing("所选期间无可核对的财务流水。")
        return
    if c.sku:
        for key, r in ledger.items():
            effects = "，".join(f"{v} {r['effects'][k]}" for k, v in LABELS.items())
            c.fact(
                "get_profit_breakdown",
                "贡献利润归因",
                f"{label(key)} · {r['prev_contribution_profit']:.2f} → "
                f"{r['contribution_profit']:.2f}，变动 {r['profit_delta']:+.2f}。{effects}。",
            )
            if r["issues"]:
                c.missing("、".join(r["issues"]))
        return
    c.check("finance", cost=True, money=True)
    T = m.FinancialTransaction
    stmt = select(T.store_id, T.currency, T.txn_date, T.txn_type, T.amount).where(
        T.store_id.in_(c.stores),
        T.txn_date.between(c.prev, c.end),
        T.txn_type.in_(LABELS),
    )
    groups = defaultdict(lambda: defaultdict(Counter))
    for sid, cur, day, kind, amount in c.rows(stmt):
        groups[sid, cur][day][kind] += amount
    for (sid, cur), daily_data in groups.items():
        profits = {
            d: 2 * row["revenue"] - sum(row.values()) for d, row in daily_data.items()
        }
        current = sorted(d for d in profits if d >= c.start)
        if len(current) < c.days:
            c.missing(f"{sid} 本期缺日流水，无法完整比较。")
            continue
        if "最低" in c.q:
            d = min(current, key=profits.get)
            tied = [t for t in current if profits[t] == profits[d]]
            text = (
                f"{sid} · 最低日 "
                + "、".join(map(str, tied))
                + f"，贡献利润 {profits[d]:.2f} {cur}。"
            )
            if len(tied) > 1:
                text += f"共 {len(tied)} 天并列，以下按首日比较。"
            for key in ("ad_spend", "refund"):
                avg = sum(daily_data[t][key] for t in current) / c.days
                val = daily_data[d][key]
                text += f"{LABELS[key]} {val:.2f}，日均 {avg:.2f}，差 {val - avg:+.2f} {cur}。"
        else:
            if len(profits) != 2 * c.days:
                c.missing(f"{sid} 上期日流水不完整。")
                continue
            a, b = (
                sum(p for d, p in profits.items() if (d >= c.start) == flag)
                for flag in (False, True)
            )
            text = f"{sid} · {a:.2f} → {b:.2f} {cur}。" + (
                f"由盈转亏，本期首次单日亏损 {next(d for d in current if profits[d] < 0)}。"
                if a > 0 > b
                else "未由盈转亏。"
            )
        c.fact("financial_transactions", "分日贡献利润", text)
