"""Read-only financial, marketing, customer support and system facts for Agent 10."""

import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select

from app.ai.registry import tool_registry
from app.core.config import settings
from app.domains.finance_rma import service as finance
from app.domains.sales_ads import service as ads
from app.domains.system.goals import list_goals
from app.models import entities as m

from .operations import reader


@reader("goal", "月度目标达成", r"目标.*(?:达成|完成|差多少)|达成率", "dashboard", scopes="s")
def goal(c):
    for r in list_goals(c.db, c.user)["items"]:
        if r["store_id"] not in c.stores or r["unit"] == "件":
            continue
        target = r["versions"][-1]["amount"]
        ratio = f"{r['done'] / target:.2%}" if target else "无法计算"
        c.record(
            "goal_versions", "dashboard", "targets", r["id"], f"{r['id']} · {c.day:%Y-%m}",
            f"目标 {target:g} {r['unit']}，"
            f"已完成 {r['done']} {r['unit']}，达成率 {ratio}。",
            currency=r["unit"],
        )
    c.notes.append("取驾驶舱目标版本及演示累计额，和订单样本分开统计。")


@reader("payment", "请款审批与付款", r"请款单|REQ-AP-|AP-PO-|付款单.*(?:审批|进度)|待(?:审批|支付|付款).*请款", "finance", cost=True)
def payment(c):
    P = m.PaymentRequest
    stmt = (
        select(P)
        .outerjoin(m.PurchaseOrder, P.po_id == m.PurchaseOrder.id)
        .where(m.PurchaseOrder.warehouse_id.in_(c.warehouses) | P.po_id.is_(None))
    )
    ref = re.search(r"(?:REQ-AP|AP-PO)-[A-Z0-9-]+", c.q, re.I)
    if c.ref_ids:
        stmt = stmt.where(P.req_no.in_(c.ref_ids))
    if ref:
        stmt = stmt.where((P.req_no == ref[0].upper()) | (P.id == ref[0].upper()))
    elif re.search("待审批|待终审", c.q):
        stmt = stmt.where(P.status == "pending_approval")
    elif re.search("待支付|待付款", c.q):
        stmt = stmt.where(P.status == "approved_pending_payment")
    elif re.search("已支付|已付款|付完", c.q):
        stmt = stmt.where(P.status == "paid")
    elif "驳回" in c.q:
        stmt = stmt.where(P.status == "rejected")
    phases = {
        "pending_approval": "等待具备终审权限的审批人审核",
        "approved_pending_payment": "已终审，等待财务登记付款",
        "paid": "已付款",
        "rejected": "已驳回",
    }
    rows = list(c.db.scalars(stmt.order_by(P.created_at.desc(), P.req_no)))
    c.fact("payment_requests", "请款单数", f"共 {len(rows)} 张请款单。")
    for row in c.preview(rows):
        c.record(
            "payment_requests", "finance", "payments", row.req_no, row.req_no,
            f"{row.amount} {row.currency} · {phases.get(row.status, row.status)}。",
            currency=row.currency,
        )


@reader(
    "settlement", "平台结算核对", r"平台结算|结算单|结算批次|结算.*(?:到账|差额|回款|到款)", "finance", cost=True, scopes="s"
)
def settlement(c):
    B = m.SettlementBatch
    for row in c.db.scalars(select(B).where(B.store_id.in_(c.stores), B.batch_type == "platform_settlement")):
        c.record(
            "settlement_batches", "finance", "settlements", row.batch_no, f"{row.batch_no} · {row.period_label}",
            f"应结 {row.expected_amount} {row.currency}，"
            f"结算单 {row.settled_amount} {row.currency}，差额 {row.diff_amount} {row.currency}，状态 {row.status}。",
            currency=row.currency,
        )
    c.notes.append("结算差额不等于未到账金额。到账请以资金流水确认记录为准。")


