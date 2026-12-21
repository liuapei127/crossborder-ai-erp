from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
import json
import math
from typing import Annotated
import uuid

from pydantic import Field, TypeAdapter, ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.domains.inventory import demand as fba
from app.domains.inventory.demand import eligible_sales
from . import markets, packing, limits
from .guards import PlanConflict, check_manual_submission, lock_skus
from .projection import inbound_batches, locked_batches
from app.core.audit import write_audit_log
from app.core.security import UserContext
from app.domains.inventory.service import post_inbound
from app.domains.system.router import create_handoff_todo
from app.models.entities import (
    AIActionDraft, AuditLog, HandoffTodo, InventoryBalance, InventoryBatch, InventoryTransaction,
    PurchaseOrder, PurchaseOrderChange, PurchaseOrderItem, PurchaseReceipt, PurchaseReceiptItem,
    ReplenishmentRecommendation, SKU, SalesOrder, SalesOrderItem, Store, Supplier, Warehouse, utcnow,
)


# Match PurchaseOrderItem.unit_cost (NUMERIC(12, 2)) at both HTTP and service boundaries.
PurchaseUnitCost = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2, allow_inf_nan=False)]
_unit_cost = TypeAdapter(PurchaseUnitCost)
SUPPLY_COMPONENTS = (
    "先从周期需求中扣除可用库存、有效在途、已锁定待发调拨量和开放采购单未收量，"
    "再对净缺口核对起订量和整箱规格。各项按同一范围去重，在途不等于当前可售。"
)


def validate_unit_cost(value) -> Decimal:
    try:
        return _unit_cost.validate_python(value)
    except ValidationError as exc:
        raise ValueError("采购单价必须大于 0，整数最多 10 位，小数最多 2 位") from exc


def _id(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:16]}"


def _audit(db, user, action, resource_type, resource_id, detail):
    write_audit_log(db, user_id=user.user_id, action=f"procurement.{action}",
        resource_type=resource_type, resource_id=resource_id,
        detail=json.dumps(detail, ensure_ascii=False, default=str))


def _validate_window(target_cover_days, sales_window_days, transit_days=0):
    if sales_window_days not in {7, 14, 30}:
        raise ValueError("销量窗口仅支持 7、14、30 天")
    if not 1 <= target_cover_days <= 180:
        raise ValueError("目标覆盖天数必须在 1..180 之间")
    if not isinstance(transit_days, int) or isinstance(transit_days, bool) or not 0 <= transit_days <= 90:
        raise ValueError("头程物流天数必须是 0..90 之间的整数")


def uses_fixed_inventory_date() -> bool:
    """Only the fixed demo and its test fixtures replay a frozen stock snapshot."""
    from app.core.config import settings
    return settings.local_demo and (settings.database_target == 'demo' or settings.app_env == 'test')


def decision_day():
    if uses_fixed_inventory_date():
        from app.domains.inventory.operations import DEMO_DATE
        return DEMO_DATE
    return date.today()


