"""Daily procurement patrol. All operational data is re-read under the viewer's current scope."""
import asyncio
from datetime import date, datetime, timedelta, timezone
import json
import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.audit import write_audit_log
from app.core.database import SessionLocal
from app.core.security import employee_context
from app.domains.system.router import create_handoff_todo
from app.models.entities import (
    AuditLog, HandoffTodo, Listing, RolePermission, Shipment, SKU, Store,
    Supplier, SupplierQuote, User, utcnow,
)
from . import service
from .arrivals import list_arrivals
from .decision import digest
from .guards import PlanConflict
from .recovery import excess

LOG = logging.getLogger(__name__)
CN = timezone(timedelta(hours=8))


def require_view(user):
    user.require_roles(["admin", "buyer", "approver"])
    user.require_module_access("procurement")
    if not user.can_view_money or not user.can_view_cost:
        raise PermissionError("无权查看采购风险")


def visible_skus(db, user):
    stmt = (select(SKU).join(Listing).join(Store, Store.id == Listing.store_id)
            .where(SKU.status == "active", Listing.listing_status == "active", Store.status == "active"))
    if user.role != "admin" and "*" not in user.allowed_store_ids:
        stmt = stmt.where(Store.id.in_(user.allowed_store_ids))
    return db.scalars(stmt.distinct().order_by(SKU.sku_code)).all()


def price_alerts(db, sku):
    quotes = db.scalars(select(SupplierQuote).join(Supplier).where(SupplierQuote.sku_id == sku.id,
        Supplier.status == "active").order_by(Supplier.id, SupplierQuote.version_no.desc()))
    seen = {}
    for quote in quotes:
        seen.setdefault(quote.supplier_id, []).append(quote)
    for rows in seen.values():
        new = rows[0]
        if new.currency != sku.currency:
            continue
        if len(rows) > 1 and rows[1].currency == new.currency:
            old = rows[1].unit_cost
        elif new.supplier_id == sku.default_supplier_id:
            old = sku.unit_cost
        else:
            continue
        if old and old > 0 and new.unit_cost > old:
            yield f"{db.get(Supplier, new.supplier_id).name} · {new.currency} {old:.2f} → {new.unit_cost:.2f}，重新比价"