@reader("cash", "实际现金收付", r"现金|资金流水|实际(?:付|收)了", "finance", cost=True, scopes="s")
def cash(c):
    start = c.day - timedelta(days=c.day.weekday()) if re.search("本周|这周", c.q) else c.day.replace(day=1)
    if "今天" in c.q:
        start = c.day
    end = c.day
    if "上周" in c.q:
        end = c.day - timedelta(days=c.day.weekday() + 1)
        start = end - timedelta(days=6)
    direction = (
        "outflow" if re.search("付|支出|流出", c.q) else "inflow" if re.search("收到|流入", c.q) else None
    )
    sums = defaultdict(Decimal)
    entries = []
    for row in finance.cash_ledger(c.db, c.user, direction=direction)["items"]:
        if c.store and row["store_id"] != c.store:
            continue
        if start.isoformat() <= str(row["entry_date"])[:10] <= end.isoformat():
            entries.append(row)
            sums[row["currency"], row["direction"]] += Decimal(str(row["amount"]))
    for (cur, flow), amount in sums.items():
        label = "实付" if flow == "outflow" else "实收"
        c.fact("cash_ledger", label, f"{start} 至 {end}，{label} {amount:.2f} {cur}。", currency=cur)
    for row in c.preview(entries):
        label = "实付" if row["direction"] == "outflow" else "实收"
        c.record("cash_ledger", "finance", "ledger", row["entry_no"], row["entry_no"],
                 f"{row['entry_date']} · {label} {row['amount']} {row['currency']} · {row['ref_id']}",
                 currency=row["currency"])
    if not sums:
        c.missing(f"{start} 至 {end} 没有匹配的已登记流水，不能断言实际收付为零。")


@reader("invoices", "商业发票", r"(?:哪些|几张|多少|查看|列出)(?:商业)?发票[？?。]?$|商业发票(?:明细|列表|状态)", "finance", cost=True, scopes="s")
def invoices(c):
    invoice = m.CommercialInvoice
    rows = list(c.db.scalars(select(invoice).where(invoice.store_id.in_(c.stores))
                             .order_by(invoice.created_at.desc(), invoice.invoice_no)))
    c.fact("commercial_invoices", "发票数", f"当前范围共 {len(rows)} 张商业发票。")
    states = {"draft": "草稿", "confirmed": "已确认", "voided": "已作废"}
    for row in c.preview(rows):
        c.record("commercial_invoices", "finance", "invoices", row.invoice_no, row.invoice_no,
                 f"{row.store_id} · {row.amount} {row.currency} · {states.get(row.status, row.status)} · 汇率版本 {row.fx_version_no or '未登记'}",
                 currency=row.currency, store=row.store_id)


@reader("rate", "生效汇率版本", r"汇率|美元兑|英镑兑", "finance", cost=True)
def rate(c):
    R = m.ExchangeRateVersion
    stmt = (
        select(R)
        .where(R.status == "active", R.effective_from <= c.day)
        .order_by(R.effective_from.desc(), R.created_at.desc())
    )
    base = re.search("英镑|GBP|美元|USD|CNY|人民币", c.q, re.I)
    currencies = {"英镑": "GBP", "美元": "USD", "人民币": "CNY"}
    if base:
        stmt = stmt.where(R.base_currency == currencies.get(base[0], base[0].upper()))
    seen = set()
    for row in c.db.scalars(stmt):
        key = row.base_currency, row.quote_currency
        if key not in seen:
            c.record(
                "exchange_rate_versions", "finance", "fx", row.version_no, f"{row.base_currency} / {row.quote_currency}",
                f"业务日 {c.day}，1 {row.base_currency} = {row.rate} {row.quote_currency}，版本 {row.version_no}，{row.effective_from} 生效。",
            )
            seen.add(key)


