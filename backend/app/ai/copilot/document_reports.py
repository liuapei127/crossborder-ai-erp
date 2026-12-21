"""Document reconciliation. Keep missing milestones separate from zero matches."""

import re
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import select

from app.demo_milestones import milestones, workflow_date
from app.models import entities as m

from .analysis_scope import ONE, number


def pending(c):
    from app.domains.system.router import todos

    open_items = [r for r in todos(db=c.db, user=c.user)["items"] if r.status == "open"]
    due = milestones(c.db, "due_on", [r.id for r in open_items])
    overdue = sorted(
        (
            (date.fromisoformat(due[r.id]), r)
            for r in open_items
            if r.id in due and date.fromisoformat(due[r.id]) < c.day
        ),
        key=lambda pair: pair[0],
    )
    c.show(
        "system.todos",
        f"截至 {c.day} 本人可见逾期待办",
        [
            f"{r.title} · { {'warehouse': '仓库', 'buyer': '采购', 'finance': '财务'}.get(r.target_role, r.target_role or c.user.job_title or c.user.role) }"
            f" · 应于 {deadline} 完成，已逾期 {(c.day - deadline).days} 天。"
            + {
                "inventory": "再拖一天会延后退件放行或隔离，占用待检库位。",
                "procurement": "再拖一天可能延误交付差异核实和供应商结算。",
                "finance": "推迟可能影响付款和结算。",
            }.get(r.target_module, "推迟会延后后续复核。")
            for deadline, r in overdue
        ],
    )
    if open_items and not due:
        c.missing("未找到承诺完成时间，不能按创建日期推算逾期。")
    elif len(open_items) > len(due):
        c.notes.append(
            f"另有 {len(open_items) - len(due)} 条未设截止日的提醒，不计入逾期。"
        )


def purchase(c):
    c.check("procurement")
    P, L = m.PurchaseOrder, m.PurchaseOrderItem
    base = (
        select(P, m.Supplier.name)
        .join(m.Supplier, m.Supplier.id == P.supplier_id)
        .where(P.warehouse_id.in_(c.warehouses))
    )
    if "补货建议" in c.q or "转单" in c.q:
        R = m.ReplenishmentRecommendation
        links = defaultdict(set)
        for p, _ in c.rows(
            base.where(P.source_recommendation_id.is_not(None), P.status != "cancelled")
        ):
            links[p.source_recommendation_id].add(p.po_no)
        recs = c.rows(select(R).where(R.target_warehouse_id.in_(c.warehouses)))
        lines = []
        for (r,) in recs:
            nos = links[r.id]
            state = (
                "、".join(sorted(nos))
                if nos
                else ("待处理" if r.status == "open" else r.status)
            )
            lines.append(
                f"{r.rec_no} · {state}" + ("，需复核重复转单" if len(nos) > 1 else "")
            )
        c.show(
            "replenishment_recommendations",
            "补货建议转单",
            lines,
            "当前授权仓未查到已保存的补货建议，没有可核对的转单、待处理或重复转单记录。即时试算不计入。",
        )
        return
    if re.search("准时率|次品率|送检", c.q):
        c.period()
        R, I = m.PurchaseReceipt, m.PurchaseReceiptItem
        receipts = c.rows(
            base.add_columns(R.received_at, I.received_qty, I.damaged_qty, I.hold_qty)
            .join(R, R.po_id == P.id)
            .join(I, I.receipt_id == R.id)
            .where(
                R.status == "posted",
                R.warehouse_id.in_(c.warehouses),
                R.received_at < datetime.combine(c.end + ONE, time.min),
            )
        )
        lots, dates, qc = {}, {}, defaultdict(Counter)
        for p, name, at, received, damaged, held in receipts:
            if at.date() >= c.start:
                qc[name].update(total=received, bad=damaged, pending=held)
            lots[p.id] = (p, name)
            dates[p.id] = max(dates.get(p.id, at.date()), at.date())
        if "准时率" in c.q:
            rates = defaultdict(Counter)
            for pid, (p, name) in lots.items():
                if p.status == "received" and dates[pid] >= c.start and p.expected_date:
                    rates[name].update(total=1, good=int(dates[pid] <= p.expected_date))
            c.show(
                "purchase_receipts",
                "供应商准时率，由低到高",
                [
                    f"{name} · {v['good']}/{v['total']} 单，{v['good'] / v['total']:.2%}"
                    for name, v in sorted(
                        rates.items(),
                        key=lambda pair: pair[1]["good"] / pair[1]["total"],
                    )
                ],
                "期间没有可确认全部交齐的可比采购单，无法排名。",
            )
            c.notes.append(
                "同一采购单以最后一批全部收齐日对比承诺日。部分到货不按已准时交付统计。只要最后一批逾期，整单计为延迟。"
            )
            if not rates:
                c.missing("缺少完整交货样本，不能确定准时率最低的供应商。")
        else:
            rates = [
                (a["bad"] / a["total"], name, a) for name, a in qc.items() if a["total"]
            ]
            c.show(
                "purchase_receipt_items",
                "入库质检次品率，由高到低",
                [
                    f"{name} · 送检 {v['total']} 件，次品 {v['bad']} 件，待复检 {v['pending']} 件，次品率 {rate:.2%}"
                    for rate, name, v in sorted(rates, reverse=True)
                ],
            )
            c.notes.append(
                "只含已过账批次，供应商或批次样本过少时不能据此判定整体质量。"
            )
        return
    rows = c.rows(
        base.add_columns(L, m.SKU.sku_code)
        .join(L, L.po_id == P.id)
        .join(m.SKU, m.SKU.id == L.sku_id)
        .where(
            P.status.in_(["approved", "partially_received"]),
            P.expected_date < c.day,
            L.received_qty < L.ordered_qty,
        )
        .order_by(m.Supplier.name, P.expected_date)
    )
    c.show(
        "purchase_orders",
        f"截至 {c.day} 逾期未到齐",
        [
            f"{name} · {p.po_no} · {sku} 欠 {line.ordered_qty - line.received_qty} 件，逾期 {(c.day - p.expected_date).days} 天"
            for p, name, line, sku in rows
        ],
    )