def patrol(db, user):
    require_view(user)
    today = service.decision_day()
    rows, scanned = [], 0
    chasing = set(db.scalars(select(HandoffTodo.ref_id).where(
        HandoffTodo.ref_type == "a12_chase", HandoffTodo.status == "open")))
    from .portfolio import outcomes
    skus = visible_skus(db, user)
    history = list(outcomes(db, user, {s.id for s in skus}))
    for sku in skus:
        try:
            p = service.compute_replenishment_plan(db, sku.sku_code, user=user, transit_days=15)
        except PermissionError:
            continue
        scanned += 1
        flags = []

        def flag(kind, text, priority=1, **extra):
            flags.append(dict(kind=kind, text=text, priority=priority, **extra))

        for review in history:
            if review["sku"] == sku.sku_code and review["follow"] in ("销量偏差较大", "销量待补齐"):
                text = f"{review['po_no']} · {review['follow']}，首周预测 {review['forecast']} 件"
                if review["actual"] is not None:
                    text += f"，实际 {review['actual']} 件"
                flag("采购复盘", text, review_id=review["id"])
        fresh = p["freshness"]
        if fresh.get("sync_alerts"):
            flag("销量同步异常", "请在销量导入区查看失败原因并补同步")
        if fresh.get("gaps"):
            flag("销量日期缺失", "请补齐店铺报告后拟单")
        if fresh["status"] == "warning":
            flag("销量临期", f"销量截至 {fresh['through']}，{fresh['expires']} 后将暂停智能拟单，请更新销量")
        elif fresh["status"] in ("expired", "missing"):
            flag("销量待更新", "销量已过期或缺少店铺销售日期，暂停智能拟单", 0)
        for alert in excess(db, user, sku):
            flag("超采风险", f"逾期原单恢复 {alert['recovered']} 件，预计超采 {alert['qty']} 件，"
                 f"按替代单单价估算占用 {alert['currency']} {alert['amount']:.2f}。{alert['advice']}。",
                 0, recovery=alert)
        if not p["demand_scope"]["resolved"]:
            flag("数据待核", p["data_limitations"][0])
        if p["priority"] == "P0" or p["stockout_gap_days"]:
            cover = p["overseas_cover_days"] if p["has_overseas_scope"] else p["cover_days"]
            flag("缺货风险", f"当前可售约 {cover} 天，总提前期 {p['total_lead_time_days']} 天，核对在途及补货", 0)
        for e in p["supply_events"]:
            if e["reason"] == "已逾期":
                days = (today - date.fromisoformat(e["eta"])).days
                text = f"{e['ref']} · 原定 {e['eta']}，逾期 {days} 天，{e['qty']} 件未抵扣"
                if e["kind"] == "po":
                    flag("采购逾期", text, 0, po_id=e["po_id"], eta=e["eta"], chasing=e["po_id"] in chasing)
                elif e["kind"] == "transfer":
                    flag("调拨逾期", f"已锁待发 · {text}", 0)
                else:
                    flag("物流延误", text, 0)
            elif e["reason"] in ("缺少 ETA", "余额与货件不符"):
                flag("数据待核", f"{e['ref']} · {e['reason']}，暂不抵扣")
            elif e["kind"] == "shipment":
                cargo = db.scalar(select(Shipment).where(Shipment.shipment_no == e["ref"],
                    Shipment.sku_id == sku.id, Shipment.warehouse_id == e["warehouse_id"]))
                if cargo and (cargo.status == "delayed" or (cargo.estimated_eta and cargo.planned_eta
                        and cargo.estimated_eta > cargo.planned_eta)):
                    flag("物流延误", f"{e['ref']} · 最新预计 {e['eta']}，按更新后的到仓日复核")
        week = p["sales_windows"]["7"]["qty"]
        prev = p["sales_windows"]["14"]["qty"] - week
        if p["sales_windows"]["14"]["days"] == 14 and prev and abs(week-prev) >= prev * .3:
            flag("销量上涨" if week > prev else "销量下降",
                 f"近 7 天 {week} 件，上周 {prev} 件，变化 {(week/prev-1):+.0%}，复核备货量")
        if p["transfer_alert"]:
            flag("调拨机会", f"国内可用 {p['domestic_available']} 件，核对发仓时效和已安排数量")
        if p["slow_moving_alert"]:
            flag("库存积压", p["slow_moving_note"])
        for text in price_alerts(db, sku):
            flag("报价上涨", text)
        for note in p["data_limitations"]:
            if any(key in note for key in ("数据已过期", "缺失", "样本仅")):
                flag("数据待核", note)
        if flags:
            flags.sort(key=lambda f: f["priority"])
            rows.append(dict(sku=sku.sku_code, title=sku.title, qty=p["recommended_qty"], flags=flags,
                             priority=flags[0]["priority"], as_of=p["data_as_of"]))
    rows.sort(key=lambda row: (row["priority"], row["sku"]))
    return dict(demo=True, day=today.isoformat(), scanned=scanned, rows=rows, history=history,
                urgent=sum(r["priority"] == 0 for r in rows), arrivals=list_arrivals(db, user))


def close_chase(db, po):
    for todo in db.scalars(select(HandoffTodo).where(HandoffTodo.ref_type == "a12_chase",
            HandoffTodo.ref_id == po.id, HandoffTodo.status == "open")):
        todo.status, todo.is_read, todo.resolved_at = "done", True, utcnow()