@reader(
    "order_profit", "订单利润", r"订单.*(?:利润|最亏|亏损|赚钱)|(?:利润|亏损).*订单", "finance", cost=True, scopes="s"
)
def order_profit(c):
    c.user.require_module_access("sales")
    totals = defaultdict(Decimal)
    unknown = set()
    order = re.search(r"SO-[A-Z0-9-]+", c.q, re.I)
    data = finance.order_profits(c.db, c.user)
    for row in data["items"]:
        if row["store_id"] not in c.stores or (order and order[0].upper() != row["order_no"]):
            continue
        key = row["currency"], row["order_no"]
        if row["order_profit"] is None:
            unknown.add(key)
        else:
            totals[key] += row["order_profit"]
    for cur in sorted({key[0] for key in totals}):
        pairs = [(n, v) for (k, n), v in totals.items() if k == cur and (k, n) not in unknown]
        if re.search("亏损|最亏|为负|赔钱", c.q):
            pairs = [(n, v) for n, v in pairs if v < 0]
        elif re.search("盈利|赚钱|为正", c.q):
            pairs = [(n, v) for n, v in pairs if v > 0]
        if pairs:
            high = bool(re.search("最高|最赚", c.q))
            best = (max if high else min)(x[1] for x in pairs)
            ranked = re.search("最[高低亏赚]|最赚钱", c.q)
            selected = [(n, v) for n, v in pairs if not ranked or v == best]
            title = "指定订单" if order else "订单" if not ranked else "最高" if high else "最低"
            for name, amount in c.preview(selected):
                c.record("order_profits", "finance", "orders", name, name,
                         f"{title} · 订单利润 {amount:.2f} {cur}（共 {len(selected)} 单）。", currency=cur)
    if unknown:
        c.missing("成本缺失的订单未参与排名。")
    if totals and not c.records and not unknown:
        c.fact("order_profits", "匹配订单", "没有符合该利润条件的订单。")
    c.notes.extend([data["formula"], data["notice"]])


@reader(
    "simulation",
    "贡献利润静态试算",
    r"打[一二三四五六七八九\d.]+折|(?:广告费?|投放).*(?:上期一样|跟上期相同|停了.*利润|停投.*赚)",
    "finance",
    cost=True,
    scopes="sp",
)
def simulation(c):
    if re.search("停了|停投", c.q):
        c.fact(
            "scenario_limit",
            "因果边界",
            "停投不一定提高利润。广告费可能减少，销量和收入也可能下降。仅凭历史归因无法预测。",
        )
        return
    c.require_product()
    result = tool_registry.invoke(
        "get_profit_breakdown", db=c.db, user=c.user, sku_code=c.sku, store_id=c.store, days=7
    )
    discount = re.search(r"打([一二三四五六七八九\d.]+)折", c.q)
    for row in result["items"]:
        if not row["comparable"]:
            c.missing("存在缺失数据，不能完整试算。")
            continue
        if discount:
            token = discount[1]
            if not re.fullmatch(r"[一二三四五六七八九]|\d(?:\.\d+)?", token):
                raise ValueError("请按“打九折”或“打8.5折”提供折扣。")
            pct = (
                Decimal("零一二三四五六七八九".index(token) if token in "一二三四五六七八九" else token) / 10
            )
            delta = Decimal(str(row["revenue"])) * (pct - 1)
            assumption = "仅按折扣调整历史销售净收入，销量及其他成本费用不变"
        else:
            delta = Decimal(str(row["ad_spend_delta"]))
            assumption = "广告费回到上期，其他因素不变"
        cur = row["currency"]
        now = Decimal(str(row["contribution_profit"]))
        c.record(
            "get_profit_breakdown", "finance", "profit", c.sku, c.sku,
            f"{row['recent_range']} · {assumption}，贡献利润从 {now:.2f} {cur} "
            f"变为 {now + delta:.2f} {cur}，变化 {delta:+.2f} {cur}。",
            currency=cur,
        )
    c.notes.extend(["仅作敏感性试算，不预测销量或实际收益。", finance_formula()])


