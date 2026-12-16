"""销售履约与广告中心。库存过账和跨岗位交接均加入调用方事务。"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import re
from typing import Annotated, Literal
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.audit import write_audit_log
from app.core.database import get_db
from app.core.security import UserContext, get_current_user
from app.domains.inventory import outbound_lots
from app.domains.inventory.service import post_outbound
from app.domains.finance_rma.service import settle_batch
from app.domains.sales_ads import service as svc
from app.domains.system.router import create_handoff_todo
from app.models.entities import (
    AIActionDraft, AdAutomationRule, AdCampaign, AdCreativeAsset, AdDaypartingPolicy,
    AdKeywordFact, AuditLog, HandoffTodo, Listing, OffsiteAdRecord, OrderRiskRule, SKU, SalesOrder,
    SalesOrderItem, SettlementBatch, Shipment, Store, utcnow,
)

router = APIRouter(prefix="/api/sales-ads", tags=["销售订单与广告投放"])


def actor(user: UserContext = Depends(get_current_user)):
    try:
        yield user
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc


DB = Annotated[Session, Depends(get_db)]
Actor = Annotated[UserContext, Depends(actor)]
Money = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]
Budget = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
Qty = Annotated[int, Field(gt=0, le=2147483647)]
AdType = Literal["SP", "SB", "SD"]
AdFilter = Literal["SP", "SB", "SD", "ALL"]


class Input(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)


def uid(prefix):
    return f"{prefix}-{uuid.uuid4().hex}"


def audit(db, user, action, obj, detail=None):
    write_audit_log(db, user_id=user.user_id, action=action, resource_type=obj.__tablename__,
                    resource_id=obj.id, detail=detail)


def resolve(db, ref, store_id):
    db.execute(update(HandoffTodo).where(
        HandoffTodo.ref_id == ref, HandoffTodo.status == "open",
        or_(HandoffTodo.store_id.is_(None), HandoffTodo.store_id == store_id),
    ).values(status="done", is_read=True, resolved_at=utcnow()))


def get_store(db, user, store_id):
    user.require_store_access(store_id)
    store = db.get(Store, store_id)
    if not store:
        raise HTTPException(404, "店铺不存在")
    return store


def scoped_row(db, user, model, key, *, for_update=False):
    obj = db.get(model, key, with_for_update=for_update)
    if not obj:
        raise HTTPException(404, "记录不存在")
    user.require_store_access(obj.store_id)
    return obj


def store_listing(db, store_id, sku_id):
    listing = db.scalar(select(Listing).where(Listing.store_id == store_id, Listing.sku_id == sku_id))
    if not listing:
        raise HTTPException(400, "该 SKU 未关联指定店铺")
    return listing


class OrderImport(Input):
    store_id: str
    platform_order_no: str = Field(min_length=1, max_length=80)
    msku: str | None = Field(None, min_length=1, max_length=64)
    sku_id: str | None = None
    qty: Qty
    unit_price: Money
    paid: bool = True
    fulfillment_channel: Literal["fba", "fbm"] = "fba"
    order_type: Literal["normal", "gift", "replacement"] = "normal"
    reason: str = Field(default="", max_length=255)

    @model_validator(mode="after")
    def check_price(self):
        if self.order_type == "normal":
            if self.unit_price <= 0:
                raise ValueError("普通订单单价必须大于零")
        elif self.unit_price != 0 or not self.reason:
            raise ValueError("赠品和补发单须为零价且注明原因")
        return self


class Pair(Input):
    sku_id: str
    create_listing: bool = False
    qty: Qty | None = None
    unit_price: Money | None = None


class Freeze(Input):
    reason: str = Field(default="", max_length=255)


class ShipOrderRequest(Input):
    batch_allocations: list[outbound_lots.Pick] = Field(default_factory=list, max_length=32)
    unbatched_qty: int | None = Field(default=None, strict=True, ge=0, le=2147483647)
    order_item_id: str
    warehouse_id: str = "wh-fba-us"
    ship_qty: Qty
    carrier: str = Field(default="UPS-Demo", min_length=1, max_length=64)
    request_key: str = Field(min_length=4, max_length=80)


def special_orders(db, ids):
    # A dedicated immutable registration event retains the type and original justification.
    rows = db.execute(select(AuditLog.resource_id, AuditLog.action, AuditLog.detail).where(
        AuditLog.resource_type == SalesOrder.__tablename__, AuditLog.resource_id.in_(ids),
        AuditLog.action.in_(("sales.gift", "sales.replacement"))))
    return {order_id: (action.split(".")[1], reason) for order_id, action, reason in rows}


def validate_order_price(db, order, price):
    if order.id in special_orders(db, [order.id]):
        if price != 0:
            raise HTTPException(400, "赠品或补发单不允许改为收费订单")
    elif price <= 0:
        raise HTTPException(400, "普通订单单价必须大于零，请核对订单来源")


def order_dict(db, o, sku_codes=None, store_codes=None, registrations=None):
    if registrations is None:
        registrations = special_orders(db, [o.id])
    kind, reason = registrations.get(o.id, ("normal", ""))
    msku, qty, price = svc.pending_line(o)
    lines = [{"id": i.id, "sku_id": i.sku_id,
              "sku_code": sku_codes[i.sku_id] if sku_codes is not None else db.get(SKU, i.sku_id).sku_code,
              "ordered_qty": i.ordered_qty, "shipped_qty": i.shipped_qty,
              "remaining_qty": i.ordered_qty - i.shipped_qty, "unit_price": float(i.unit_price)}
             for i in o.items]
    return {
        "id": o.id, "order_no": o.order_no, "platform_order_no": o.platform_order_no,
        "store_id": o.store_id,
        "store_code": store_codes[o.store_id] if store_codes is not None else db.get(Store, o.store_id).store_code,
        "order_date": o.order_date, "currency": o.currency, "status": o.status,
        "fulfillment_channel": o.fulfillment_channel, "delivered_at": o.delivered_at,
        "review_status": svc.review_state(o), "frozen_reason": o.frozen_reason,
        "order_type": kind, "reason": reason,
        "previous_status": o.previous_status, "msku_raw": msku, "items": lines,
        "total_amount": float(sum(i.unit_price * i.ordered_qty for i in o.items) if lines else qty * price),
    }


@router.get("/orders")
def list_sales_orders(db: DB, user: Actor, store_id: str | None = None,
                      limit: int = Query(30, ge=1, le=100), q: str | None = None,
                      status: str | None = None, review_status: str | None = None):
    user.require_module_access("sales")
    stmt = select(SalesOrder).where(SalesOrder.store_id.in_(svc.store_ids(db, user, store_id)))
    if q:
        code = select(SKU.id).where(SKU.sku_code.icontains(q.strip(), autoescape=True))
        stmt = stmt.where(or_(
            SalesOrder.order_no.icontains(q.strip(), autoescape=True),
            SalesOrder.platform_order_no.icontains(q.strip(), autoescape=True),
            SalesOrder.items.any(SalesOrderItem.sku_id.in_(code)),
        ))
    if status:
        stmt = stmt.where(SalesOrder.status == status)
    if review_status:
        stmt = stmt.where(svc.REVIEW_STATE == review_status)
    stmt = stmt.options(selectinload(SalesOrder.items)).order_by(
        SalesOrder.order_date.desc(), SalesOrder.id.desc()).limit(limit)
    orders = db.scalars(stmt).all()
    sku_ids = {i.sku_id for o in orders for i in o.items}
    sku_codes = dict(db.execute(select(SKU.id, SKU.sku_code).where(SKU.id.in_(sku_ids))).all())
    store_codes = dict(db.execute(select(Store.id, Store.store_code).where(
        Store.id.in_({o.store_id for o in orders}))).all())
    registrations = special_orders(db, [o.id for o in orders])
    # Pairing can create an MSKU alias only for an existing listing in this store.
    mapping_stores = {o.store_id for o in orders if o.status == "mapping_exception"}
    choices = {}
    if mapping_stores:
        for sid, sku_id, code, title in db.execute(
            select(Listing.store_id, SKU.id, SKU.sku_code, SKU.title)
            .join(SKU, SKU.id == Listing.sku_id).where(Listing.store_id.in_(mapping_stores))
            .distinct().order_by(SKU.sku_code)
        ):
            choices.setdefault(sid, []).append({"id": sku_id, "sku_code": code, "title": title})
    items = [order_dict(db, o, sku_codes, store_codes, registrations) for o in orders]
    for item in items:
        if item["status"] == "mapping_exception":
            item["pairing_skus"] = choices.get(item["store_id"], [])
    return {"demo": True, "items": items}


def add_line(order, sku_id, qty, price):
    order.items.append(SalesOrderItem(id=uid("soi"), sku_id=sku_id, ordered_qty=qty, unit_price=price))


@router.post("/orders/import")
def import_order(body: OrderImport, db: DB, user: Actor):
    user.require_action("ops")
    store = get_store(db, user, body.store_id)
    lookup = select(SalesOrder).where(SalesOrder.store_id == store.id,
                                      SalesOrder.platform_order_no == body.platform_order_no)
    existing = db.scalar(lookup)
    if existing:
        return {"demo": True, "duplicate_skipped": True, "order": order_dict(db, existing)}
    if body.msku:
        listing = db.scalar(select(Listing).where(Listing.store_id == store.id, Listing.msku == body.msku))
        if body.sku_id and (not listing or listing.sku_id != body.sku_id):
            raise HTTPException(400, "MSKU 与指定 SKU 映射不符")
    elif body.sku_id:
        listing = store_listing(db, store.id, body.sku_id)
    else:
        raise HTTPException(400, "需提供 MSKU 或 SKU")
    order = SalesOrder(id=uid("so"), order_no=f"SO-{store.marketplace}-{uuid.uuid4().hex[:14].upper()}",
                       store_id=store.id, platform_order_no=body.platform_order_no,
                       currency=store.currency, order_date=date.today(),
                       fulfillment_channel=body.fulfillment_channel,
                       status="paid" if body.paid or body.order_type != "normal" else "unpaid")
    if listing:
        order.msku_raw = listing.msku
        add_line(order, listing.sku_id, body.qty, body.unit_price)
        order_total = Decimal(body.qty) * body.unit_price
        for rule in db.scalars(select(OrderRiskRule).where(OrderRiskRule.enabled.is_(True))):
            hit = None
            if rule.max_amount is not None and order_total > rule.max_amount:
                hit = f"金额 {order.currency} {order_total:.2f} 超过风控阈值 {rule.max_amount:.2f}"
            elif rule.blocked_keyword and rule.blocked_keyword.lower() in (body.platform_order_no + " " + (order.msku_raw or "")).lower():
                hit = f"命中风控关键词 {rule.blocked_keyword}"
            if hit:
                order.previous_status = order.status
                order.status = "frozen"
                order.review_status = "frozen"
                order.frozen_reason = f"命中风控规则 {rule.rule_code}: {hit}"
                create_handoff_todo(
                    db, title=f"{order.order_no} 命中订单风控待复核", target_role="operator",
                    target_module="sales", ref_type="sales_order", ref_id=order.order_no,
                    source_role=user.role, source_user_id=user.user_id, store_id=order.store_id,
                    detail=order.frozen_reason,
                )
                break
    else:
        order.status = "mapping_exception"
        # 字段上限 100 字符，固定前缀加数量、单价后仍可完整保留 64 字符 MSKU。
        order.msku_raw = f"v1:{body.qty}:{body.unit_price:.2f}:{body.msku}"
    db.add(order)
    audit(db, user, "sales.import", order, body.platform_order_no)
    if body.order_type != "normal":
        audit(db, user, f"sales.{body.order_type}", order, body.reason)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(lookup)
        if not existing:
            raise
        return {"demo": True, "duplicate_skipped": True, "order": order_dict(db, existing)}
    return {"demo": True, "duplicate_skipped": False, "order": order_dict(db, order)}


def editable(db, user, order_id, *, allow_frozen=False):
    user.require_action("ops")
    # 发货、审核和冻结在同一订单行上串行，避免用旧审核结果出库。
    order = scoped_row(db, user, SalesOrder, order_id, for_update=True)
    if not allow_frozen and svc.frozen(order):
        raise HTTPException(400, "订单处于冻结状态，请先解冻")
    return order


def save_order(db, user, order, action, *, detail=None):
    if action in ("review", "freeze", "unfreeze") and order.review_status in ("reviewed", "frozen"):
        resolve(db, order.order_no, order.store_id)
    audit(db, user, f"sales.{action}", order, f"{order.order_no} {detail or order.frozen_reason or order.status}")
    db.commit()
    return {"demo": True, "order": order_dict(db, order)}


@router.post("/orders/{order_id}/pair-msku")
def pair_msku(order_id: str, body: Pair, db: DB, user: Actor):
    order = editable(db, user, order_id)
    if order.status != "mapping_exception" or order.items:
        raise HTTPException(400, "仅未配对订单可执行配对")
    msku, qty, price = svc.pending_line(order)
    source = store_listing(db, order.store_id, body.sku_id)
    mapped = db.scalar(select(Listing).where(Listing.store_id == order.store_id, Listing.msku == msku))
    if mapped and mapped.sku_id != body.sku_id:
        raise HTTPException(409, "MSKU 已映射至其他 SKU")
    if body.create_listing and not mapped:
        if not msku:
            raise HTTPException(400, "缺少原始 MSKU")
        db.add(Listing(id=uid("lst"), store_id=order.store_id, msku=msku, sku_id=body.sku_id,
                       title=source.title, asin=source.asin))
    price = price if body.unit_price is None else body.unit_price
    validate_order_price(db, order, price)
    add_line(order, body.sku_id, body.qty or qty, price)
    order.status, order.msku_raw = ("paid" if price == 0 else "unpaid"), msku
    return save_order(db, user, order, "pair_msku")


@router.post("/orders/{order_id}/mark-paid")
def mark_paid(order_id: str, db: DB, user: Actor):
    order = editable(db, user, order_id)
    if order.status != "unpaid" or not order.items:
        raise HTTPException(400, "仅已配对未付款订单可标记付款")
    for item in order.items:
        validate_order_price(db, order, item.unit_price)
    order.status = "paid"
    return save_order(db, user, order, "mark_paid")


@router.post("/orders/{order_id}/cancel")
def cancel(order_id: str, db: DB, user: Actor):
    order = editable(db, user, order_id)
    if order.status not in ("mapping_exception", "unpaid") or any(i.shipped_qty for i in order.items):
        raise HTTPException(400, "已付款、已发货或已取消订单不可取消")
    order.status = "cancelled"
    return save_order(db, user, order, "cancel")


@router.post("/orders/{order_id}/review")
def review(order_id: str, db: DB, user: Actor):
    order = editable(db, user, order_id)
    if (order.status not in ("unpaid", "paid", "partially_shipped")
            or svc.review_state(order) != "pending_verify"):
        raise HTTPException(400, "仅待核实且尚未完成履约的订单可核实，请刷新订单状态")
    order.review_status, order.frozen_reason = "reviewed", None
    return save_order(db, user, order, "review")


@router.post("/orders/{order_id}/freeze")
def freeze(order_id: str, body: Freeze, db: DB, user: Actor):
    order = editable(db, user, order_id)
    if not body.reason:
        raise HTTPException(400, "冻结原因不能为空")
    if order.status not in ("mapping_exception", "unpaid", "paid", "partially_shipped"):
        raise HTTPException(400, "当前订单状态不可冻结，已取消、已发货或已妥投的订单请核对履约记录")
    order.previous_status, order.status = order.status, "frozen"
    if order.review_status == "reviewed":
        order.review_status, order.frozen_reason = "frozen", body.reason
    else:
        # 保留原始异常供解冻后复核，本次冻结原因另记入审计。
        order.review_status = "pending_verify"
        order.frozen_reason = order.frozen_reason or body.reason
    return save_order(db, user, order, "freeze", detail=body.reason)


@router.post("/orders/{order_id}/unfreeze")
def unfreeze(order_id: str, db: DB, user: Actor):
    order = editable(db, user, order_id, allow_frozen=True)
    if not svc.frozen(order) or (order.status == "frozen" and not order.previous_status):
        raise HTTPException(400, "订单未冻结或缺少冻结前状态")
    order.status = order.previous_status or order.status
    order.previous_status = None
    if order.review_status == "frozen":
        order.review_status, order.frozen_reason = "reviewed", None
    return save_order(db, user, order, "unfreeze")


@router.get("/orders/{order_id}/outbound-lots")
def order_lots(order_id: str, order_item_id: str, warehouse_id: str, db: DB, user: Actor):
    user.require_module_access("sales")
    user.require_action("ops")
    user.require_warehouse_access(warehouse_id)
    order = scoped_row(db, user, SalesOrder, order_id)
    item = next((i for i in order.items if i.id == order_item_id), None)
    if not item:
        raise HTTPException(404, "订单明细不存在")
    try:
        return outbound_lots.options(db, user, item, warehouse_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/orders/{order_id}/ship")
def ship_sales_order(order_id: str, payload: ShipOrderRequest, db: DB, user: Actor):
    user.require_module_access("sales")
    if db.get_bind().dialect.name == "sqlite":
        conn = db.connection()
        if not conn.connection.driver_connection.in_transaction:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
    order = editable(db, user, order_id, allow_frozen=True)
    user.require_warehouse_access(payload.warehouse_id)
    state = svc.review_state(order)
    if state == "frozen":
        raise HTTPException(400, "订单处于冻结状态，禁止发货")
    if state != "reviewed":
        raise HTTPException(400, "订单尚未审核通过，请先核实订单再发货")
    item = next((i for i in order.items if i.id == payload.order_item_id), None)
    if not item:
        raise HTTPException(404, "订单明细不存在")
    existing_ship = db.scalar(select(Shipment).where(Shipment.request_key == payload.request_key))
    if existing_ship:
        if (existing_ship.order_id, existing_ship.warehouse_id, existing_ship.sku_id, existing_ship.qty,
                existing_ship.carrier) != (
                order.id, payload.warehouse_id, item.sku_id, payload.ship_qty, payload.carrier):
            raise HTTPException(409, "发货幂等键已用于其他请求")
        try:
            original = outbound_lots.replay(db, user, order, item, existing_ship, payload)
        except ValueError as exc:
            raise HTTPException(409, "发货行、批次分配或原始出库凭证不符") from exc
        return {
            **original,
            "idempotent_replay": True, "shipment_no": existing_ship.shipment_no,
            "order_no": order.order_no, "order_status": order.status,
        }
    if order.status not in ("paid", "partially_shipped"):
        raise HTTPException(400, f"订单当前状态为 {order.status}，不允许发货")
    validate_order_price(db, order, item.unit_price)
    remaining = item.ordered_qty - item.shipped_qty
    if payload.ship_qty > remaining:
        raise HTTPException(status_code=400, detail=f"发货量 {payload.ship_qty} 超过待发量 {remaining}")

    try:
        picks, unbatched = outbound_lots.prepare(db, user, item, payload)
        txn, balance, replay = post_outbound(
            db,
            user=user,
            sku_id=item.sku_id,
            warehouse_id=payload.warehouse_id,
            qty=payload.ship_qty,
            ref_type="sales_order",
            ref_id=order.order_no,
            request_key=payload.request_key,
            note=f"销售订单 {order.order_no} 发货出库",
        )
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "出库请求键冲突，请刷新重试") from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if replay:
        raise HTTPException(409, "幂等键已用于其他库存事务")
    item.shipped_qty += payload.ship_qty
    all_shipped = all(i.shipped_qty >= i.ordered_qty for i in order.items)
    order.status = "shipped" if all_shipped else "partially_shipped"

    shipment = Shipment(
        id=f"shp-{uuid.uuid4().hex[:10]}",
        shipment_no=f"SHP-{uuid.uuid4().hex[:8].upper()}",
        shipment_type="sales_fulfillment",
        order_id=order.id,
        warehouse_id=payload.warehouse_id,
        sku_id=item.sku_id,
        qty=payload.ship_qty,
        carrier=payload.carrier,
        tracking_no=f"TRK-{uuid.uuid4().hex[:10].upper()}",
        status="shipped",
        request_key=payload.request_key,
    )
    db.add(shipment)
    try:
        manifest = outbound_lots.record(db, user, item, shipment, txn, picks, unbatched)
        db.commit()
    except (IntegrityError, ValueError) as exc:
        db.rollback()
        raise HTTPException(409, "批次或出库凭证冲突，请刷新重试") from exc

    return {
        **outbound_lots.public_picks(manifest),
        "idempotent_replay": False,
        "shipment_no": shipment.shipment_no,
        "order_no": order.order_no,
        "order_status": order.status,
        "inventory_txn_no": txn.txn_no,
        "remaining_available": balance.available,
    }


@router.post("/orders/{order_id}/deliver")
def deliver_order(order_id: str, db: DB, user: Actor):
    order = editable(db, user, order_id)
    if order.status == "delivered":
        return {"demo": True, "idempotent_replay": True, "order": order_dict(db, order)}
    if order.status != "shipped":
        raise HTTPException(400, f"仅已发货订单可确认签收（当前状态 {order.status}）")
    order.status = "delivered"
    order.delivered_at = utcnow()
    for shipment in db.scalars(select(Shipment).where(Shipment.order_id == order.id)):
        shipment.status = "delivered"
    return {"idempotent_replay": False, **save_order(db, user, order, "deliver")}


class OrderRiskRuleInput(Input):
    rule_code: str = Field(min_length=1, max_length=48)
    name: str = Field(min_length=1, max_length=120)
    max_amount: Money | None = None
    blocked_keyword: str | None = Field(default=None, max_length=100)
    enabled: bool = True


@router.get("/order-rules")
def list_order_rules(db: DB, user: Actor):
    user.require_module_access("sales")
    return {"demo": True, "items": [
        fields(r, "id", "rule_code", "name", "max_amount", "blocked_keyword", "enabled", "created_at")
        for r in db.scalars(select(OrderRiskRule).order_by(OrderRiskRule.created_at.desc()))
    ]}


@router.post("/order-rules")
def create_order_rule(body: OrderRiskRuleInput, db: DB, user: Actor):
    user.require_action("ops")
    code = body.rule_code.strip().upper()
    if db.scalar(select(OrderRiskRule.id).where(OrderRiskRule.rule_code == code)):
        raise HTTPException(400, "风控规则编码已存在")
    if body.max_amount is None and not body.blocked_keyword:
        raise HTTPException(400, "请至少配置一项风控条件（金额上限或拦截关键词）")
    row = OrderRiskRule(
        id=uid("orr"), rule_code=code, name=body.name.strip(),
        max_amount=body.max_amount, blocked_keyword=body.blocked_keyword.strip() if body.blocked_keyword else None,
        enabled=body.enabled,
    )
    db.add(row)
    audit(db, user, "sales.order_rule_create", row, code)
    db.commit()
    return {"demo": True, **fields(row, "id", "rule_code", "name", "max_amount", "blocked_keyword", "enabled", "created_at")}


def ads_reader(user: Actor):
    user.require_module_access("ads")
    return user


def ads_writer(user: Actor):
    user.require_action("ads")
    return user


Reader = Annotated[UserContext, Depends(ads_reader)]
Writer = Annotated[UserContext, Depends(ads_writer)]


@router.get("/ads/summary")
def get_ad_summary(db: DB, user: Reader, days: int = Query(7, ge=1, le=30),
                   store_id: str | None = None, ad_type: AdFilter = "SP"):
    report = svc.AdReport(db, user, store_id, ad_type, days)
    return {"demo": True, "date_range": report.date_range, "sources": sorted(report.sources),
            "formula": "ACOS = SUM(spend) / SUM(attributed_sales); ROAS = SUM(attributed_sales) / SUM(spend)（按店铺/币种/归因窗口分别聚合）",
            "items": report.campaign_rows(False)}


@router.get("/ads/dashboard")
def dashboard(db: DB, user: Reader, store_id: str | None = None,
              ad_type: AdFilter = "SP", days: int = 7):
    if days not in (7, 14, 30):
        raise HTTPException(400, "仅支持 7、14、30 天")
    return svc.AdReport(db, user, store_id, ad_type, days).dashboard()


def fields(obj, *names):
    result = {}
    for name in names:
        value = getattr(obj, name)
        if isinstance(value, Decimal):
            value = float(value)
        elif isinstance(value, datetime) and value.tzinfo is None:
            # SQLite 回读时会丢失 UTC 时区，保证提交回执与账单列表格式一致。
            value = value.replace(tzinfo=timezone.utc)
        result[name] = value
    return result


def draft_dict(d):
    return dict(**fields(d, "id", "action_type", "title", "status", "created_by", "created_at",
                         "expires_at", "approved_by", "request_key"), draft_id=d.id,
                payload=json.loads(d.payload_json), evidence=json.loads(d.evidence_json))


def _same_draft_payload(action: str, existing: dict, incoming: dict) -> bool:
    if existing.get("reason", "") != incoming.get("reason", ""):
        return False
    if action == "ad_budget_update":
        return (
            existing.get("store_id") == incoming.get("store_id")
            and existing.get("campaign_id") == incoming.get("campaign_id")
            and existing.get("currency") == incoming.get("currency")
            and existing.get("new_budget") == incoming.get("new_budget")
        )
    if action == "ad_negative_keywords":
        return (
            existing.get("store_id") == incoming.get("store_id")
            and sorted(existing.get("keyword_ids") or []) == sorted(incoming.get("keyword_ids") or [])
        )
    return existing == incoming


def draft(db, user, action, title, payload, evidence, *, request_key: str | None = None):
    user.require_action("ads")
    user.require_store_access(payload["store_id"])
    d = AIActionDraft(id=uid("ad"), action_type=action, title=title, created_by=user.user_id,
                      request_key=request_key or uid("req"), expires_at=utcnow() + timedelta(days=7),
                      payload_json=json.dumps(payload, ensure_ascii=False),
                      evidence_json=json.dumps(evidence, ensure_ascii=False))
    db.add(d)
    create_handoff_todo(db, target_role="approver", target_module="ads", target_tab="billing",
                        source_role=user.role, source_user_id=user.user_id, ref_type="ai_action_draft",
                        ref_id=d.id, title=title, store_id=payload["store_id"], todo_type="approval")
    audit(db, user, "ads.draft", d, action)
    return draft_dict(d)


def submit(db, user, action, title, payload, evidence, *, request_key: str | None = None):
    def replay():
        existing = db.scalar(select(AIActionDraft).where(AIActionDraft.request_key == request_key))
        if existing is None:
            return None
        if (existing.created_by != user.user_id or existing.action_type != action
                or not _same_draft_payload(action, json.loads(existing.payload_json), payload)):
            raise HTTPException(409, "幂等键已用于其他草稿请求")
        user.require_store_access(payload["store_id"])
        return {"demo": True, "idempotent_replay": True, "draft_id": existing.id, "draft": draft_dict(existing)}

    if request_key and (previous := replay()):
        return previous
    try:
        result = draft(db, user, action, title, payload, evidence, request_key=request_key)
        db.commit()
    except IntegrityError:
        db.rollback()
        if request_key and (previous := replay()):
            return previous
        raise
    return {"demo": True, "idempotent_replay": False, "draft_id": result["id"], "draft": result}


class CampaignInput(Input):
    store_id: str
    sku_id: str
    ad_type: AdType = "SP"
    campaign_name: str = Field(min_length=1, max_length=160)
    daily_budget: Budget
    bidding_strategy: str = Field(default="dynamic_down_only", min_length=1, max_length=48)


class CampaignPatch(Input):
    status: Literal["enabled", "paused", "archived"]


class BudgetInput(Input):
    new_budget: Budget = Field(validation_alias=AliasChoices("new_budget", "daily_budget", "new_daily_budget"))
    reason: str = ""
    request_key: str | None = Field(default=None, min_length=4, max_length=80)


def campaign_dict(c):
    return fields(c, "id", "store_id", "sku_id", "ad_type", "campaign_name", "currency", "daily_budget",
                  "bidding_strategy", "status", "dayparting_policy_id")


@router.get("/ads/campaigns")
def campaigns(db: DB, user: Reader, store_id: str | None = None, ad_type: AdFilter = "ALL"):
    report = svc.AdReport(db, user, store_id, ad_type)
    return dict(demo=True, date_range=report.date_range, sources=sorted(report.sources), items=report.campaign_rows())


@router.post("/ads/campaigns")
def new_campaign(body: CampaignInput, db: DB, user: Writer):
    store = get_store(db, user, body.store_id)
    store_listing(db, store.id, body.sku_id)
    c = AdCampaign(id=uid("cmp"), **body.model_dump(), currency=store.currency)
    db.add(c)
    audit(db, user, "ads.campaign_create", c)
    db.commit()
    return dict(demo=True, campaign=campaign_dict(c))


@router.patch("/ads/campaigns/{campaign_id}")
def patch_campaign(campaign_id: str, body: CampaignPatch, db: DB, user: Writer):
    c = scoped_row(db, user, AdCampaign, campaign_id)
    c.status = body.status
    audit(db, user, "ads.campaign_status", c, c.status)
    db.commit()
    return dict(demo=True, campaign=campaign_dict(c))


@router.post("/ads/campaigns/{campaign_id}/budget-draft")
def budget_draft(campaign_id: str, body: BudgetInput, db: DB, user: Writer):
    c = scoped_row(db, user, AdCampaign, campaign_id)
    payload = dict(store_id=c.store_id, campaign_id=c.id, currency=c.currency,
                   old_budget=float(c.daily_budget), new_budget=float(body.new_budget), reason=body.reason)
    return submit(db, user, "ad_budget_update", f"预算调整 · {c.campaign_name}", payload, campaign_dict(c),
                  request_key=body.request_key)


@router.get("/ads/keywords")
def get_keywords(db: DB, user: Reader, campaign_id: str | None = None,
                 sku_code: str | None = None, term_type: str | None = None, store_id: str | None = None):
    if campaign_id:
        scoped_row(db, user, AdCampaign, campaign_id)
    rows = svc.keywords(db, user, store_id, campaign_id, sku_code)
    missing = bool(sku_code and not any(r["term_type"] == "search_term" for r in rows))
    return dict(demo=True, items=[r for r in rows if not term_type or r["term_type"] == term_type],
                missing_search_term_report=missing,
                message="该 SKU 近 7 天暂无买家搜索词报告，保留实际归因转化展示" if missing else None)


class Negative(Input):
    keyword_ids: list[str] = Field(min_length=1, max_length=200)
    reason: str = ""
    request_key: str | None = Field(default=None, min_length=4, max_length=80)


def _negative_candidates(db, user, keyword_ids):
    rows = [scoped_row(db, user, AdKeywordFact, key, for_update=True) for key in sorted(set(keyword_ids))]
    if any(k.status != "enabled" for k in rows):
        raise HTTPException(409, "所选关键词已否词或已停用，请刷新后重新选择")
    if any(k.clicks < 10 for k in rows):
        raise HTTPException(400, "小样本保护：点击不足 10 次禁止批量否词")
    if any(k.term_type != "search_term" for k in rows):
        raise HTTPException(400, "仅支持对买家搜索词(search_term)提交否词，投放关键词请调整竞价或暂停")
    return rows


@router.post("/ads/keywords/negative-draft")
def negative(body: Negative, db: DB, user: Writer):
    rows = _negative_candidates(db, user, body.keyword_ids)
    if len({k.store_id for k in rows}) != 1:
        raise HTTPException(400, "请按店铺分别提交")
    evidence = [fields(k, "id", "campaign_id", "keyword_text", "clicks", "orders", "spend", "currency") for k in rows]
    return submit(db, user, "ad_negative_keywords", f"否词审核 · {len(rows)} 条",
                  dict(store_id=rows[0].store_id, campaign_id=rows[0].campaign_id,
                       keyword_ids=[k.id for k in rows], reason=body.reason), evidence,
                  request_key=body.request_key)


@router.get("/ads/keyword-expander")
def expander(db: DB, user: Reader, store_id: str | None = None, sku_code: str | None = None):
    stmt = select(Listing, SKU.sku_code).join(SKU).where(Listing.store_id.in_(svc.store_ids(db, user, store_id)))
    if sku_code:
        stmt = stmt.where(SKU.sku_code == sku_code)
    items = []
    for listing, code in db.execute(stmt):
        for source in ("title", "bullet_points", "keywords"):
            text = getattr(listing, source) or ""
            terms = re.split(r"[,;，；\n]+", text) if source == "keywords" else re.findall(r"[\w-]{3,}", text)
            for term in sorted({t.strip().lower() for t in terms if t.strip()} - {"for", "the", "and", "with"}):
                items.append(dict(store_id=listing.store_id, sku_code=code, listing_id=listing.id,
                                  source=source, keyword_text=term))
    return dict(demo=True, items=items)


class Bind(Input):
    campaign_id: str
    policy_id: str
    store_id: str | None = None


@router.get("/ads/dayparting")
def dayparting(store_id: str, db: DB, user: Reader):
    store = get_store(db, user, store_id)
    zones = {"US": "America/Los_Angeles", "UK": "Europe/London"}
    policies = [dict(**fields(p, "id", "name", "marketplace", "timezone", "currency", "est_weekly_saving", "status"),
                     schedule=json.loads(p.schedule_json)) for p in db.scalars(select(AdDaypartingPolicy).where(
                         AdDaypartingPolicy.marketplace == store.marketplace, AdDaypartingPolicy.currency == store.currency))]
    heatmap = []
    for i, day in enumerate(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")):
        for hour in range(24):
            peak = 18 <= hour <= 22
            clicks = 10 + (i * 7 + hour * 3) % 9 + 12 * peak
            orders = 1 + int(peak) + int(clicks % 5 == 0)
            spend = Decimal(clicks) * Decimal("0.75")
            heatmap.append(dict(day=day, hour=hour, spend=float(spend),
                                cvr_pct=svc.ratio(orders, clicks, 100), acos_pct=svc.ratio(spend, orders * 25, 100)))
    return dict(demo=True, timezone=zones.get(store.marketplace, "UTC"), currency=store.currency,
                policies=policies, heatmap=heatmap, simulated=True)


@router.post("/ads/dayparting/bind-draft")
def bind(body: Bind, db: DB, user: Writer):
    c = scoped_row(db, user, AdCampaign, body.campaign_id)
    store = get_store(db, user, body.store_id or c.store_id)
    p = db.get(AdDaypartingPolicy, body.policy_id)
    if not p or p.status != "enabled" or (store.id, store.marketplace, store.currency) != (c.store_id, p.marketplace, p.currency):
        raise HTTPException(400, "分时策略与店铺不匹配或已停用")
    return submit(db, user, "ad_dayparting_bind", f"绑定分时策略 · {c.campaign_name}",
                  dict(store_id=c.store_id, campaign_id=c.id, policy_id=p.id),
                  dict(timezone=p.timezone, schedule=json.loads(p.schedule_json)))


RuleAction = Literal["negative_keyword", "decrease_budget", "increase_budget", "skip"]


class RuleParams(Input):
    model_config = ConfigDict(extra="forbid")
    min_spend: float = Field(30, ge=0, allow_inf_nan=False)
    currency: str = Field("USD", min_length=3, max_length=8)
    orders: int = Field(0, ge=0)
    min_clicks: int = Field(10, ge=10)
    clicks_lt: int = Field(10, ge=10)
    acos_gt: float = Field(45, ge=0, allow_inf_nan=False)
    acos_lt: float = Field(25, gt=0, allow_inf_nan=False)
    cover_lt: float = Field(7, ge=0, allow_inf_nan=False)
    cover_gte: float = Field(14, ge=0, allow_inf_nan=False)
    percent: float = Field(20, gt=0, lt=100)


class RuleInput(Input):
    rule_code: str = Field(min_length=1, max_length=48)
    name: str = Field(min_length=1, max_length=120)
    condition_text: str = ""
    action_type: RuleAction
    params: RuleParams = Field(default_factory=RuleParams)
    enabled: bool = False


class RulePatch(Input):
    name: str | None = Field(None, min_length=1, max_length=120)
    condition_text: str | None = None
    params: RuleParams | None = None
    enabled: bool | None = None


def rule_dict(r):
    return dict(**fields(r, "id", "rule_code", "name", "condition_text", "action_type", "enabled"),
                params=json.loads(r.params_json))


@router.get("/ads/rules")
def rules(db: DB, user: Writer):
    return dict(demo=True, items=[rule_dict(r) for r in db.scalars(select(AdAutomationRule))])


@router.post("/ads/rules")
def new_rule(body: RuleInput, db: DB, user: Writer):
    if db.scalar(select(AdAutomationRule.id).where(AdAutomationRule.rule_code == body.rule_code)):
        raise HTTPException(409, "规则编号重复")
    r = AdAutomationRule(id=uid("rule"), **body.model_dump(exclude={"params"}),
                         params_json=body.params.model_dump_json(exclude_unset=True))
    db.add(r)
    audit(db, user, "ads.rule_create", r)
    db.commit()
    return dict(demo=True, rule=rule_dict(r))


@router.patch("/ads/rules/{rule_id}")
def patch_rule(rule_id: str, body: RulePatch, db: DB, user: Writer):
    r = db.get(AdAutomationRule, rule_id)
    if not r:
        raise HTTPException(404, "规则不存在")
    for k, v in body.model_dump(exclude_none=True, exclude_unset=True).items():
        if k == "params":
            r.params_json = json.dumps({**json.loads(r.params_json), **v})
        else:
            setattr(r, k, v)
    audit(db, user, "ads.rule_update", r)
    db.commit()
    return dict(demo=True, rule=rule_dict(r))


class DryRun(Input):
    create_drafts: bool = False
    store_id: str | None = None


@router.post("/ads/rules/dry-run")
def dry_run(db: DB, user: Reader, body: DryRun = DryRun()):
    if body.create_drafts:
        user.require_action("ads")
    hits, protected = svc.evaluate(db, user, body.store_id)
    drafts = []
    if body.create_drafts:
        # Lock and recheck after the rule scan, before creating any approval tasks.
        _negative_candidates(db, user, [kid for hit in hits for kid in hit.get("keyword_ids", [])])
        for hit in hits:
            payload = {key: hit[key] for key in ("store_id", "currency", "campaign_id", "rule_code")}
            if "keyword_ids" in hit:
                action = "ad_negative_keywords"
                payload["keyword_ids"] = hit["keyword_ids"]
            else:
                action = "ad_budget_update"
                payload.update(old_budget=hit["daily_budget"], new_budget=hit["new_budget"])
            drafts.append(draft(db, user, action, f"{hit['rule_code']} · {hit['sku_code']}", payload, hit))
        db.commit()
    return dict(demo=True, hits=hits, protected_items=protected, drafts=drafts)


class AssetInput(Input):
    store_id: str
    sku_id: str
    ad_type: AdType
    title: str = Field(min_length=1, max_length=200)
    version_label: str = Field("v1.0", min_length=1, max_length=24)


def asset_dict(a):
    return fields(a, "id", "asset_code", "store_id", "sku_id", "ad_type", "title", "version_label",
                  "impressions", "ctr_pct", "cvr_pct", "review_status")


@router.get("/ads/placements-assets")
def placements(db: DB, user: Reader, store_id: str | None = None, ad_type: AdFilter = "ALL"):
    report = svc.AdReport(db, user, store_id, ad_type).dashboard()
    rows = []
    for group in report["items"]:
        cents = round(group["spend"] * 100)
        top, pages = cents * 40 // 100, cents * 35 // 100
        for name, amount in zip(("搜索结果顶部", "商品页面", "其余位置"), (top, pages, cents - top - pages)):
            rows.append(dict(store_id=group["store_id"], currency=group["currency"],
                             attribution_window=group["attribution_window"], placement=name, spend=amount / 100))
    stmt = select(AdCreativeAsset).where(AdCreativeAsset.store_id.in_(svc.store_ids(db, user, store_id)))
    if ad_type != "ALL":
        stmt = stmt.where(AdCreativeAsset.ad_type == ad_type)
    return dict(demo=True, placements=rows, estimated=True, assets=[asset_dict(a) for a in db.scalars(stmt)])


@router.post("/ads/assets")
def create_asset(body: AssetInput, db: DB, user: Writer):
    get_store(db, user, body.store_id)
    store_listing(db, body.store_id, body.sku_id)
    a = AdCreativeAsset(id=uid("asset"), asset_code=uid("ASSET"), **body.model_dump(),
                        review_status="pending", impressions=0, ctr_pct=0, cvr_pct=0)
    db.add(a)
    audit(db, user, "ads.asset_create", a)
    db.commit()
    return dict(demo=True, asset=asset_dict(a))


class Offsite(Input):
    store_id: str
    sku_id: str
    channel: Literal["TikTok Shop", "Meta", "KOL"]
    campaign_or_creator: str = Field(min_length=1, max_length=160)
    attribution_code: str = Field("", max_length=80)
    sample_status: str = Field("not_required", max_length=48)
    spend: Money
    clicks: int = Field(0, ge=0)
    attributed_sales: Money = Decimal(0)
    currency: str | None = None


def offsite_dict(r):
    return dict(**fields(r, "id", "record_code", "store_id", "sku_id", "channel", "campaign_or_creator",
                         "sample_status", "attribution_code", "spend", "clicks", "attributed_sales", "currency"),
                roi=svc.ratio(r.attributed_sales, r.spend))


@router.get("/ads/offsite")
def offsite(db: DB, user: Reader, store_id: str | None = None):
    stmt = select(OffsiteAdRecord).where(OffsiteAdRecord.store_id.in_(svc.store_ids(db, user, store_id)))
    items, grouped = [], defaultdict(svc.Totals)
    for r in db.scalars(stmt):
        items.append(offsite_dict(r))
        grouped[r.currency].add(svc.Totals(r.spend, r.attributed_sales, r.clicks))
    totals = {k: dict(currency=k, spend=float(t.spend), attributed_sales=float(t.attributed_sales),
                      clicks=t.clicks, roi=svc.ratio(t.attributed_sales, t.spend)) for k, t in grouped.items()}
    return dict(demo=True, items=items, totals_by_currency=totals)


@router.post("/ads/offsite")
def new_offsite(body: Offsite, db: DB, user: Writer):
    store = get_store(db, user, body.store_id)
    store_listing(db, store.id, body.sku_id)
    if body.currency and body.currency != store.currency:
        raise HTTPException(400, "币种与店铺不匹配")
    r = OffsiteAdRecord(id=uid("off"), record_code=uid("OFF"), currency=store.currency,
                        **body.model_dump(exclude={"currency"}))
    db.add(r)
    audit(db, user, "ads.offsite_create", r)
    db.commit()
    return dict(demo=True, record=offsite_dict(r))


def batch_dict(b):
    return fields(b, "id", "batch_no", "batch_type", "store_id", "currency", "period_label", "expected_amount",
                  "settled_amount", "diff_amount", "diff_reason", "status", "confirmed_by", "updated_at")


@router.get("/ads/billing")
def billing(db: DB, user: Reader, store_id: str | None = None):
    ids = svc.store_ids(db, user, store_id)
    drafts = []
    for d in db.scalars(select(AIActionDraft).where(AIActionDraft.action_type.startswith("ad_", autoescape=True))):
        sid = json.loads(d.payload_json).get("store_id")
        if sid in ids or (not sid and store_id is None and d.created_by == user.user_id):
            drafts.append(draft_dict(d))
    stmt = select(SettlementBatch).where(SettlementBatch.store_id.in_(ids), SettlementBatch.batch_type == "ad_billing")
    return dict(demo=True, drafts=drafts, batches=[batch_dict(b) for b in db.scalars(stmt)])


@router.post("/ads/billing/{batch_id}/confirm")
def confirm(batch_id: str, db: DB, user: Actor):
    batch, _ = settle_batch(db, user, batch_id, ads_only=True)
    return dict(demo=True, batch=batch_dict(batch))


@router.get("/ads/reviews")
def list_ad_reviews(db: DB, user: Reader, store_id: str | None = None,
                    campaign_id: str | None = None, sku_code: str | None = None,
                    days: int = Query(7, ge=1, le=30)):
    from app.ai.agents.sales_ads.ad_optimization.rules_and_options import collect_post_approval_reviews

    items = collect_post_approval_reviews(
        db, user, store_id=store_id, campaign_id=campaign_id, sku_code=sku_code, window_days=days,
    )
    return dict(demo=True, window_days=days, items=items)