def follow_po(db, user, po_id, previous, expected=None):
    require_view(user)
    user.require_roles(["buyer", "admin"])
    user.require_action("purchase")
    po = service._po(db, user, po_id)
    if (po.status not in ("approved", "partially_received") or po.expected_date != previous
            or previous >= service.decision_day()):
        raise PlanConflict("订单状态或原交期已变化，请刷新")
    visible = {s.id for s in visible_skus(db, user)}
    if not all(i.sku_id in visible for i in po.items):
        raise PermissionError("没有全部订单明细的访问权限")
    if expected:
        if expected < service.decision_day():
            raise ValueError("新交期不能早于今天")
        service.apply_purchase_order_change(db, user=user, po_id=po.id,
            reason="Agent 12 逾期跟进 · 采购员重新确认交期", expected_date=expected)
        return "已记录新交期并关闭催货待办"
    exists = db.scalar(select(HandoffTodo.id).where(HandoffTodo.ref_type == "a12_chase",
        HandoffTodo.ref_id == po.id, HandoffTodo.status == "open"))
    if not exists:
        create_handoff_todo(db, target_role="buyer", target_module="procurement", target_tab="risk",
            ref_type="a12_chase", ref_id=po.id, warehouse_id=po.warehouse_id, source_user_id=user.user_id,
            todo_type="follow_up", title=f"{po.po_no} · 逾期催货", detail=f"原定 {previous}，请联系供应商核实新交期。")
        write_audit_log(db, user_id=user.user_id, action="procurement.chase", resource_type="purchase_order",
                        resource_id=po.po_no)
    return "已有催货待办" if exists else "已创建内部催货待办，未外发消息"


def daily_id(user):
    return "a12-" + digest([user.user_id, service.decision_day().isoformat()])[:32]


def run_daily(db, user):
    require_view(user)
    key = daily_id(user)
    if db.get(AuditLog, key):
        return False
    report = patrol(db, user)
    counts = dict(scanned=report["scanned"], urgent=report["urgent"], risks=len(report["rows"]))
    log = write_audit_log(db, user_id=user.user_id, action="procurement.daily_patrol",
        resource_type="replenishment", resource_id=report["day"], detail=json.dumps(counts))
    log.id = key
    db.flush()  # unique primary key serializes multiple workers, including the todo below
    for prior in db.scalars(select(HandoffTodo).where(HandoffTodo.ref_type == "a12_daily",
            HandoffTodo.target_user_id == user.user_id, HandoffTodo.status == "open")):
        prior.status, prior.is_read, prior.resolved_at = "done", True, utcnow()
    if counts["risks"]:
        create_handoff_todo(db, target_user_id=user.user_id, target_module="procurement", target_tab="risk",
            ref_type="a12_daily", ref_id=report["day"], todo_type="review",
            title=f"Agent 12 · {report['day']} 采购巡检", detail=f"演示数据 · {counts['risks']} 个商品需关注，"
            f"其中 {counts['urgent']} 个紧急，进入采购风险中心复核。")
    return True


def tick():
    with SessionLocal() as db:
        ids = db.scalars(select(User.id).where(User.status == "active", User.role.in_(("buyer", "admin")))).all()
    for uid in ids:
        with SessionLocal() as db:
            actor = None
            try:
                employee = db.get(User, uid)
                if employee and employee.status == "active" and employee.role in ("buyer", "admin"):
                    actor = employee_context(employee, db.get(RolePermission, employee.role))
                    if actor.can_access_module("procurement") and run_daily(db, actor):
                        db.commit()
            except IntegrityError:
                db.rollback()
                if not actor or not db.get(AuditLog, daily_id(actor)):
                    LOG.exception("Agent 12 巡检事务失败")
            except Exception:
                LOG.exception("Agent 12 账号巡检失败，将自动重试")


async def schedule():
    from .amazon import tick as sync_sales
    while True:
        try:
            await asyncio.to_thread(sync_sales)
            if datetime.now(CN).hour >= 8:
                await asyncio.to_thread(tick)
        except Exception:
            LOG.exception("Agent 12 巡检暂不可用，将自动重试")
        await asyncio.sleep(300)