def finance_formula():
    return "贡献利润 = 销售净收入 − 商品成本 − 平台费用 − 广告费用 − 退款，未扣头程、仓储和管理费，不等于净利润。"


@reader(
    "ad_ops",
    "广告运营核对",
    r"分时|自动化规则|广告位|广告.*位置|站外引流|广告账单|广告活动.*(?:在投|开启|运行)|在投.*活动",
    "ads",
    scopes="sp",
)
def ad_ops(c):
    if not c.user.can_view_money:
        raise PermissionError("无金额查看权限。")
    if "自动化规则" in c.q:
        hits, protected = ads.evaluate(c.db, c.user, c.store)
        for r in hits:
            if c.sku and r.get("sku_code") != c.sku:
                continue
            c.record(
                "ad_automation_rules", "ads", "rules", r["rule_code"], r["rule_code"],
                f"{r.get('campaign_name') or r.get('campaign_id')} · {r['action_type']}", store=r.get("store_id"),
            )
        c.notes.append("仅按当前规则试算，未创建或执行草稿。")
    elif "站外" in c.q:
        stmt = select(m.OffsiteAdRecord).where(m.OffsiteAdRecord.store_id.in_(c.stores))
        if c.product:
            stmt = stmt.where(m.OffsiteAdRecord.sku_id == c.product.id)
        for row in c.db.scalars(stmt):
            c.record(
                "offsite_ad_records", "ads", "offsite", row.record_code, row.record_code,
                f"{row.store_id} · {row.channel} · 点击 {row.clicks} 次，归因销售额 {row.attributed_sales} {row.currency}。",
                currency=row.currency, store=row.store_id,
            )
        c.missing("站外记录没有归因订单数，不能用点击次数或销售金额代替。")
    elif "账单" in c.q:
        if c.sku:
            raise ValueError("账单按店铺核对，请去掉单品条件。")
        B = m.SettlementBatch
        for row in c.db.scalars(select(B).where(B.store_id.in_(c.stores), B.batch_type == "ad_billing")):
            c.record(
                "settlement_batches", "ads", "billing", row.batch_no, row.batch_no,
                f"{row.period_label} · 预期 {row.expected_amount} {row.currency}，"
                f"账单 {row.settled_amount} {row.currency}，差额 {row.diff_amount} {row.currency}，{row.diff_reason or row.status}。",
                currency=row.currency, store=row.store_id,
            )
        c.notes.append("账单核对结果不能替代实际银行扣款凭证。")
    elif "位置" in c.q or "广告位" in c.q:
        c.missing("现有广告位报表只分摊花费，没有位置级订单和点击明细，无法判定哪个位置转化最好。")
    else:
        A = m.AdCampaign
        stmt = select(A).where(A.store_id.in_(c.stores), A.status == "enabled")
        if c.product:
            stmt = stmt.where(A.sku_id == c.product.id)
        rows = list(c.db.scalars(stmt.order_by(A.store_id, A.id)))
        c.fact("ad_campaigns", "启用数量", f"活动主档有 {len(rows)} 个启用中的活动，含缺少日报的活动。")
        for r in c.preview(rows):
            c.record("ad_campaigns", "ads", "dayparting" if "分时" in c.q else "campaigns", r.id,
                     r.campaign_name, f"{r.store_id} · 日预算 {r.daily_budget} {r.currency} · 分时策略 {r.dayparting_policy_id or '未绑定'}。",
                     currency=r.currency, store=r.store_id)
        if "分时" in c.q:
            c.notes.append(
                "在广告中心的“分时调价与预算”选择站点和活动，按站点时区核对规则与时段，提交草稿并等待复核。"
            )