def compute_replenishment_plan(db: Session, sku_code: str, target_cover_days: int = 30,
        sales_window_days: int = 7, warehouse_id: str | None = None,
        user: UserContext | None = None, transit_days: int = 0, store_id: str | None = None,
        historical: bool = False, *, as_of: date | None = None) -> dict:
    _validate_window(target_cover_days, sales_window_days, transit_days)
    if warehouse_id and user:
        user.require_warehouse_access(warehouse_id)
    if warehouse_id and not db.get(Warehouse, warehouse_id):
        raise ValueError(f"仓库不存在: {warehouse_id}")
    sku = db.scalar(select(SKU).where(SKU.sku_code == sku_code))
    if not sku:
        raise ValueError(f"未找到 SKU: {sku_code}")
    supplier = db.get(Supplier, sku.default_supplier_id) if sku.default_supplier_id else None
    lead_time_days = supplier.lead_time_days if supplier else 14
    total_lead_time_days = lead_time_days + transit_days
    today = as_of or decision_day()
    all_stores = markets.active_stores(db, sku.id)
    if not all_stores and not store_id:
        # Legacy inventory scans can include an unlisted SKU with real order lines.
        # Decision.resolve_inputs still requires a listing before any AI adoption.
        observed = fba.fba_orders().where(SalesOrder.order_date <= today).subquery()
        all_stores = db.scalars(select(Store).join(observed, Store.id == observed.c.store_id)
            .join(SalesOrderItem, SalesOrderItem.order_id == observed.c.id)
            .where(Store.status == "active", SalesOrderItem.sku_id == sku.id, *fba.positive_lines())
            .distinct()).all()
    selling = [s for s in all_stores if (not store_id or s.id == store_id)
               and (not user or user.can_access_store(s.id))]
    if (store_id or all_stores) and not selling:
        raise PermissionError("商品不在所选有效店铺范围")
    # Narrow the calendar too, including calls with a warehouse but no store filter.
    if warehouse_id and selling:
        target = db.get(Warehouse, warehouse_id)
        selling = [s for s in selling if markets.serves(target, [s])]
        if not selling:
            raise PermissionError("所选仓库不服务该店铺")
    visible = {s.id for s in selling}
    scope_warehouses = {w.id: w for w in db.scalars(select(Warehouse).where(Warehouse.status == "active"))
        if (not user or user.can_access_warehouse(w.id)) and (not warehouse_id or w.id == warehouse_id)
        and (not all_stores or markets.serves(w, selling))}
    if warehouse_id and warehouse_id not in scope_warehouses and store_id:
        raise PermissionError("所选仓库不服务该店铺")
    has_overseas_scope = any(w.warehouse_type != "local_cn" for w in scope_warehouses.values())
    all_balances = db.scalars(select(InventoryBalance).where(InventoryBalance.sku_id == sku.id)).all()
    balances = [b for b in all_balances if b.warehouse_id in scope_warehouses]
    if (user and not warehouse_id and all_balances and not balances
            and not any(user.can_access_warehouse(b.warehouse_id) for b in all_balances)):
        raise PermissionError(f"无权访问 SKU {sku_code} 的全部相关仓库")
    data_date, samples, freshness, routes, history, units = fba.period(
        db, sku.id, selling, today, sales_window_days)
    sample_days = len(samples[sales_window_days])
    start = data_date if historical else today
    weights = markets.shares(db, sku.id, all_stores, start, fba.fba_orders())
    destinations = {b.warehouse_id for b in balances
                    if scope_warehouses[b.warehouse_id].warehouse_type.startswith("fba_")}
    local_only = bool(scope_warehouses) and not has_overseas_scope
    # Exclusions are signed separately to invalidate an outstanding confirmation
    # after a channel change. They cannot affect FBA rate, supply or price.
    excluded = int(db.scalar(select(func.sum(SalesOrderItem.ordered_qty)).join(SalesOrder)
        .where(SalesOrder.id.in_(eligible_sales().with_only_columns(SalesOrder.id)),
               SalesOrder.store_id.in_(visible), SalesOrder.fulfillment_channel != "fba",
               SalesOrder.order_date.between(data_date - timedelta(days=sales_window_days-1), today),
               SalesOrderItem.sku_id == sku.id, *fba.positive_lines())) or 0)
    issues = []
    if not balances:
        issues.append("所选范围缺失库存记录，待核实后再计算")
    if any(s.id not in visible and markets.serves(scope_warehouses[wid], [s])
           for wid in destinations for s in all_stores):
        issues.append("共享仓需求范围不完整，请核实全部服务店铺")
    if not local_only:
        for sid, paths in routes.items():
            if (sid in history or warehouse_id) and not paths.keys() & destinations:
                issues.append("缺分仓发货依据或目的仓缺失库存记录，暂停采纳")
                break
    # A domestic receipt is a staging step in this FBA plan. Merchant fulfillment
    # needs a separate supply route and is never charged to these destinations.
    selected = destinations if destinations and not issues else None

    def share(qty, wid):
        wh = scope_warehouses[wid]
        pool = {s.id: weights[s.id] for s in all_stores if markets.serves(wh, [s])}
        if pool and not sum(pool.values()) and not visible.issuperset(pool):
            return 0  # No allocation evidence. Never guess an equal share.
        return markets.portion(qty, pool, visible)

    assigned = {b.warehouse_id: share(b.available, b.warehouse_id) for b in balances}

    windows = {str(n): {"qty": units(n, selected), "days": len(days)} for n, days in samples.items()}
    sales_qty = windows[str(sales_window_days)]["qty"]
    pending_qty = units(sales_window_days, selected, unverified=True)
    safety = sku.safety_stock
    all_destinations = {wid for weights_by_site in routes.values() for wid in weights_by_site}
    if selected and not selected.issuperset(all_destinations):
        from .allocation import split
        volumes = {wid: units(sales_window_days, {wid}) for wid in all_destinations}
        if sum(volumes.values()):
            safety = sum(q for wid, q in split(safety, volumes).items() if wid in selected)
    rate = sales_qty / sample_days if sample_days and not issues else 0.0
    daily_sales = round(rate, 2)
    limitations = list(issues)
    if excluded:
        limitations.append(f"已排除非 FBA 销量 {excluded} 件；自发货须另核备货线路。")
    if sample_days < sales_window_days:
        limitations.append(f"请求 {sales_window_days} 天窗口但历史样本仅 {sample_days} 天，已按实际 {sample_days} 天折算并降低置信度"
                           if sample_days else "缺失销售历史，日均销量暂记 0，不代表无需求，请人工核实")
    if freshness["sync_alerts"]:
        limitations.append("销量同步异常，当前采用已入库日期：" + "；".join(
            f"{sid} {reason}" for sid, reason in freshness["sync_alerts"].items()))
    if freshness["gaps"]:
        limitations.append("销量日期缺失，请补齐报告再拟单：" + "；".join(
            f"{store} 缺 {len(days)} 天（{', '.join(days[:3])}）" for store, days in freshness["gaps"].items()))
    if freshness["status"] == "expired":
        limitations.append(f"销售数据已过期，数据截至 {freshness['through']}，请更新后复算并降低置信度")
    if freshness["status"] == "missing":
        limitations.append("缺少店铺销售日期，请先核实数据")
    if not supplier:
        limitations.append("缺失默认供应商，暂按 14 天交期估算，需人工确认")
    available = sum(assigned.values())
    total_on_hand = sum(b.on_hand for b in balances)
    max_inventory_age_days = max((b.avg_age_days for b in balances), default=None)
    avg_inventory_age_days = round(sum(b.on_hand * b.avg_age_days for b in balances) / total_on_hand) if total_on_hand > 0 else max_inventory_age_days
    domestic_available = sum(assigned[b.warehouse_id] for b in balances if scope_warehouses[b.warehouse_id].warehouse_type == "local_cn")
    overseas_available = available - domestic_available
    cover_days = round(available / rate, 1) if rate else 999.0
    slow_moving_alert = available > 0 and ((max_inventory_age_days is not None and max_inventory_age_days >= 90) or (daily_sales > 0 and cover_days >= 120))
    slow_moving_note = (f"高库龄/滞销风险（最长库龄 {max_inventory_age_days} 天，当前可售约 {cover_days} 天），"
                        "建议先清仓促销、谨慎补货，防范长期仓储费") if slow_moving_alert else None
    overseas_cover_days = (round(overseas_available / rate, 1) if rate else 999.0) if has_overseas_scope else None
    overseas_stockout_date = (start + timedelta(days=overseas_available * sample_days // sales_qty)).isoformat() if overseas_cover_days is not None and daily_sales > 0 and overseas_cover_days < 365 else None
    risk_days = min(cover_days, overseas_cover_days) if overseas_cover_days is not None else cover_days
    transfer_alert = has_overseas_scope and domestic_available > 0 and overseas_cover_days is not None and overseas_cover_days < max(transit_days, 7)
    stockout = (start + timedelta(days=available * sample_days // sales_qty)).isoformat() if daily_sales > 0 and cover_days < 365 else None
    effective_inbound, inbound_notes, breakdown = 0, [], []
    overseas_inbound_days, events = [], []
    horizon = total_lead_time_days + target_cover_days
    batches = inbound_batches(db, sku.id, balances)
    balances.sort(key=lambda b: b.warehouse_id)
    for b in balances:
        wh = scope_warehouses[b.warehouse_id]
        breakdown.append(dict(warehouse_id=wh.id, warehouse_code=wh.code, warehouse_name=wh.name,
            warehouse_type=wh.warehouse_type, on_hand=b.on_hand, reserved=b.reserved,
            avg_age_days=b.avg_age_days,
            inspection_hold=b.inspection_hold, damaged=b.damaged, available=assigned[b.warehouse_id],
            inbound=b.inbound, inbound_eta=b.inbound_eta.isoformat() if b.inbound_eta else None))
        rows = batches[b.warehouse_id]
        if not rows and b.inbound:
            rows = [("余额汇总", b.inbound, b.inbound_eta)]
        reconciled = sum(qty for _, qty, _ in rows) == b.inbound
        if not reconciled:
            limitations.append(f"{wh.name} 在途余额与货件未签收量不符，请先核对")
        for ref, qty, eta in rows:
            qty = share(qty, wh.id)
            if not qty:
                continue
            days = (eta - start).days if eta else None
            domestic = wh.warehouse_type == "local_cn"
            reason = ("余额与货件不符" if not reconciled else "缺少 ETA" if days is None else
                      "已逾期" if days < 0 or (days == 0 and not domestic) else "超出覆盖期" if
                      days + (transit_days if domestic else 0) > horizon else "")
            if not reason:
                effective_inbound += qty
                if not domestic and qty:
                    overseas_inbound_days.append(days)
            events.append(dict(kind="shipment", ref=ref, warehouse_id=wh.id, domestic=domestic,
                qty=qty, eta=eta.isoformat() if eta else None, included=not reason, reason=reason))
            inbound_notes.append(f"{wh.name} {ref} 在途 {qty} 件(ETA {eta or '缺失'}) "
                                 + (f"{reason}，不抵扣" if reason else "计入抵扣"))
            if reason:
                limitations.append(inbound_notes[-1])
    locked_transfer_qty = 0
    for transfer, qty in locked_batches(db, sku.id, scope_warehouses, user, store_id):
        wh = scope_warehouses[transfer.to_warehouse_id]
        eta = transfer.planned_eta
        days = (eta - start).days if eta else None
        reason = ("缺少 ETA" if days is None else "已逾期" if days < 0 else
                  "超出覆盖期" if days > horizon else "")
        events.append(dict(kind="transfer", ref=transfer.plan_no, warehouse_id=wh.id, domestic=False,
                           qty=qty, eta=eta.isoformat() if eta else None, included=not reason, reason=reason))
        inbound_notes.append(f"{wh.name} {transfer.plan_no} 已锁待发 {qty} 件(ETA {eta or '缺失'}) "
                             + (f"{reason}，不抵扣" if reason else "计入抵扣"))
        if reason:
            limitations.append(inbound_notes[-1])
        else:
            locked_transfer_qty += qty
            overseas_inbound_days.append(days)
    earliest_overseas_inbound_days = min(overseas_inbound_days, default=None) if has_overseas_scope and overseas_cover_days is not None and overseas_cover_days < 365 else None
    stockout_gap_days = None
    stockout_gap_note = None
    continuous_gap = None
    if earliest_overseas_inbound_days is not None and rate:
        continuous_gap = fba.arrival(start, start + timedelta(days=earliest_overseas_inbound_days),
                                     overseas_available, rate)["stockout_gap_days"]
    if continuous_gap:
        stockout_gap_days = math.ceil(earliest_overseas_inbound_days - overseas_available / rate)
        stockout_gap_note = (f"海外仓约 {overseas_cover_days} 天卖完，最早一批有效补给预计 {earliest_overseas_inbound_days} 天后到达，"
                            f"按连续覆盖估算缺口 {continuous_gap} 天，向上取整约 {stockout_gap_days} 天断货空窗，建议运营控量或优先安排紧急补货")
        inbound_notes.append(stockout_gap_note)
    open_details = []
    for po, item in db.execute(select(PurchaseOrder, PurchaseOrderItem)
        .join(PurchaseOrderItem, PurchaseOrderItem.po_id == PurchaseOrder.id)
        .where(PurchaseOrderItem.sku_id == sku.id,
               PurchaseOrder.status.in_(("submitted", "approved", "partially_received")))
        .order_by(PurchaseOrderItem.id)).all():
        if po.warehouse_id not in scope_warehouses:
            continue
        if user and not user.can_access_warehouse(po.warehouse_id):
            continue
        remaining = max(0, item.ordered_qty - item.received_qty)
        owner = markets.owner(db, po)
        if owner and owner not in visible:
            continue
        if not owner:
            remaining = share(remaining, po.warehouse_id)
        if remaining:
            domestic = scope_warehouses[po.warehouse_id].warehouse_type == "local_cn"
            days = (po.expected_date - start).days if po.expected_date else None
            reason = ("待审批" if po.status == "submitted" else "缺少 ETA" if days is None else
                      "已逾期" if days < 0 else "超出覆盖期" if
                      days + (transit_days if domestic else 0) > horizon else "")
            events.append(dict(kind="po", ref=po.po_no, po_id=po.id, po_item_id=item.id, warehouse_id=po.warehouse_id, domestic=domestic,
                qty=remaining, eta=po.expected_date.isoformat() if po.expected_date else None,
                included=not reason, reason=reason))
            if reason:
                limitations.append(f"{po.po_no} 未收 {remaining} 件，{reason}，不抵扣")
                continue
            open_details.append(dict(po_id=po.id, po_no=po.po_no, status=po.status,
                warehouse_id=po.warehouse_id, remaining_qty=remaining,
                expected_date=po.expected_date.isoformat() if po.expected_date else None))
    open_qty = sum(p["remaining_qty"] for p in open_details)
    demand = ((sales_qty * horizon + sample_days - 1) // sample_days if sample_days else 0) + safety
    # Keep SUPPLY_COMPONENTS in sync with the authorized calculation.
    supply = available + effective_inbound + locked_transfer_qty + open_qty
    shortage = max(0, demand - supply) if not issues else 0
    pack = packing.describe(sku, sku.default_supplier_id)
    moq = packing.minimum(db, sku, sku.default_supplier_id)
    qty = packing.round_order(shortage, moq, pack["multiple"])
    risk = "high" if risk_days < total_lead_time_days else ("medium" if risk_days < total_lead_time_days + 10 else "low")
    daily_formula = (f"{sales_qty} / 实际{sample_days}天（请求{sales_window_days}天） ≈ {daily_sales}"
                     if sample_days else "无销售历史，暂记 0，需人工核实")
    return dict(sku_id=sku.id, sku_code=sku.sku_code, sku_title=sku.title,
        supplier_id=supplier.id if supplier else None, supplier_name=supplier.name if supplier else "未指定供应商（需人工确认）",
        lead_time_days=lead_time_days, safety_stock=safety, moq=moq,
        transit_days=transit_days, total_lead_time_days=total_lead_time_days,
        overseas_available=None if issues and has_overseas_scope else overseas_available,
        domestic_available=domestic_available,
        has_overseas_scope=has_overseas_scope, overseas_cover_days=None if issues else overseas_cover_days,
        overseas_stockout_date=overseas_stockout_date, transfer_alert=transfer_alert,
        earliest_overseas_inbound_days=earliest_overseas_inbound_days,
        continuous_gap_days=continuous_gap, stockout_gap_days=stockout_gap_days, stockout_gap_note=stockout_gap_note,
        avg_inventory_age_days=avg_inventory_age_days, max_inventory_age_days=max_inventory_age_days,
        slow_moving_alert=slow_moving_alert, slow_moving_note=slow_moving_note,
        unit_cost=float(sku.unit_cost), currency=sku.currency, warehouse_id=warehouse_id,
        pending_review_qty=pending_qty, sales_windows=windows, sales_7d=windows["7"]["qty"], sales_window_qty=sales_qty, sales_window_days=sales_window_days,
        actual_sample_days=sample_days, daily_sales=daily_sales,
        forecast_week=round(sales_qty * 7 / sample_days) if sample_days else 0,
        packing=pack, boxes=packing.boxes(pack, qty),
        demand_scope=dict(channel="fba", excluded_units=excluded, destinations=sorted(destinations), staging_only=local_only,
                          resolved=not issues, allocations={sid: sorted(set(w) & destinations) for sid, w in routes.items()}),
        freshness=freshness, shared_supply=len(all_stores) > len(selling),
        receiving_ids=sorted(scope_warehouses), selling_store_ids=sorted(visible),
        supply_events=events, store_id=store_id, total_on_hand=total_on_hand, total_reserved=sum(b.reserved for b in balances),
        total_damaged=sum(b.damaged for b in balances), total_inspection_hold=sum(b.inspection_hold for b in balances),
        total_available=available, total_inbound=sum(b.inbound for b in balances),
        effective_inbound=effective_inbound, locked_transfer_qty=locked_transfer_qty, inbound_notes=inbound_notes,
        warehouse_breakdown=breakdown, open_po_qty=open_qty, open_po_details=open_details,
        cover_days=cover_days, estimated_stockout_date=stockout, target_cover_days=target_cover_days,
        demand_during_cycle=demand, total_supply=supply, net_shortage=shortage, recommended_qty=qty,
        estimated_amount=float((Decimal(qty) * sku.unit_cost).quantize(Decimal("0.01"))),
        risk_level=risk, priority="P0" if qty and risk_days < total_lead_time_days else ("P1" if qty else "P2"),
        formula=("FBA 需求与库存待核，暂停建议" if issues else
                f"FBA 日均销量 = {daily_formula}；"
                f"目标需求 = ceil(({sales_qty} / {sample_days or 1}) * ({lead_time_days}天工厂交期 + {transit_days}天头程物流 + {target_cover_days}天目标售卖)) + {safety}安全库存 = {demand}；"
                f"净缺口 = max(0, {demand} - ({available}可用 + {effective_inbound}有效在途 + {locked_transfer_qty}已锁待发 + {open_qty}开放PO未收)) = {shortage}；"
                f"建议采购量 = 0 if 缺口=0 else 按 {pack['multiple']} 件倍数向上取整(max(MOQ {moq}, {shortage})) = {qty}"),
        data_as_of=data_date.isoformat(), decision_date=start.isoformat(), historical=historical or as_of is not None,
        overdue_qty=sum(e["qty"] for e in events if e["reason"] == "已逾期"), data_limitations=limitations)


def scan_replenishment_suggestions(db, user, target_cover_days=30, sales_window_days=7, warehouse_id=None, transit_days=0, store_id=None):
    _validate_window(target_cover_days, sales_window_days, transit_days)
    if warehouse_id:
        user.require_warehouse_access(warehouse_id)
    if store_id:
        user.require_store_access(store_id)
    items, denied = [], 0
    skus = db.scalars(select(SKU).where(SKU.status == "active")).all()
    for sku in skus:
        try:
            items.append(compute_replenishment_plan(db, sku.sku_code, target_cover_days,
                                                    sales_window_days, warehouse_id, user, transit_days=transit_days, store_id=store_id))
        except PermissionError:
            denied += 1
    if skus and denied == len(skus):
        raise PermissionError("无权访问所有 SKU 的相关仓库")
    items.sort(key=lambda p: (p["priority"], p["overseas_cover_days"] if p["overseas_cover_days"] is not None else p["cover_days"], p["sku_code"]))
    amounts = {}
    for p in items:
        amounts[p["currency"]] = amounts.get(p["currency"], Decimal(0)) + Decimal(str(p["estimated_amount"]))
    return dict(items=items, summary=dict(total_skus=len(items),
        p0_count=sum(p["priority"] == "P0" for p in items), p1_count=sum(p["priority"] == "P1" for p in items),
        need_replenish_count=sum(p["recommended_qty"] > 0 for p in items), total_open_po_qty=sum(p["open_po_qty"] for p in items),
        estimated_amount_by_currency={k: float(v) for k, v in amounts.items()}))


def require_recommendation_access(db, user, rec_id, *, for_update=False):
    rec = db.get(ReplenishmentRecommendation, rec_id, with_for_update=for_update, populate_existing=for_update)
    if not rec:
        raise ValueError(f"补货建议不存在: {rec_id}")
    store_id = json.loads(rec.snapshot_json).get("store_id")
    if store_id:
        user.require_store_access(store_id)
    if rec.target_warehouse_id:
        user.require_warehouse_access(rec.target_warehouse_id)
    else:
        # Global snapshots contain all contributing warehouses, so require their full scope.
        snapshot = json.loads(rec.snapshot_json)
        for row in snapshot.get("warehouse_breakdown", []) + snapshot.get("open_po_details", []) + snapshot.get("supply_events", []):
            user.require_warehouse_access(row["warehouse_id"])
        compute_replenishment_plan(db, db.get(SKU, rec.sku_id).sku_code, user=user)
    return rec


def recommendation_dict(db, rec):
    result = {c.name: getattr(rec, c.name) for c in rec.__table__.columns}
    for key in ("daily_sales", "estimated_amount"):
        result[key] = float(result[key])
    sku = db.get(SKU, rec.sku_id)
    supplier = db.get(Supplier, rec.supplier_id) if rec.supplier_id else None
    wh = db.get(Warehouse, rec.target_warehouse_id) if rec.target_warehouse_id else None
    po = db.get(PurchaseOrder, rec.linked_po_id) if rec.linked_po_id else None
    draft = db.get(AIActionDraft, rec.linked_draft_id) if rec.linked_draft_id else None
    result.update(sku_code=sku.sku_code, sku_title=sku.title, supplier_name=supplier.name if supplier else None,
        warehouse_name=wh.name if wh else None, linked_po_no=po.po_no if po else None,
        linked_draft_title=draft.title if draft else None, linked_draft_no=draft.id if draft else None,
        snapshot=json.loads(rec.snapshot_json))
    for key in ("total_lead_time_days", "overseas_available", "domestic_available", "has_overseas_scope",
                "overseas_cover_days", "overseas_stockout_date", "transfer_alert"):
        result[key] = result["snapshot"].get(key)
    return result


def list_replenishment_recommendations(db, user, status=None):
    stmt = select(ReplenishmentRecommendation).order_by(ReplenishmentRecommendation.created_at.desc())
    if status:
        stmt = stmt.where(ReplenishmentRecommendation.status == status)
    result = []
    for rec in db.scalars(stmt).all():
        try:
            require_recommendation_access(db, user, rec.id)
        except PermissionError:
            continue
        result.append(recommendation_dict(db, rec))
    return result


def generate_replenishment_recommendations(db, user, target_cover_days=30, sales_window_days=7,
                                          warehouse_id=None, only_needed=True, transit_days=0, store_id=None):
    user.require_roles(["admin", "buyer", "operator"])
    scan = scan_replenishment_suggestions(db, user, target_cover_days, sales_window_days, warehouse_id, transit_days, store_id)
    result = []
    for plan in scan["items"]:
        candidates = db.scalars(select(ReplenishmentRecommendation).where(
            ReplenishmentRecommendation.sku_id == plan["sku_id"],
            ReplenishmentRecommendation.target_warehouse_id == warehouse_id,
            ReplenishmentRecommendation.status == "open").with_for_update())
        rec = next((r for r in candidates if json.loads(r.snapshot_json).get("store_id") == store_id), None)
        if only_needed and not plan["recommended_qty"] and not rec:
            continue
        if rec:
            require_recommendation_access(db, user, rec.id)
        else:
            rec = ReplenishmentRecommendation(id=_id("rec"),
                rec_no=f"REP-{date.today():%Y%m%d}-{uuid.uuid4().hex[:8].upper()}",
                sku_id=plan["sku_id"], target_warehouse_id=warehouse_id, created_by=user.user_id)
            db.add(rec)
        for key in ("supplier_id", "priority", "risk_level", "sales_window_days", "target_cover_days", "transit_days",
                    "daily_sales", "open_po_qty", "net_shortage", "recommended_qty", "estimated_amount", "currency"):
            setattr(rec, key, plan[key])
        rec.available_qty, rec.effective_inbound_qty = plan["total_available"], plan["effective_inbound"]
        rec.formula_text, rec.snapshot_json = plan["formula"], json.dumps(plan, ensure_ascii=False)
        rec.updated_at = utcnow()
        _audit(db, user, "recommendation_generate", "replenishment_recommendation", rec.id, plan)
        db.flush()
        result.append(recommendation_dict(db, rec))
    return dict(items=result, summary=scan["summary"])


def dismiss_replenishment_recommendation(db, user, rec_id, reason):
    user.require_roles(["admin", "buyer", "operator"])
    rec = require_recommendation_access(db, user, rec_id, for_update=True)
    if rec.status != "open":
        raise ValueError("仅 open 建议单允许忽略")
    if not reason.strip():
        raise ValueError("忽略原因必填")
    rec.status, rec.dismiss_reason = "dismissed", reason.strip()
    rec.updated_at = utcnow()
    _audit(db, user, "recommendation_dismiss", "replenishment_recommendation", rec.id, {"reason": reason})
    db.flush()
    return recommendation_dict(db, rec)


def _po(db, user, po_id, *, for_update=True):
    # 交接箱按业务单号跳转，原有主键路径仍可用。
    stmt = select(PurchaseOrder).where((PurchaseOrder.id == po_id) | (PurchaseOrder.po_no == po_id))
    po = db.scalar(stmt.with_for_update() if for_update else stmt)
    if not po:
        raise ValueError(f"采购单不存在: {po_id}")
    user.require_warehouse_access(po.warehouse_id)
    return po


def _validate_master(db, user, supplier_id, warehouse_id):
    user.require_warehouse_access(warehouse_id)
    supplier = db.get(Supplier, supplier_id, with_for_update={"read": True}, populate_existing=True)
    if supplier and supplier.status != "active":
        raise ValueError("供应商已停用，请更换供应商")
    if not supplier:
        raise ValueError(f"供应商不存在: {supplier_id}")
    if not db.get(Warehouse, warehouse_id):
        raise ValueError(f"仓库不存在: {warehouse_id}")
    return supplier


def require_purchasable_sku(db: Session, sku_id: str | None, currency: str, *, lock=True) -> SKU:
    if not sku_id:
        raise ValueError("采购明细必须选择 SKU")
    sku = db.get(SKU, sku_id, with_for_update={"read": True} if lock else None, populate_existing=lock)
    if not sku:
        raise ValueError(f"SKU 不存在: {sku_id}")
    if sku.status != "active":
        raise ValueError(f"SKU {sku.sku_code} 未启用、已归档或待补成本，不允许采购或收货")
    if sku.currency != currency:
        raise ValueError(f"SKU {sku.sku_code} 币种 {sku.currency} 与 PO 币种 {currency} 不一致，请按币种拆单")
    return sku


def _requires_stock_reason(db, po):
    if po.source_recommendation_id:
        rec = db.get(ReplenishmentRecommendation, po.source_recommendation_id)
        if rec and not rec.recommended_qty:
            return True
    return db.scalar(select(AuditLog.id).where(
        AuditLog.action == "procurement.manual_stock", AuditLog.resource_id == po.po_no)) is not None


def _check_recommendation_destination(db, user, rec_id, warehouse_id):
    rec = db.get(ReplenishmentRecommendation, rec_id)
    if not rec:
        raise ValueError("关联补货建议不存在")
    source = json.loads(rec.snapshot_json)
    store_id = source.get("store_id")
    if store_id:
        user.require_store_access(store_id)
    sites = [s for s in markets.active_stores(db, rec.sku_id) if user.can_access_store(s.id)
             and (not store_id or s.id == store_id)]
    wh = db.get(Warehouse, warehouse_id)
    if not sites or not wh or not markets.serves(wh, sites) or (rec.target_warehouse_id and
            rec.target_warehouse_id != warehouse_id):
        raise ValueError("收货仓与补货建议的店铺或仓库范围不一致")


def _validate_existing_items(db, po):
    if not po.items:
        raise ValueError("采购明细不能为空")
    for item in po.items:
        require_purchasable_sku(db, item.sku_id, po.currency)
        validate_unit_cost(item.unit_cost)


def _make_items(db, items, currency):
    if not items:
        raise ValueError("采购明细不能为空")
    result = []
    for row in items:
        sku = require_purchasable_sku(db, row.get("sku_id"), currency)
        qty = row.get("ordered_qty")
        cost = validate_unit_cost(row.get("unit_cost"))
        if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
            raise ValueError("采购数量必须为正整数")
        result.append(PurchaseOrderItem(id=_id("poi"), sku_id=sku.id,
            ordered_qty=qty, received_qty=0, unit_cost=cost))
    return result


def _handoff_po(db, user, po, note=""):
    # 流转后收起上一步的待审批或驳回任务，保留历史及独立的质检异常。
    db.execute(update(HandoffTodo).where(
        HandoffTodo.ref_type == "purchase_order", HandoffTodo.ref_id == po.po_no,
        HandoffTodo.todo_type.in_(("approval", "rejected", "receiving")), HandoffTodo.status == "open",
    ).values(status="done", is_read=True, resolved_at=utcnow()))
    routes = {
        "submitted": ("approver", "dashboard", "approval", "采购单待终审"),
        "rejected": ("buyer", "procurement", "rejected", "采购单已驳回，请修改后重提"),
        "approved": ("warehouse", "inventory", "receiving", "采购单已批准，待收货质检"),
    }
    if po.status in routes:
        role, module, kind, title = routes[po.status]
        create_handoff_todo(db, target_role=role, target_module=module, todo_type=kind,
                            source_role=user.role, source_user_id=user.user_id,
                            ref_type="purchase_order", ref_id=po.po_no, warehouse_id=po.warehouse_id,
                            title=f"{po.po_no} {title}", detail=note or "")


def create_purchase_order(db: Session, *, user: UserContext, supplier_id: str, warehouse_id: str,
        sku_id: str | None = None, ordered_qty: int | None = None, unit_cost: Decimal | None = None,
        items: list[dict] | None = None, currency: str = "USD", status: str = "draft",
        auto_submit: bool = False, source_draft_id: str | None = None,
        source_recommendation_id: str | None = None, note: str | None = None,
        expected_date: date | None = None, manual_stock: bool = False,
        cost_unverified: bool = False) -> PurchaseOrder:
    if source_draft_id and status == "approved":
        user.require_roles(["admin", "buyer", "approver"])
    else:
        user.require_roles(["admin", "buyer"])
    user.require_action("final" if user.role == "approver" else "purchase")
    if status not in ("draft", "submitted", "approved"):
        raise ValueError("新建 PO 状态必须为 draft、submitted 或 approved")
    if status == "approved" and not source_draft_id:
        user.require_roles(["admin"])
    rows = items if items is not None else [dict(sku_id=sku_id, ordered_qty=ordered_qty, unit_cost=unit_cost)]
    sku_ids = [row.get("sku_id") for row in rows]
    if not source_draft_id:
        if source_recommendation_id:
            lock_skus(db, sku_ids)
        elif auto_submit or status != "draft":
            check_manual_submission(db, sku_ids)
    supplier = _validate_master(db, user, supplier_id, warehouse_id)
    rec = None
    if source_recommendation_id:
        rec = require_recommendation_access(db, user, source_recommendation_id, for_update=True)
        expected = "draft_created" if source_draft_id else "open"
        if rec.status != expected or rec.linked_draft_id != source_draft_id or rec.linked_po_id:
            raise ValueError("补货建议已被占用或状态已变化，请刷新后再操作")
    if rec and not source_draft_id:
        _check_recommendation_destination(db, user, rec.id, warehouse_id)
        check_manual_submission(db, sku_ids)
    if cost_unverified:
        if source_draft_id or not (note or "").strip():
            raise ValueError("人工采购须填写成本未核实原因")
        note = "成本未核实 · " + note.strip()
    manual_stock = bool(manual_stock or (rec and not rec.recommended_qty))
    if manual_stock:
        if source_draft_id or not (note or "").strip():
            raise ValueError("零建议量仅允许人工备货，须填写备货原因")
        note = note.strip()
    po_items = _make_items(db, rows, currency)
    if rec and not any(i.sku_id == rec.sku_id for i in po_items):
        raise ValueError("采购明细必须包含补货建议的 SKU")
    today = date.today()
    final_status = "submitted" if auto_submit and status == "draft" else status
    po = PurchaseOrder(id=_id("po"), po_no=f"PO-{today:%Y%m%d}-{uuid.uuid4().hex[:8].upper()}",
        supplier_id=supplier_id, warehouse_id=warehouse_id, order_date=today,
        expected_date=expected_date or today + timedelta(days=supplier.lead_time_days),
        currency=currency, status=final_status, source_draft_id=source_draft_id,
        source_recommendation_id=source_recommendation_id, note=note,
        approved_by=user.user_id if final_status == "approved" else None,
        approved_at=utcnow() if final_status == "approved" else None, created_by=user.user_id, items=po_items)
    db.add(po)
    if final_status in ("submitted", "approved"):
        limits.enforce(db, user, po)
        _handoff_po(db, user, po, note)
    if rec:
        rec.status, rec.linked_po_id = "converted_to_po", po.id
        rec.updated_at = utcnow()
        _audit(db, user, "recommendation_convert", "replenishment_recommendation", rec.id, {"po_id": po.id, "reason": note})
    if cost_unverified:
        _audit(db, user, "cost_unverified", "purchase_order", po.po_no, {"reason": note})
    if manual_stock:
        _audit(db, user, "manual_stock", "purchase_order", po.po_no, {"reason": note})
    _audit(db, user, "create_po", "purchase_order", po.po_no, dict(status=final_status, items=rows,
        source_draft_id=source_draft_id, source_recommendation_id=source_recommendation_id,
        manual_stock=manual_stock))
    db.flush()
    return po


def update_purchase_order(db, user, po_id, **changes):
    user.require_roles(["admin", "buyer"])
    user.require_action("purchase")
    po = _po(db, user, po_id)
    if po.status not in ("draft", "rejected"):
        raise ValueError("仅 draft / rejected 采购单允许编辑")
    _validate_master(db, user, changes.get("supplier_id", po.supplier_id), changes.get("warehouse_id", po.warehouse_id))
    if po.source_recommendation_id:
        _check_recommendation_destination(db, user, po.source_recommendation_id, changes.get("warehouse_id", po.warehouse_id))
    new_items = _make_items(db, changes["items"], po.currency) if "items" in changes else None
    if new_items is None:
        _validate_existing_items(db, po)
    elif po.source_recommendation_id:
        rec = db.get(ReplenishmentRecommendation, po.source_recommendation_id)
        if not rec or not any(i.sku_id == rec.sku_id for i in new_items):
            raise ValueError("采购明细必须保留补货建议的 SKU")
    if not (changes.get("note", po.note) or "").strip() and _requires_stock_reason(db, po):
        raise ValueError("人工备货原因不可清空")
    before = purchase_order_dict(db, po)
    for key in ("supplier_id", "warehouse_id", "expected_date", "note"):
        if key in changes:
            setattr(po, key, changes[key])
    if new_items is not None:
        if any(i.received_qty for i in po.items):
            raise ValueError("已收货明细不可替换")
        po.items = new_items
    if new_items is not None or "supplier_id" in changes:
        validate_amended_quantities(db, po)
    _audit(db, user, "update_po", "purchase_order", po.po_no, {"before": before, "changes": changes})
    db.flush()
    return po


def validate_amended_quantities(db, po):
    quantities = {}
    for item in po.items:
        quantities[item.sku_id] = quantities.get(item.sku_id, 0) + item.ordered_qty
    for sku_id, qty in quantities.items():
        sku = require_purchasable_sku(db, sku_id, po.currency)
        packing.validate_quantity(qty, packing.minimum(db, sku, po.supplier_id), packing.describe(sku, po.supplier_id))


def _transition(db, user, po_id, allowed, target, roles, note, require_reason=False):
    user.require_roles(roles)
    user.require_action("final" if target in ("approved", "rejected") else "purchase")
    if target in ("submitted", "approved"):
        # Read identifiers first. Lock SKU before PO, just like Agent 12.
        snapshot = _po(db, user, po_id, for_update=False)
        locked_skus = sorted(item.sku_id for item in snapshot.items)
        check_manual_submission(db, locked_skus)
        db.expire(snapshot)
    po = _po(db, user, po_id)
    if po.status not in allowed:
        raise ValueError(f"采购单状态 {po.status} 不允许流转至 {target}")
    if require_reason and not note.strip():
        raise ValueError("原因必填")
    if target in ("submitted", "approved"):
        if sorted(item.sku_id for item in po.items) != locked_skus:
            raise PlanConflict("采购明细已更新，请刷新后重试")
        _validate_master(db, user, po.supplier_id, po.warehouse_id)
        if po.source_recommendation_id:
            _check_recommendation_destination(db, user, po.source_recommendation_id, po.warehouse_id)
        if not (po.note or "").strip() and _requires_stock_reason(db, po):
            raise ValueError("请先填写人工备货原因")
        _validate_existing_items(db, po)
        revisions = db.scalars(select(AuditLog.detail).where(AuditLog.action == "procurement.update_po",
                              AuditLog.resource_id == po.po_no))
        if any({"supplier_id", "items"}.intersection(json.loads(detail).get("changes", {})) for detail in revisions):
            validate_amended_quantities(db, po)
    before, po.status = po.status, target
    if target == "submitted":
        # A saved draft carries no commitment until submitted, including across months.
        po.order_date = decision_day()
    if target in ("submitted", "approved", "closed") or before == "submitted":
        limits.enforce(db, user, po)
    if target in ("closed", "cancelled"):
        from .watch import close_chase
        close_chase(db, po)
    if target == "approved":
        po.approved_by, po.approved_at = user.user_id, utcnow()
    if target == "closed":
        po.closed_reason = note.strip()
    _handoff_po(db, user, po, note)
    _audit(db, user, f"po_{target}", "purchase_order", po.po_no, {"from": before, "to": target, "note": note})
    db.flush()
    return po


def submit_purchase_order(db, user, po_id, note=""):
    return _transition(db, user, po_id, ("draft", "rejected"), "submitted", ["admin", "buyer"], note)


def approve_purchase_order(db, user, po_id, note=""):
    return _transition(db, user, po_id, ("submitted",), "approved", ["admin", "approver"], note)


def reject_purchase_order(db, user, po_id, reason):
    return _transition(db, user, po_id, ("submitted",), "rejected", ["admin", "approver"], reason, True)


def cancel_purchase_order(db, user, po_id, reason):
    return _transition(db, user, po_id, ("draft", "submitted", "rejected"), "cancelled", ["admin", "buyer"], reason, True)


def close_remaining_purchase_order(db, user, po_id, reason):
    return _transition(db, user, po_id, ("approved", "partially_received"), "closed", ["admin", "buyer"], reason, True)


def apply_purchase_order_change(
    db: Session, *, user: UserContext, po_id: str, reason: str,
    expected_date: date | None = None, note: str | None = None,
    reviewed: bool = False, po_item_id: str | None = None, new_ordered_qty: int | None = None, new_unit_cost: Decimal | None = None,
) -> dict:
    if reviewed:
        user.require_roles(["admin", "approver"])
        user.require_action("final")
    else:
        user.require_roles(["admin", "buyer"])
        user.require_action("purchase")
    if not reason.strip():
        raise ValueError("变更原因必填")
    po = _po(db, user, po_id)
    if po.status not in ("approved", "partially_received"):
        raise ValueError(f"仅 approved / partially_received 采购单允许记录变更（当前为 {po.status}）")
    if not reviewed and (po_item_id is not None or new_ordered_qty is not None or new_unit_cost is not None):
        from .order_reviews import propose
        return propose(db, user, po, dict(reason=reason, expected_date=expected_date, note=note,
                       po_item_id=po_item_id, new_ordered_qty=new_ordered_qty, new_unit_cost=new_unit_cost))
    before = purchase_order_dict(db, po)
    changed = False
    if expected_date is not None:
        po.expected_date = expected_date
        if expected_date >= decision_day():
            from .watch import close_chase
            close_chase(db, po)
        changed = True
    if note is not None:
        po.note = note
        changed = True
    if po_item_id or new_ordered_qty is not None or new_unit_cost is not None:
        if not po_item_id:
            raise ValueError("调整数量或单价时必须指定 po_item_id")
        item = next((i for i in po.items if i.id == po_item_id), None)
        if not item:
            raise ValueError(f"采购单明细不存在: {po_item_id}")
        if new_ordered_qty is not None:
            if new_ordered_qty < item.received_qty or new_ordered_qty <= 0:
                raise ValueError(f"调整后数量必须大于 0 且不少于已收数量 {item.received_qty}")
            item.ordered_qty = new_ordered_qty
            changed = True
        if new_unit_cost is not None:
            item.unit_cost = validate_unit_cost(new_unit_cost)
            changed = True
        sku = require_purchasable_sku(db, item.sku_id, po.currency)
        quantity = sum(i.ordered_qty for i in po.items if i.sku_id == sku.id)
        packing.validate_quantity(quantity, packing.minimum(db, sku, po.supplier_id), packing.describe(sku, po.supplier_id))
        validate_unit_cost(item.unit_cost)
    if not changed:
        raise ValueError("请至少提供一项变更内容")
    if all(i.received_qty >= i.ordered_qty for i in po.items):
        po.status = "received"
    limits.enforce(db, user, po)
    after = purchase_order_dict(db, po)
    change = PurchaseOrderChange(
        id=_id("poc"), change_no=f"POC-{date.today():%Y%m%d}-{uuid.uuid4().hex[:8].upper()}",
        po_id=po.id, changed_by=user.user_id, reason=reason.strip(),
        before_json=json.dumps(before, ensure_ascii=False, default=str),
        after_json=json.dumps(after, ensure_ascii=False, default=str),
    )
    db.add(change)
    _audit(db, user, "po_change", "purchase_order", po.po_no,
           {"change_no": change.change_no, "reason": reason.strip()})
    db.flush()
    return {"change_no": change.change_no, "reason": change.reason, "po": after}


def purchase_order_dict(db, po):
    result = {c.name: getattr(po, c.name) for c in po.__table__.columns}
    result["manual_stock"] = _requires_stock_reason(db, po)
    result["supplier_name"] = db.get(Supplier, po.supplier_id).name
    result["warehouse_name"] = db.get(Warehouse, po.warehouse_id).name
    result["total_amount"] = float(sum((i.unit_cost * i.ordered_qty for i in po.items), Decimal(0)))
    result["receipt_count"] = db.scalar(select(func.count()).select_from(PurchaseReceipt).where(PurchaseReceipt.po_id == po.id))
    result["items"] = [dict(id=i.id, sku_id=i.sku_id, sku_code=db.get(SKU, i.sku_id).sku_code,
        ordered_qty=i.ordered_qty, received_qty=i.received_qty, remaining_qty=i.ordered_qty - i.received_qty,
        unit_cost=float(i.unit_cost)) for i in po.items]
    return result


def purchase_order_detail(db, user, po_id):
    po = _po(db, user, po_id, for_update=False)
    result = purchase_order_dict(db, po)
    receipts = db.scalars(select(PurchaseReceipt).where(PurchaseReceipt.po_id == po.id)
                         .order_by(PurchaseReceipt.received_at)).all()
    result["receipts"] = []
    for receipt in receipts:
        r = {c.name: getattr(receipt, c.name) for c in receipt.__table__.columns}
        r["items"] = []
        for item in db.scalars(select(PurchaseReceiptItem).where(PurchaseReceiptItem.receipt_id == receipt.id)).all():
            it = {c.name: getattr(item, c.name) for c in item.__table__.columns}
            it["sku_code"] = db.get(SKU, item.sku_id).sku_code
            it["inventory_txn_nos"] = json.loads(item.inventory_txn_nos or "[]")
            r["items"].append(it)
        result["receipts"].append(r)
    rec = None
    restricted_source = None
    if po.source_recommendation_id:
        try:
            rec = require_recommendation_access(db, user, po.source_recommendation_id)
        except PermissionError:
            restricted_source = {"restricted": True, "id": po.source_recommendation_id,
                "message": "来源补货建议含跨仓数据，当前账号无权查看明细"}
    draft = db.get(AIActionDraft, po.source_draft_id) if po.source_draft_id else None
    result["source_recommendation"] = recommendation_dict(db, rec) if rec else restricted_source
    from .decision import accessible
    payload = json.loads(draft.payload_json) if draft else {}
    if payload.get("scope") and not accessible(user, payload["scope"]):
        draft = None
    result["source_draft"] = dict(id=draft.id, title=draft.title, status=draft.status,
        payload=payload) if draft else None
    changes = db.scalars(select(PurchaseOrderChange).where(PurchaseOrderChange.po_id == po.id)
                         .order_by(PurchaseOrderChange.created_at)).all()
    result["changes"] = [{
        "id": ch.id, "change_no": ch.change_no, "changed_by": ch.changed_by,
        "reason": ch.reason, "before": json.loads(ch.before_json), "after": json.loads(ch.after_json),
        "created_at": ch.created_at,
    } for ch in changes]
    related = [po.id, po.po_no] + [r.id for r in receipts]
    if rec:
        related.append(rec.id)
    if draft:
        related.append(draft.id)
    txn_nos = [n for r in result["receipts"] for i in r["items"] for n in i["inventory_txn_nos"]]
    txn_keys = db.scalars(select(InventoryTransaction.request_key).where(InventoryTransaction.txn_no.in_(txn_nos))).all()
    logs = db.scalars(select(AuditLog).order_by(AuditLog.created_at)).all()
    result["audit_logs"] = [{c.name: getattr(log, c.name) for c in log.__table__.columns}
        for log in logs if log.resource_id in related or
        (log.action == "inventory.post_inbound" and (log.detail or "").rsplit("key=", 1)[-1] in txn_keys)]
    return result


class ReceiptConflict(ValueError):
    """An idempotency key already identifies a different receipt."""


def receive_purchase_order(db: Session, *, user: UserContext, po_id: str, po_item_id: str,
        request_key: str, received_qty: int | None = None, qc_status: str | None = None,
        passed_qty: int = 0, damaged_qty: int = 0, hold_qty: int = 0,
        freight_fee: Decimal = Decimal("0.00"), note: str = "") -> dict:
    user.require_roles(["admin", "buyer", "warehouse"])
    user.require_action("purchase" if user.role == "buyer" else "stock")
    po = _po(db, user, po_id)
    if len(request_key.strip()) < 4:
        raise ValueError("request_key 至少 4 个字符")
    buckets = {"passed": passed_qty, "damaged": damaged_qty, "hold": hold_qty}
    if any(not isinstance(q, int) or q < 0 for q in buckets.values()):
        raise ValueError("质检数量必须是非负整数")
    if not sum(buckets.values()) and received_qty is not None:
        if qc_status not in (None, "passed", "damaged", "hold"):
            raise ValueError("不支持的质检状态")
        buckets[qc_status or "passed"] = received_qty
    total = sum(buckets.values())
    if total <= 0:
        raise ValueError("收货数量合计必须大于 0")
    freight_dec = Decimal(str(freight_fee or 0)).quantize(Decimal("0.01"))
    existing = db.scalar(select(PurchaseReceipt).where(PurchaseReceipt.request_key == request_key))
    if existing:
        existing_item = db.scalar(select(PurchaseReceiptItem).where(PurchaseReceiptItem.receipt_id == existing.id))
        if existing.po_id != po.id or not existing_item or existing_item.po_item_id != po_item_id:
            raise ReceiptConflict("request_key 已用于其他收货单或明细")
        previous_fee = db.scalar(select(InventoryBatch.freight_allocated).where(
            InventoryBatch.receipt_id == existing.id)) or Decimal(0)
        # Opening receipts have no historical stock transactions or original request memo.
        has_history = bool(json.loads(existing_item.inventory_txn_nos or "[]"))
        if (any(getattr(existing_item, f"{key}_qty") != qty for key, qty in buckets.items())
                or previous_fee != freight_dec
                or ((has_history or note) and (existing.note or "") != note)):
            raise ReceiptConflict("同一收货编号的质检数量、运费或备注已变化，请核对原单")
        item = db.get(PurchaseOrderItem, existing_item.po_item_id)
        balance = db.scalar(select(InventoryBalance).where(InventoryBalance.sku_id == item.sku_id,
                                                           InventoryBalance.warehouse_id == po.warehouse_id))
        return _receipt_result(po, item, existing, existing_item, balance, True)
    if freight_dec and not buckets["passed"]:
        raise ValueError("无良品入库时不能分摊运费")
    if po.status not in ("approved", "partially_received"):
        raise ValueError(f"当前采购单状态为 {po.status}，不允许收货过账")
    item = next((i for i in po.items if i.id == po_item_id), None)
    if not item:
        raise ValueError(f"采购单明细不存在: {po_item_id}")
    require_purchasable_sku(db, item.sku_id, po.currency)
    validate_unit_cost(item.unit_cost)
    remaining = item.ordered_qty - item.received_qty
    if total > remaining:
        raise ValueError(f"严禁超量收货：请求 {total}，剩余未收 {remaining}")
    txn_nos = []
    for bucket, qty in buckets.items():
        if qty:
            txn, balance, replay = post_inbound(db, user=user, sku_id=item.sku_id,
                warehouse_id=po.warehouse_id, qty=qty, ref_type="purchase_order", ref_id=po.po_no,
                request_key=f"{request_key}:{bucket}", qc_status=bucket, note=note or f"PO {po.po_no} 收货过账")
            if replay:
                raise ValueError("库存幂等键已存在但缺少对应收货单，请核对流水")
            txn_nos.append(txn.txn_no)
    item.received_qty += total
    po.status = "received" if all(i.received_qty >= i.ordered_qty for i in po.items) else "partially_received"
    limits.enforce(db, user, po)
    receipt = PurchaseReceipt(id=_id("rcpt"), receipt_no=f"RCV-{uuid.uuid4().hex[:12].upper()}",
        po_id=po.id, warehouse_id=po.warehouse_id, request_key=request_key,
        status="posted", received_by=user.user_id, note=note)
    db.add(receipt)
    db.flush()
    active = [k for k, v in buckets.items() if v]
    receipt_item = PurchaseReceiptItem(id=_id("rcpti"), receipt_id=receipt.id, po_item_id=item.id,
        sku_id=item.sku_id, received_qty=total, passed_qty=buckets["passed"], damaged_qty=buckets["damaged"],
        hold_qty=buckets["hold"], qc_status=active[0] if len(active) == 1 else "split",
        inventory_txn_nos=json.dumps(txn_nos))
    db.add(receipt_item)
    batch = None
    if buckets["passed"] > 0:
        eff_cost = ((item.unit_cost * buckets["passed"] + freight_dec) / Decimal(buckets["passed"])).quantize(
            Decimal("0.0001")
        )
        batch = InventoryBatch(
            id=_id("lot"), batch_no=f"LOT-{date.today():%Y%m%d}-{uuid.uuid4().hex[:8].upper()}",
            sku_id=item.sku_id, warehouse_id=po.warehouse_id, po_id=po.id, receipt_id=receipt.id,
            qty_received=buckets["passed"], qty_remaining=buckets["passed"],
            unit_cost=item.unit_cost, freight_allocated=freight_dec,
            effective_unit_cost=eff_cost, received_date=date.today(),
        )
        db.add(batch)
    if batch:
        from .arrivals import notify_receipt
        notify_receipt(db, receipt, receipt_item, po)
    if po.status == "received":
        from .watch import close_chase
        close_chase(db, po)
        db.execute(update(HandoffTodo).where(
            HandoffTodo.ref_type == "purchase_order", HandoffTodo.ref_id == po.po_no,
            HandoffTodo.todo_type == "receiving", HandoffTodo.status == "open",
        ).values(status="done", is_read=True, resolved_at=utcnow()))
    if buckets["damaged"]:
        create_handoff_todo(db, target_role="buyer", target_module="procurement", todo_type="qc_defect",
                            source_role=user.role, source_user_id=user.user_id,
                            ref_type="purchase_order", ref_id=po.po_no, warehouse_id=po.warehouse_id,
                            title=f"{po.po_no} 质检次品待跟进",
                            detail=f"{receipt.receipt_no} {item.sku_id} 次品 {buckets['damaged']} 件。{note}")
    _audit(db, user, "receive_po", "purchase_order", po.po_no,
        dict(receipt_no=receipt.receipt_no, po_item_id=item.id, buckets=buckets, inventory_txn_nos=txn_nos, note=note))
    db.flush()
    return _receipt_result(po, item, receipt, receipt_item, balance, False, batch)


def _receipt_result(po, item, receipt, receipt_item, balance, replay, batch=None):
    txn_nos = json.loads(receipt_item.inventory_txn_nos or "[]")
    return dict(idempotent_replay=replay, receipt_no=receipt.receipt_no, po_no=po.po_no,
        po_status=po.status, item_ordered_qty=item.ordered_qty, item_received_qty=item.received_qty,
        item_remaining_qty=item.ordered_qty - item.received_qty, inventory_txn_no=txn_nos[0] if txn_nos else None,
        inventory_txn_nos=txn_nos, passed_qty=receipt_item.passed_qty, damaged_qty=receipt_item.damaged_qty,
        hold_qty=receipt_item.hold_qty, warehouse_available=balance.available if balance else None,
        warehouse_damaged=balance.damaged if balance else None,
        warehouse_inspection_hold=balance.inspection_hold if balance else None,
        batch_no=batch.batch_no if batch else None,
        effective_unit_cost=float(batch.effective_unit_cost) if batch else None)