def payments(c):
    c.check("finance", money=True, cost=True)
    P, O = m.PaymentRequest, m.PurchaseOrder
    names = {"pending_approval": "待审批", "approved_pending_payment": "已批待付"}
    rows = c.rows(
        select(P)
        .outerjoin(O, O.id == P.po_id)
        .where(
            O.warehouse_id.in_(c.warehouses) | P.po_id.is_(None), P.status.in_(names)
        )
    )
    as_of = workflow_date(c.day)
    c.notes.append(
        f"等待天数按上海操作日 {as_of} 的自然日差计算。待审从申请日算起，待付从批准日算起。"
    )
    sums = Counter()
    for (p,) in rows:
        sums[p.status, p.currency] += p.amount
        at = p.approved_at if p.status == "approved_pending_payment" else p.created_at
        wait = (as_of - (at + timedelta(hours=8)).date()).days if at else None
        if wait is None or wait < 0:
            duration = "等待时间待核实"
            c.missing(
                f"{p.req_no} 的状态时间 {at or '缺失'} 与操作日 {as_of} 无法比较。"
            )
        else:
            duration = f"自 {(at + timedelta(hours=8)).date()} 起已等 {wait} 天"
        c.fact(
            "payment_requests",
            "请款",
            f"{p.req_no} · {names[p.status]} · {p.amount} {p.currency} · {duration}",
        )
    for status, title in names.items():
        total = "、".join(
            f"{v:.2f} {cur}" for (s, cur), v in sums.items() if s == status
        )
        c.fact("payment_requests", title, title + "合计：" + (total or "无单据"))