@reader("after_sales", "退货与退款单据",
        r"(?:哪些|几[张笔单条]|多少|待审|待处理|待确认|查询|查看|列出).{0,8}(?:退款|退货)(?:单|申请)|"
        r"(?:退款|退货)(?:单|申请).*(?:哪些|几[张笔单条]|多少|明细|状态|列表)|(?:RMA|RF)-[A-Z0-9-]+",
        "rma", scopes="sp")
def after_sales(c):
    refund = bool(re.search("退款|RF-", c.q, re.I))
    model = m.Refund if refund else m.ReturnOrder
    code = model.refund_no if refund else model.return_no
    label = "退款单" if refund else "退货单"
    stmt = (select(model, m.SKU.sku_code).join(m.SKU, m.SKU.id == model.sku_id)
            .where(model.store_id.in_(c.stores)))
    if c.ref_ids:
        stmt = stmt.where(code.in_(c.ref_ids))
    if not refund:
        if not c.warehouses:
            raise PermissionError("未授权退货仓库。")
        stmt = stmt.where(model.warehouse_id.in_(c.warehouses))
    if c.product:
        stmt = stmt.where(model.sku_id == c.product.id)
    if ref := re.search(r"(?:RF|RMA)-[A-Z0-9-]+", c.q, re.I):
        stmt = stmt.where(code == ref[0].upper())
    if "待审" in c.q:
        stmt = stmt.where(model.status == "requested")
    elif "待确认" in c.q and refund:
        stmt = stmt.where(model.status == "approved")
    elif "待处理" in c.q:
        stmt = stmt.where(model.status.not_in(("rejected", "closed", "refunded")))
    else:
        for phrase, status in [("已批准", "approved"), ("已授权", "authorized"), ("已收货", "received"),
                               ("已质检", "inspected"), ("已退款", "refunded"), ("已关闭", "closed"),
                               ("已驳回", "rejected"), ("已拒绝", "rejected")]:
            if phrase in c.q:
                stmt = stmt.where(model.status == status)
                break
    at = model.created_at if refund else model.requested_at
    rows = c.db.execute(stmt.order_by(at.desc(), code)).all()
    states = {"requested": "已申请", "authorized": "已授权", "received": "已收货", "inspected": "已质检",
              "approved": "已批准", "refunded": "已退款", "closed": "已关闭", "rejected": "已驳回"}
    c.fact(model.__tablename__, label, f"共 {len(rows)} 张{label}。")
    for row, sku in c.preview(rows):
        number = row.refund_no if refund else row.return_no
        text = f"{row.store_id} · {states.get(row.status, row.status)}"
        if not refund:
            text += f" · 申请 {row.requested_qty} 件，已收 {row.received_qty} 件"
        elif c.user.can_view_money:
            text += f" · {row.amount} {row.currency}"
        c.record(model.__tablename__, "rma", "refunds" if refund else "returns", number,
                 f"{number} · {sku}", text, store=row.store_id)


@reader(
    "support", "售后与反馈", r"来信|邮件模板|差评|负面.*feedback|客户消息|未回复|客[户服]工单", "rma", scopes="sp"
)
def support(c):
    if "差评" in c.q:
        R = m.ProductReview
        stmt = select(R, m.SKU.sku_code).join(m.SKU, m.SKU.id == R.sku_id).where(R.store_id.in_(c.stores), R.rating <= 3)
        if c.product:
            stmt = stmt.where(R.sku_id == c.product.id)
        labels = {"size_mismatch": "尺寸不符", "packaging_damaged": "包装破损", "unclassified": "未分类"}
        reviews = c.db.execute(stmt.order_by(R.created_at.desc(), R.review_no)).all()
        topics = Counter(labels.get(r.topic, r.topic) for r, _ in reviews)
        if topics:
            c.fact(
                "product_reviews",
                "低分主题",
                "低分评论按 3 星及以下统计，"
                + "、".join(f"{k} {n} 条" for k, n in topics.most_common())
                + "。样本不代表全部买家。",
            )
            for r, sku in c.preview(reviews):
                c.record("product_reviews", "rma", "reviews", r.review_no, f"{r.review_no} · {sku}",
                         f"{r.store_id} · {r.rating} 星 · {labels.get(r.topic, r.topic)}", store=r.store_id)
    elif "模板" in c.q:
        c.missing("消息中心只保留回复草稿，没有模板实际发送回执，无法统计发送次数。")
    else:
        T = m.CustomerTicket
        stmt = select(T).where(T.store_id.in_(c.stores)).order_by(T.created_at.desc(), T.ticket_no)
        if c.sku:
            stmt = stmt.where(T.sku_code == c.sku)
        if "feedback" in c.q.lower():
            pending = list(c.db.scalars(stmt.where(T.ticket_no.startswith("TKT-FB"))))
            rows = Counter(r.store_id for r in pending)
            c.fact(
                "customer_tickets",
                "Feedback 工单",
                "已登记 Feedback 工单："
                + ("、".join(f"{k} {v} 条" for k, v in rows.items()) or "未找到记录"),
            )
            c.missing("工单没有可靠的情绪分类，不能全部视为负面反馈。")
        else:
            pending = [
                r
                for r in c.db.scalars(stmt)
                if (r.status == "resolved") == bool(re.search("已解决|已办结|已结案", c.q))
                and not r.ticket_no.startswith("TKT-FB")
            ]
            if re.search("没有回复草稿|暂无回复草稿|无回复草稿", c.q):
                pending = [r for r in pending if not r.ai_reply_draft]
            elif "已有回复草稿" in c.q:
                pending = [r for r in pending if r.ai_reply_draft]
            state_label = "已办结" if re.search("已解决|已办结|已结案", c.q) else "未结"
            c.fact(
                "customer_tickets",
                state_label + "工单",
                f"可见{state_label}来信 {len(pending)} 封，其中 {sum(not r.ai_reply_draft for r in pending)} 封没有回复草稿。",
            )
            c.missing("没有平台发送回执，无法确认实际未回复数。")
        for ticket in c.preview(pending):
            status = "已办结" if ticket.status == "resolved" else "未办结"
            draft = "已有回复草稿" if ticket.ai_reply_draft else "暂无回复草稿"
            c.record("customer_tickets", "rma", "tickets", ticket.ticket_no,
                     f"{ticket.ticket_no} · {ticket.subject}",
                     f"{ticket.store_id} · {ticket.sku_code or '未关联商品'} · {status} · {draft}")