def returns(c):
    c.check("rma")
    R, F, O, T = m.ReturnOrder, m.Refund, m.SalesOrder, m.FinancialTransaction
    if "退款" in c.q and "金额" in c.q:
        c.check("finance", money=True)
        c.period()
        stmt = (
            select(F.currency, m.SKU.sku_code, F.id, F.order_id, T.amount)
            .join(m.SKU, m.SKU.id == F.sku_id)
            .join(
                T,
                (T.ref_id == F.id)
                & (T.store_id == F.store_id)
                & (T.sku_id == F.sku_id)
                & (T.currency == F.currency),
            )
            .where(
                F.store_id.in_(c.stores),
                F.status == "refunded",
                T.txn_type == "refund",
                T.ref_type == "refund",
                T.txn_date.between(c.start, c.end),
            )
        )
        groups = defaultdict(lambda: [Decimal(0), set(), set()])
        for cur, sku, rid, oid, amount in c.rows(stmt):
            row = groups[cur, sku]
            row[0] += amount
            row[1].add(rid)
            row[2].add(oid)
        c.show(
            "refunds",
            "按入账日、原币退款金额降序",
            [
                f"{sku} · {amount:.2f} {cur} · {len(ids)} 笔退款，{len(orders)} 张原单"
                for (cur, sku), (amount, ids, orders) in sorted(
                    groups.items(), key=lambda x: (x[0][0], -x[1][0])
                )
            ],
        )
        return
    if "退款" in c.q:
        c.check("sales")
        c.check("inventory")
        stmt = (
            select(F, O.order_no, R)
            .join(O, (O.id == F.order_id) & (O.store_id == F.store_id))
            .outerjoin(R, (R.id == F.return_id) & (R.store_id == F.store_id))
            .where(
                F.status == "refunded",
                F.store_id.in_(c.stores),
                R.warehouse_id.in_(c.warehouses) | F.return_id.is_(None),
            )
        )
        rows = c.rows(stmt)
        refs = {ret.return_no for _, _, ret in rows if ret}
        tx = m.InventoryTransaction
        posted = Counter()
        if refs:
            # The stock service uses return_no (not the database primary key).
            # Pending inspection is a separate non-sellable inbound transaction.
            from app.domains.inventory.return_units import KINDS

            for ref, wh, sku, qty in c.rows(
                select(tx.ref_id, tx.warehouse_id, tx.sku_id, tx.qty_delta).where(
                    tx.ref_type == "return_order",
                    tx.ref_id.in_(refs),
                    tx.warehouse_id.in_(c.warehouses),
                    tx.txn_type.in_(KINDS.values()),
                )
            ):
                posted[ref, wh, sku] += qty
        lines, exempt = [], []
        for f, no, ret in rows:
            if f.refund_type in {"refund_only_exception", "cancel_refund"}:
                exempt.append(
                    f"{no} · {f.refund_no} · "
                    + (
                        "仅退款"
                        if f.refund_type == "refund_only_exception"
                        else "取消退款"
                    )
                )
                continue
            if not ret:
                lines.append(f"{no} · {f.refund_no} · 未关联可核对的退货单")
                c.missing("需补充退货单关联，不能将缺失关联推定为仅退款。")
                continue
            qty = posted[ret.return_no, ret.warehouse_id, ret.sku_id]
            if qty >= ret.requested_qty and ret.received_qty >= ret.requested_qty:
                continue
            lines.append(
                f"{no} · {f.refund_no} · {ret.return_no} · 申请 {ret.requested_qty} 件，"
                f"已收 {ret.received_qty} 件，查到入库过账 {qty} 件"
            )
            if qty < ret.received_qty:
                c.missing(
                    "存在收货记录但入库流水不足，请核对历史过账和仓库凭证。不能据此认定实物未到或直接补记。"
                )
        c.show("inventory_transactions", "退款后待核对入库的单据", lines)
        c.show("refunds", "无需退货", exempt, "未见仅退款或取消退款的例外单据。")
        return
    stmt = (
        select(R, m.SKU.sku_code)
        .join(m.SKU, m.SKU.id == R.sku_id)
        .where(R.store_id.in_(c.stores), R.warehouse_id.in_(c.warehouses))
    )
    if re.search("待检|没质检|未质检", c.q):
        age = number(c.q, r"超过(\d+)天", 3)
        pending = []
        rows = c.rows(stmt)
        signed = milestones(c.db, "signed_on", [r.id for r, _ in rows])
        for r, sku in rows:
            qty = max(
                r.hold_qty or 0, r.received_qty - r.qc_sellable_qty - r.qc_damaged_qty
            )
            if qty > 0:
                if r.id not in signed:
                    c.missing(f"{r.return_no} 缺少签收日期，未按申请日推算。")
                    continue
                received = date.fromisoformat(signed[r.id])
                days = (c.day - received).days
                if days <= age:
                    continue
                pending.append(
                    f"{r.return_no} · {sku} · {c.db.get(m.Warehouse, r.warehouse_id).name} · "
                    f"{received} 签收，已等 {days} 天 · 待检 {qty} 件，不计入可售"
                )
        c.show("return_orders", f"截至 {c.day} 已签收超过 {age} 天未质检", pending)
        return
    c.period()
    groups = defaultdict(Counter)
    labels = {
        "size_mismatch": "尺寸不符",
        "packaging_damaged": "包装破损",
        "buyer_remorse": "买家改变主意",
        "quality_defect": "质量问题",
        "unclassified": "未分类",
        "not_as_described": "描述不符",
        "wrong_item": "发错货",
    }
    for r, sku in c.rows(
        stmt.where(
            R.requested_at >= datetime.combine(c.start, time.min),
            R.requested_at < datetime.combine(c.end + ONE, time.min),
        )
    ):
        groups[sku][labels.get(r.reason_category, r.reason_category)] += 1
    c.show(
        "return_orders",
        "按申请日统计的退货原因",
        [
            f"{sku} · 共 {sum(v.values())} 单，"
            + "，".join(
                f"{k} {n} 单（{n / sum(v.values()):.1%}）" for k, n in v.most_common()
            )
            for sku, v in groups.items()
        ],
    )
    c.notes.append(
        "仅按已登记原因统计，包装破损与商品破损分开，未分类记录不推定为错发。"
    )