@reader(
    "access",
    "岗位授权与审计",
    r"员工账号|岗.*(?:哪些模块|模块权限)|运营.*(?:看|查).*站订单|(?:谁|审计).*修改.*采购单",
    "system",
)
def access(c):
    c.user.require_roles(["admin"])
    if "账号" in c.q:
        users = list(c.db.execute(select(m.User.id, m.User.display_name, m.User.username, m.User.job_title)
                                  .where(m.User.status == "active").order_by(m.User.username)))
        c.fact("users", "启用账号", f"当前启用 {len(users)} 个员工账号，无法据此确认实时在线人数。")
        for user in c.preview(users):
            c.record("users", "system", "users", user.id, user.display_name,
                     f"{user.username} · {user.job_title} · 已启用")
    elif "采购单" in c.q:
        start = datetime.now(timezone(timedelta(hours=8))).replace(hour=0, minute=0, second=0, microsecond=0)
        start = start.astimezone(timezone.utc).replace(tzinfo=None)
        A = m.AuditLog
        stmt = (
            select(A, m.User.display_name)
            .outerjoin(m.User, m.User.id == A.user_id)
            .where(
                A.resource_type == "purchase_order",
                A.created_at >= start,
                A.created_at < start + timedelta(days=1),
                A.result == "success",
            )
            .order_by(A.created_at.desc())
        )
        for log, name in c.db.execute(stmt.limit(12)):
            c.record("audit_logs", "system", "audit", log.resource_id, log.resource_id,
                     f"{log.created_at} UTC · {name or '未知账号'} · {log.action}")
        if not c.records:
            c.missing("上海时间今天未查到采购单的成功操作记录。")
    elif "运营" in c.q and "订单" in c.q:
        from app.core.security import scheduled_user

        sites = re.findall(r"([美英])国?站", c.q)
        if len(sites) != 2:
            raise ValueError("请指明运营所属站点和需要核对的订单站点。")
        source, target = ["store-amz-us" if x == "美" else "store-amz-uk" for x in sites]
        for uid in c.db.scalars(
            select(m.User.id).where(m.User.role == "operator", m.User.status == "active")
        ):
            u = scheduled_user(uid, c.db)
            if u.can_access_store(source):
                allowed = u.can_access_store(target) and u.can_access_module("sales")
                c.record(
                    "role_permissions", "system", "scope", u.user_id, "运营站点",
                    f"{u.display_name} 对{sites[1]}国站订单{'有' if allowed else '没有'}查看权限。",
                )
    else:
        role = next(
            (
                v
                for k, v in [
                    ("财务", "finance"),
                    ("仓库", "warehouse"),
                    ("采购", "buyer"),
                    ("运营", "operator"),
                ]
                if k in c.q
            ),
            None,
        )
        grant = c.db.get(m.RolePermission, role) if role else None
        if grant:
            c.record("role_permissions", "system", "roles", role, grant.title, f"授权模块为 {grant.allowed_modules}。")


@reader(
    "guide",
    "业务规则与入口",
    r"人工测试中心|(?:哪些|什么|用的|当前).*模型|商业发票.*(?:资料|材料|开具)|仅退款.*(?:凭证|证据|资料|材料)|不退货.*(?:退钱|退款).*证据|(?:利润|毛利).*(?:毛利|利润).*回事",
    "",
)
def guide(c):
    if "模型" in c.q:
        c.fact(
            "model_config",
            "模型",
            f"当前业务模型 {settings.llm_model}，快速分类和问数使用 {settings.llm_fast_model}。"
            if settings.qwen_enabled
            else "当前未启用在线模型，使用本地规则。",
        )
    elif "测试中心" in c.q:
        c.user.require_module_access("ai_workbench")
        if c.user.role != "admin":
            c.fact("ai_workbench", "人工测试中心", "人工测试中心仅向系统管理员开放。")
            return
        c.record(
            "ai_workbench", "ai_workbench", "runner", "smart_replenishment", "补货诊断",
            "在 AI 工作台选择目标 SKU，运行 Agent 12 诊断，检查销量窗口、在途、开放采购单、建议量及凭证。"
            "在人工测试中心打开需求核对表复查。仅验证时不要确认拟单。",
        )
    elif "发票" in c.q:
        c.user.require_module_access("finance")
        c.record(
            "commercial_invoices", "finance", "invoices", "", "开票前置项",
            "需要原销售订单编号和有效汇率版本。核对店铺、币种、数量、单价和原单总额，"
            "由财务登记草稿，再确认或作废。",
        )
    elif "退款" in c.q or "退钱" in c.q:
        c.fact(
            "refund_only_exception",
            "例外仅退款校验",
            "已发货订单申请例外仅退款，需提供有效政策编号、凭证和理由，核对原单、商品与剩余可退金额。"
            "普通退货退款另需完成收货质检。",
        )
        for code, rule in finance.REFUND_POLICIES.items():
            c.fact("refund_only_exception", code, f"{code} · {rule}")
        c.notes.append("以上为当前演示系统的申请校验，仍需人工审批。")
    else:
        c.fact(
            "finance_formula",
            "利润与毛利",
            "两者口径不同。毛利通常从收入扣除商品成本，系统还扣除平台费、广告费和退款。" + finance_formula(),
        )
