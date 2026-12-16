"""Deterministic read-only ERP fact collection, anomaly detection, and multi-shipment reconciliation."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.security import UserContext
from app.domains.inventory import operations as ops
from app.domains.procurement import markets
from app.models.entities import (
    FbaShipmentPlan,
    FbaShipmentPlanItem,
    InventoryBalance,
    InventoryTransaction,
    PurchaseOrder,
    ReturnOrder,
    SKU,
    SalesOrder,
    SalesOrderItem,
    Shipment,
    Store,
    TrackingNode,
    Warehouse,
)
from .timeline import simulate_joint_timeline

ELIGIBLE_ORDER_STATUSES = ("paid", "partially_shipped", "shipped", "delivered")
STALE_TRACKING_DAYS = 3
STALE_SALES_DAYS = 7


def _to_utc_date(dt: datetime | date | None) -> date | None:
    if dt is None:
        return None
    if isinstance(dt, datetime):
        if dt.tzinfo is not None:
            return dt.astimezone(timezone.utc).date()
        return dt.date()
    return dt


def _to_iso_ts(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc).isoformat()
    return dt.astimezone(timezone.utc).isoformat()


def _site_daily_demand(
    db: Session,
    user: UserContext,
    *,
    sku_id: str,
    warehouse: Warehouse,
    as_of: date,
    window_days: int,
    store_id: str | None = None,
    manual_override: Decimal | None = None,
) -> dict[str, Any]:
    """Compute site-scoped daily demand for (sku_id, warehouse) without mixing cross-country sites."""
    all_stores = list(db.scalars(select(Store).where(Store.status == "active").order_by(Store.id)))
    serving = [s for s in all_stores if warehouse.warehouse_type != "local_cn" and markets.serves(warehouse, [s])]
    if warehouse.warehouse_type == "local_cn":
        serving = [s for s in all_stores if user.can_access_store(s.id)]

    if store_id:
        user.require_store_access(store_id)
        serving = [s for s in serving if s.id == store_id]
    authorized_serving = [s for s in serving if user.can_access_store(s.id)]
    restricted_serving = ["受限"] if len(authorized_serving) != len(serving) else []

    if manual_override is not None:
        return {
            "store_ids": [s.id for s in authorized_serving],
            "marketplaces": sorted({s.marketplace for s in authorized_serving}),
            "currency": authorized_serving[0].currency if len(authorized_serving) == 1 else None,
            "daily_demand": float(manual_override),
            "observed_daily_demand": None,
            "demand_source": "manual_override",
            "is_manual_assumption": True,
            "window_days": window_days,
            "observed_days": 0,
            "missing_days": [],
            "sales_qty": 0,
            "latest_order_date": None,
            "status": "manual_override",
            "note": f"采用人工显式假设日均需求 {manual_override} 件/天（非历史观测值）",
            "restricted_stores": restricted_serving,
        }

    if serving and not authorized_serving:
        return {
            "store_ids": [],
            "marketplaces": sorted({s.marketplace for s in serving}),
            "currency": None,
            "daily_demand": None,
            "observed_daily_demand": None,
            "demand_source": "restricted",
            "is_manual_assumption": False,
            "window_days": window_days,
            "observed_days": 0,
            "missing_days": [],
            "sales_qty": 0,
            "latest_order_date": None,
            "status": "store_restricted",
            "note": "目的仓对应销售站点不在当前账号店铺授权范围，销量受限无法推演断货",
            "restricted_stores": restricted_serving,
        }

    store_ids = [s.id for s in authorized_serving]
    currency = authorized_serving[0].currency if len({s.currency for s in authorized_serving}) == 1 and authorized_serving else None
    if not store_ids:
        return {
            "store_ids": [],
            "marketplaces": [],
            "currency": None,
            "daily_demand": None,
            "observed_daily_demand": None,
            "demand_source": "unmapped_store",
            "is_manual_assumption": False,
            "window_days": window_days,
            "observed_days": 0,
            "missing_days": [],
            "sales_qty": 0,
            "latest_order_date": None,
            "status": "no_sales",
            "note": "目的仓未绑定有效销售站点，无法确定分站日需求",
            "restricted_stores": restricted_serving,
        }

    base_filters = [
        SalesOrder.status.in_(ELIGIBLE_ORDER_STATUSES),
        SalesOrder.review_status.in_(("reviewed", "pending_verify")),
        SalesOrder.store_id.in_(store_ids),
        SalesOrder.order_date <= as_of,
    ]
    latest_date = db.scalar(select(func.max(SalesOrder.order_date)).where(*base_filters))
    if not latest_date:
        return {
            "store_ids": store_ids,
            "marketplaces": sorted({s.marketplace for s in authorized_serving}),
            "currency": currency,
            "daily_demand": None,
            "observed_daily_demand": 0.0,
            "demand_source": "site_sales",
            "is_manual_assumption": False,
            "window_days": window_days,
            "observed_days": 0,
            "missing_days": [],
            "sales_qty": 0,
            "latest_order_date": None,
            "status": "no_sales",
            "note": f"站点 {', '.join(store_ids)} 截至 {as_of.isoformat()} 无有效订单，覆盖与断货未知",
            "restricted_stores": restricted_serving,
        }

    start_date = latest_date - timedelta(days=window_days - 1)
    # Determine observed store order dates + explicit TSV-covered dates
    observed_dates = set(
        db.scalars(
            select(SalesOrder.order_date)
            .where(*base_filters, SalesOrder.order_date.between(start_date, latest_date))
            .distinct()
        )
    )
    covered_map = markets.covered_dates(db, store_ids, start_date, latest_date)
    for cset in covered_map.values():
        observed_dates.update(cset)

    expected_dates = [start_date + timedelta(days=i) for i in range(window_days)]
    missing_days = [d.isoformat() for d in expected_dates if d not in observed_dates]
    covered_count = len(expected_dates) - len(missing_days)

    sku_sales_raw = db.scalar(
        select(func.coalesce(func.sum(SalesOrderItem.ordered_qty), 0))
        .join(SalesOrder, SalesOrderItem.order_id == SalesOrder.id)
        .where(
            *base_filters,
            SalesOrder.order_date.between(start_date, latest_date),
            SalesOrderItem.sku_id == sku_id,
            SalesOrder.fulfillment_channel == "fba",
            SalesOrderItem.ordered_qty > 0,
            SalesOrderItem.unit_price > 0,
        )
    )
    sku_sales_qty = int(sku_sales_raw or 0)

    stale_sales = (as_of - latest_date).days > STALE_SALES_DAYS
    if sku_sales_qty <= 0:
        return {
            "store_ids": store_ids,
            "marketplaces": sorted({s.marketplace for s in authorized_serving}),
            "currency": currency,
            "daily_demand": None,
            "observed_daily_demand": 0.0,
            "demand_source": "site_sales",
            "is_manual_assumption": False,
            "window_days": window_days,
            "observed_days": covered_count,
            "missing_days": missing_days,
            "sales_qty": 0,
            "latest_order_date": latest_date.isoformat(),
            "status": "no_sales",
            "stale": stale_sales,
            "note": f"站点 {', '.join(store_ids)} 近 {window_days} 天该 SKU 有效销量为 0，无法计算覆盖天数与断货日期",
            "restricted_stores": restricted_serving,
        }

    denom = covered_count if covered_count > 0 else window_days
    daily = round(sku_sales_qty / denom, 2)
    status = "stale_sales" if stale_sales else ("missing_days" if missing_days else "ok")
    notes = [
        f"按站点 {', '.join(store_ids)} 有效订单 {start_date.isoformat()}~{latest_date.isoformat()} 共 {sku_sales_qty} 件 / {denom} 个有效日 = {daily} 件/天"
    ]
    if missing_days:
        notes.append(f"窗口内缺失 {len(missing_days)} 个订单日（{', '.join(missing_days[:3])}），已按有效天数折算并降低置信度")
    if stale_sales:
        notes.append(f"最新订单日期 {latest_date.isoformat()} 距业务日 {as_of.isoformat()} 超过 {STALE_SALES_DAYS} 天，销量数据偏旧")

    return {
        "store_ids": store_ids,
        "marketplaces": sorted({s.marketplace for s in authorized_serving}),
        "currency": currency,
        "daily_demand": daily,
        "observed_daily_demand": daily,
        "demand_source": "site_sales",
        "is_manual_assumption": False,
        "window_days": window_days,
        "observed_days": covered_count,
        "missing_days": missing_days,
        "sales_qty": sku_sales_qty,
        "latest_order_date": latest_date.isoformat(),
        "status": status,
        "stale": stale_sales,
        "note": "；".join(notes),
        "restricted_stores": restricted_serving,
    }


def _analyze_tracking_and_anomalies(
    *,
    shipment: Shipment,
    sku_code: str,
    warehouse: Warehouse,
    plan: FbaShipmentPlan | None,
    plan_item: FbaShipmentPlanItem | None,
    nodes_asc: list[TrackingNode],
    as_of: date,
    is_focus: bool,
    is_background: bool,
) -> dict[str, Any]:
    """Deterministically inspect one shipment's ETA, tracking nodes, receipt, and anomaly signals."""
    received_qty = (
        int(shipment.qty)
        if shipment.status == "delivered"
        else int(plan_item.received_qty if plan_item else 0)
    )
    shipped_qty = int(plan_item.shipped_qty if plan_item and plan_item.shipped_qty else shipment.qty)
    if shipment.status in ("delivered", "cancelled", "draft", "ready"):
        remaining_qty = 0
    else:
        remaining_qty = max(0, shipped_qty - received_qty)

    dedup_key = f"plan_item:{plan_item.id}" if plan_item else f"shipment:{shipment.id}"
    partial_receipt = 0 < received_qty < shipped_qty or (plan is not None and plan.status == "partially_received")

    # Sort tracking nodes by sequence ascending (canonical sequence protection)
    sorted_nodes = sorted(nodes_asc, key=lambda n: n.sequence)
    node_rows: list[dict[str, Any]] = []
    node_out_of_order = False
    duplicate_node_count = 0
    prev_ts: datetime | None = None
    prev_sig: tuple[str, str, str | None] | None = None

    for n in sorted_nodes:
        ts = n.created_at
        if ts and ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        if prev_ts is not None and ts is not None and ts < prev_ts:
            node_out_of_order = True
        sig = (n.stage, n.detail, n.eta.isoformat() if n.eta else None)
        if prev_sig is not None and sig == prev_sig:
            duplicate_node_count += 1
        prev_ts = ts
        prev_sig = sig
        node_rows.append({
            "id": n.id,
            "sequence": n.sequence,
            "stage": n.stage,
            "detail": n.detail,
            "eta": n.eta.isoformat() if n.eta else None,
            "exception": n.exception,
            "owner": n.owner,
            "author": n.author,
            "at": _to_iso_ts(n.created_at),
        })

    latest_node = sorted_nodes[-1] if sorted_nodes else None
    latest_node_date = _to_utc_date(latest_node.created_at) if latest_node else None
    stale_days = (as_of - latest_node_date).days if latest_node_date else None

    # Protect latest sequence ETA from older nodes
    effective_eta = shipment.estimated_eta
    eta_conflict_with_node = False
    if latest_node and latest_node.eta and shipment.estimated_eta and latest_node.eta != shipment.estimated_eta:
        eta_conflict_with_node = True

    delay_days = (
        (effective_eta - shipment.planned_eta).days
        if effective_eta is not None and shipment.planned_eta is not None
        else None
    )
    days_until_eta = (effective_eta - as_of).days if effective_eta is not None else None

    # Physical milestone distinction: port customs vs arrived at destination warehouse vs shelved sellable
    latest_stage = latest_node.stage if latest_node else None
    arrived_at_port = latest_stage in ("目的港清关", "查验延误")
    arrived_not_shelved = (
        latest_stage == "已到达目的仓"
        and shipment.status != "delivered"
        and remaining_qty > 0
    )
    shelved_sellable = shipment.status == "delivered" and remaining_qty == 0

    if shelved_sellable:
        fulfillment_stage = "shelved_sellable"
        fulfillment_stage_label = "已签收入库可售"
    elif arrived_not_shelved:
        fulfillment_stage = "arrived_not_shelved"
        fulfillment_stage_label = "已到目的仓待签收上架（未计入可售）"
    elif partial_receipt:
        fulfillment_stage = "partially_received"
        fulfillment_stage_label = f"部分签收（已收 {received_qty}/{shipped_qty}，仍在途 {remaining_qty} 件）"
    elif arrived_at_port:
        fulfillment_stage = "port_customs"
        fulfillment_stage_label = f"目的港阶段（{latest_stage}）"
    elif latest_stage == "预约派送":
        fulfillment_stage = "appointment_delivery"
        fulfillment_stage_label = "预约派送中"
    elif latest_stage in ("已揽收", "干线起运"):
        fulfillment_stage = "in_transit"
        fulfillment_stage_label = f"干线在途（{latest_stage}）"
    else:
        fulfillment_stage = "untracked_in_transit"
        fulfillment_stage_label = "在途（暂无承运节点）"

    anomalies: list[dict[str, Any]] = []
    evidence_gaps: list[str] = []

    if shipment.shipment_type == "fba_inbound" and shipment.status in ("shipped", "delayed"):
        if effective_eta is None:
            anomalies.append({
                "code": "eta_missing",
                "severity": "high",
                "label": "ETA 缺失待确认",
                "detail": "货件缺少最新预计到仓日期（estimated_eta），不能假设准时到达。",
            })
            evidence_gaps.append(f"{shipment.shipment_no} 缺少预计 ETA，需向承运商核实")
        else:
            if days_until_eta is not None and days_until_eta < 0:
                anomalies.append({
                    "code": "eta_overdue",
                    "severity": "high",
                    "label": f"ETA 已逾期 {abs(days_until_eta)} 天未签收",
                    "detail": f"预计到仓日 {effective_eta.isoformat()} 已晚于业务基准日 {as_of.isoformat()}，仓库尚未签收。",
                })
            if delay_days is not None and delay_days > 0:
                anomalies.append({
                    "code": "eta_delayed",
                    "severity": "high" if delay_days >= 5 else "medium",
                    "label": f"较原计划延误 {delay_days} 天",
                    "detail": f"原计划 ETA {shipment.planned_eta.isoformat()}，最新 ETA {effective_eta.isoformat()}。",
                })
            elif delay_days is not None and delay_days < 0:
                anomalies.append({
                    "code": "eta_early",
                    "severity": "info",
                    "label": f"较原计划提前 {abs(delay_days)} 天",
                    "detail": f"原计划 ETA {shipment.planned_eta.isoformat()}，最新 ETA {effective_eta.isoformat()}。",
                })

        if latest_node is None:
            anomalies.append({
                "code": "no_tracking_nodes",
                "severity": "medium",
                "label": "暂无承运轨迹节点",
                "detail": "系统未录得承运商节点更新，不编造实时轨迹与延误原因，需人工核查运单。",
            })
            evidence_gaps.append(f"{shipment.shipment_no} 暂无承运轨迹节点")
        else:
            if latest_node.exception and latest_node.exception != "无异常":
                anomalies.append({
                    "code": "carrier_exception",
                    "severity": "high",
                    "label": f"承运异常：{latest_node.exception}",
                    "detail": f"最新节点「{latest_node.stage}」：{latest_node.detail}（跟进人：{latest_node.owner}）。",
                })
            if stale_days is not None and stale_days >= STALE_TRACKING_DAYS:
                anomalies.append({
                    "code": "stale_tracking",
                    "severity": "medium",
                    "label": f"轨迹 {stale_days} 天未更新",
                    "detail": f"最近节点时间 {latest_node_date.isoformat()} 距业务日 {as_of.isoformat()} 已达 {stale_days} 天。",
                })
                evidence_gaps.append(f"{shipment.shipment_no} 轨迹超过 {stale_days} 天无更新")

        if node_out_of_order:
            anomalies.append({
                "code": "node_out_of_order",
                "severity": "medium",
                "label": "轨迹节点时间倒序告警",
                "detail": "存在高序号节点时间早于低序号节点的记录；已按节点序号顺序保护，迟到旧消息未覆盖最新 ETA。",
            })
        if duplicate_node_count > 0:
            anomalies.append({
                "code": "duplicate_tracking_nodes",
                "severity": "low",
                "label": f"存在 {duplicate_node_count} 条重复轨迹记录",
                "detail": "相邻轨迹节点内容重复，已在汇总中去重，不影响在途数量计量。",
            })
        if eta_conflict_with_node:
            anomalies.append({
                "code": "eta_node_conflict",
                "severity": "medium",
                "label": "货件 ETA 与最新轨迹节点不一致",
                "detail": f"货件主记录 ETA {shipment.estimated_eta} 与最新节点 ETA {latest_node.eta} 存在差异，请人工核对。",
            })
        if arrived_not_shelved:
            anomalies.append({
                "code": "arrived_not_shelved",
                "severity": "high",
                "label": "承运已到仓但未签收上架",
                "detail": f"轨迹显示「已到达目的仓」，但仓库仍有 {remaining_qty} 件未过账签收，不可计入当前可售库存。",
            })
        if partial_receipt and latest_stage in ("已揽收", "干线起运"):
            anomalies.append({
                "code": "carrier_warehouse_conflict",
                "severity": "high",
                "label": "承运状态与仓库签收冲突",
                "detail": f"仓库已部分签收 {received_qty} 件，但最新轨迹仍停留在「{latest_stage}」，请核对分箱或承运回传。",
            })
    elif shipment.status == "delivered" and plan_item and plan_item.received_qty < plan_item.shipped_qty:
        anomalies.append({
            "code": "carrier_warehouse_conflict",
            "severity": "high",
            "label": "货件已标记送达但计划未全额签收",
            "detail": f"货件状态为 delivered，但关联调拨计划仅实收 {plan_item.received_qty}/{plan_item.shipped_qty} 件。",
        })

    if shipment.planned_eta is None and shipment.shipment_type == "fba_inbound":
        evidence_gaps.append(f"{shipment.shipment_no} 缺少原计划 ETA，无法确认相对原计划的延误天数")

    return {
        "id": shipment.id,
        "shipment_no": shipment.shipment_no,
        "shipment_type": shipment.shipment_type,
        "dedup_key": dedup_key,
        "sku_id": shipment.sku_id,
        "sku_code": sku_code,
        "warehouse_id": warehouse.id,
        "warehouse_code": warehouse.code,
        "warehouse_name": warehouse.name,
        "warehouse_type": warehouse.warehouse_type,
        "stock_pool": ops.stock_pool(warehouse),
        "plan_id": plan.id if plan else None,
        "plan_no": plan.plan_no if plan else None,
        "plan_status": plan.status if plan else None,
        "from_warehouse_id": plan.from_warehouse_id if plan else None,
        "channel_code": plan.channel_code if plan else None,
        "carrier": shipment.carrier,
        "tracking_no": shipment.tracking_no,
        "status": shipment.status,
        "shipped_qty": shipped_qty,
        "received_qty": received_qty,
        "remaining_qty": remaining_qty,
        "partial_receipt": partial_receipt,
        "planned_eta": shipment.planned_eta.isoformat() if shipment.planned_eta else None,
        "estimated_eta": effective_eta.isoformat() if effective_eta else None,
        "eta_pending": effective_eta is None,
        "delay_days": delay_days,
        "days_until_eta": days_until_eta,
        "fulfillment_stage": fulfillment_stage,
        "fulfillment_stage_label": fulfillment_stage_label,
        "arrived_not_shelved": arrived_not_shelved,
        "node_count": len(node_rows),
        "latest_node": node_rows[-1] if node_rows else None,
        "latest_update_date": latest_node_date.isoformat() if latest_node_date else None,
        "stale_days": stale_days,
        "node_out_of_order": node_out_of_order,
        "duplicate_node_count": duplicate_node_count,
        "anomalies": anomalies,
        "anomaly_codes": [a["code"] for a in anomalies],
        "evidence_gaps": evidence_gaps,
        "is_focus": is_focus,
        "is_background": is_background,
        "nodes": list(reversed(node_rows)),  # newest first for UI display
    }


def collect_logistics_facts(
    db: Session,
    user: UserContext,
    scope_ctx: dict[str, Any],
) -> dict[str, Any]:
    """Collect all authorized read-only facts and compute joint timelines per (sku_id, warehouse_id)."""
    as_of: date = scope_ctx["as_of"]
    req = scope_ctx["req"]
    auth_wh_ids: list[str] = scope_ctx["authorized_warehouse_ids"]
    warehouses_by_id: dict[str, Warehouse] = scope_ctx["warehouses_by_id"]

    # 1. Read-only reuse of Agent 06 inventory balances, holds & pending returns
    inv_as_of, balance_rows = ops.balances(
        db,
        user,
        sku_code=scope_ctx["sku_code"],
        warehouse_id=scope_ctx["warehouse_id"],
    )
    if scope_ctx["store_id"]:
        balance_rows = [r for r in balance_rows if r["warehouse_id"] in warehouses_by_id]
    pending_returns = ops.pending_returns(
        db,
        user,
        sku_code=scope_ctx["sku_code"],
        warehouse_id=scope_ctx["warehouse_id"],
    )
    if scope_ctx["store_id"]:
        selected = set(db.scalars(select(ReturnOrder.id).where(
            ReturnOrder.store_id == scope_ctx["store_id"],
            ReturnOrder.id.in_([r["id"] for r in pending_returns]))))
        pending_returns = [r for r in pending_returns if r["id"] in selected and r["warehouse_id"] in warehouses_by_id]
    holds = [r for r in balance_rows if r["inspection_hold"] > 0]
    balance_by_pair = {(r["sku_id"], r["warehouse_id"]): r for r in balance_rows}

    # 2. Query all shipments in authorized scope
    stmt = (
        select(Shipment, SKU.sku_code, Warehouse)
        .join(SKU, Shipment.sku_id == SKU.id)
        .join(Warehouse, Shipment.warehouse_id == Warehouse.id)
        .where(Shipment.warehouse_id.in_(auth_wh_ids) if auth_wh_ids else False)
        .order_by(Shipment.created_at.desc(), Shipment.id.asc())
    )
    if scope_ctx["sku_id"]:
        stmt = stmt.where(Shipment.sku_id == scope_ctx["sku_id"])
    if scope_ctx["warehouse_id"]:
        stmt = stmt.where(Shipment.warehouse_id == scope_ctx["warehouse_id"])

    raw_shipments = list(db.execute(stmt).all())

    # Map plan items & plans
    prefix = "fba-shipment:"
    plan_item_ids = [
        s.request_key[len(prefix):]
        for s, _, _ in raw_shipments
        if s.request_key and s.request_key.startswith(prefix)
    ]
    plan_items_by_id: dict[str, FbaShipmentPlanItem] = {}
    plans_by_id: dict[str, FbaShipmentPlan] = {}
    if plan_item_ids:
        for item in db.scalars(select(FbaShipmentPlanItem).where(FbaShipmentPlanItem.id.in_(plan_item_ids))):
            plan_items_by_id[item.id] = item
        p_ids = list({i.plan_id for i in plan_items_by_id.values()})
        if p_ids:
            for p in db.scalars(select(FbaShipmentPlan).where(FbaShipmentPlan.id.in_(p_ids))):
                plans_by_id[p.id] = p

    tracking_nos = [s.tracking_no for s, _, _ in raw_shipments if s.tracking_no]
    plans_by_shipment_no: dict[str, FbaShipmentPlan] = {}
    if tracking_nos:
        for p in db.scalars(select(FbaShipmentPlan).where(FbaShipmentPlan.shipment_no.in_(tracking_nos))):
            if p.shipment_no:
                plans_by_shipment_no[p.shipment_no] = p

    # Load all tracking nodes for these shipments
    shp_ids = [s.id for s, _, _ in raw_shipments]
    nodes_by_shp: dict[str, list[TrackingNode]] = defaultdict(list)
    if shp_ids:
        for node in db.scalars(
            select(TrackingNode)
            .where(TrackingNode.shipment_id.in_(shp_ids))
            .order_by(TrackingNode.shipment_id, TrackingNode.sequence.asc())
        ):
            nodes_by_shp[node.shipment_id].append(node)

    # Deduplicate and classify
    focus_id = scope_ctx["focus_shipment_id"]
    carrier_filter = scope_ctx["carrier"]
    active_fba: list[dict[str, Any]] = []
    delivered_fba: list[dict[str, Any]] = []
    excluded_non_supply: list[dict[str, Any]] = []
    seen_dedup_keys: set[str] = set()
    duplicate_shipments_skipped = 0

    for s, code, wh in raw_shipments:
        p_item = (
            plan_items_by_id.get(s.request_key[len(prefix):])
            if s.request_key and s.request_key.startswith(prefix)
            else None
        )
        plan = plans_by_id.get(p_item.plan_id) if p_item else plans_by_shipment_no.get(s.tracking_no)

        if s.shipment_type != "fba_inbound":
            excluded_non_supply.append({
                "shipment_no": s.shipment_no,
                "shipment_type": s.shipment_type,
                "sku_code": code,
                "warehouse_code": wh.code,
                "qty": int(s.qty),
                "status": s.status,
                "reason": "销售履约尾程发货，绝不作为补给在途计入",
            })
            continue

        if s.status in ("cancelled", "draft", "ready"):
            excluded_non_supply.append({
                "shipment_no": s.shipment_no,
                "shipment_type": s.shipment_type,
                "sku_code": code,
                "warehouse_code": wh.code,
                "qty": int(s.qty),
                "status": s.status,
                "reason": f"状态为 {s.status}，未发运或已取消，不计入在途供给",
            })
            continue

        is_focus = focus_id is not None and s.id == focus_id
        # Carrier filter applies to focus selection; same (sku, wh) shipments stay as background!
        matches_carrier = not carrier_filter or s.carrier == carrier_filter
        is_bg = (focus_id is not None and not is_focus) or (carrier_filter is not None and not matches_carrier)

        row = _analyze_tracking_and_anomalies(
            shipment=s,
            sku_code=code,
            warehouse=wh,
            plan=plan,
            plan_item=p_item,
            nodes_asc=nodes_by_shp.get(s.id, []),
            as_of=as_of,
            is_focus=is_focus,
            is_background=is_bg,
        )

        if row["dedup_key"] in seen_dedup_keys:
            duplicate_shipments_skipped += 1
            continue
        seen_dedup_keys.add(row["dedup_key"])

        if s.status == "delivered" or row["remaining_qty"] <= 0:
            delivered_fba.append(row)
        else:
            active_fba.append(row)

    # If carrier filter is active (without explicit focus shipment), keep only pairs that have at least one matching carrier shipment
    if carrier_filter and not focus_id:
        matched_pairs = {(r["sku_id"], r["warehouse_id"]) for r in active_fba if not r["is_background"]}
        active_fba = [r for r in active_fba if (r["sku_id"], r["warehouse_id"]) in matched_pairs]

    # 3. Group active_fba by (sku_id, warehouse_id) and run unified multi-shipment timeline simulation
    by_pair_shipments: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for shp in active_fba:
        by_pair_shipments[(shp["sku_id"], shp["warehouse_id"])].append(shp)

    timelines: list[dict[str, Any]] = []
    timeline_by_pair: dict[tuple[str, str], dict[str, Any]] = {}
    reconciliation_issues: list[dict[str, Any]] = []

    for (sku_id, wh_id), shp_list in sorted(by_pair_shipments.items(), key=lambda kv: (kv[1][0]["sku_code"], kv[0][1])):
        wh = warehouses_by_id[wh_id]
        sku_code = shp_list[0]["sku_code"]
        bal = balance_by_pair.get((sku_id, wh_id))
        initial_available = int(bal["available"]) if bal else 0
        balance_inbound = int(bal["inbound"]) if bal else None
        shipments_remaining_total = sum(s["remaining_qty"] for s in shp_list)

        if balance_inbound is not None and balance_inbound != shipments_remaining_total:
            recon = {
                "status": "mismatch",
                "sku_code": sku_code,
                "warehouse_id": wh_id,
                "warehouse_code": wh.code,
                "balance_inbound": balance_inbound,
                "shipments_remaining_total": shipments_remaining_total,
                "diff": shipments_remaining_total - balance_inbound,
                "note": (
                    f"{sku_code}@{wh.code} 库存余额在途 {balance_inbound} 件与未签收货件剩余合计 {shipments_remaining_total} 件不一致；"
                    "按货件剩余量去重推演，严禁将余额与货件数量相加。"
                ),
            }
            reconciliation_issues.append(recon)
        else:
            recon = {
                "status": "matched" if balance_inbound is not None else "no_balance_row",
                "sku_code": sku_code,
                "warehouse_id": wh_id,
                "warehouse_code": wh.code,
                "balance_inbound": balance_inbound,
                "shipments_remaining_total": shipments_remaining_total,
                "diff": 0 if balance_inbound is not None else None,
                "note": (
                    f"库存余额在途 {balance_inbound} 件与在途货件剩余合计 {shipments_remaining_total} 件一致（未重复叠加）。"
                    if balance_inbound is not None
                    else "目的仓暂无库存余额主记录，按初始可售 0 与在途货件剩余量推演。"
                ),
            }

        demand_info = _site_daily_demand(
            db,
            user,
            sku_id=sku_id,
            warehouse=wh,
            as_of=as_of,
            window_days=scope_ctx["sales_window_days"],
            store_id=scope_ctx["store_id"],
            manual_override=req.daily_demand_override,
        )
        ops_daily = bal.get("recent_daily_sales") if bal and not scope_ctx["store_id"] and scope_ctx["sales_window_days"] == 7 else None
        cross_site_diff_note = None
        if (
            demand_info["observed_daily_demand"] is not None
            and ops_daily is not None
            and abs(float(ops_daily) - float(demand_info["observed_daily_demand"])) > 0.05
        ):
            cross_site_diff_note = (
                f"统计范围有差异：目的仓对应站点 FBA 日均 {demand_info['observed_daily_demand']} 件，"
                f"全授权店铺合计日均 {ops_daily} 件；本推演严格采用目的仓对应站点日需求，避免跨国混算。"
            )

        sim = simulate_joint_timeline(
            as_of=as_of,
            initial_available=initial_available,
            daily_demand=demand_info["daily_demand"],
            shipments=shp_list,
            horizon_days=scope_ctx["horizon_days"],
            arrival_buffer_days=scope_ctx["arrival_buffer_days"],
        )

        # Also compute legacy single-pair cover_days for consistency with get_shipment_eta_risks
        site_cover_days = (
            round(initial_available / demand_info["daily_demand"], 1)
            if demand_info["daily_demand"] and demand_info["daily_demand"] > 0
            else None
        )

        # Classify overall pair risk clearly distinguishing:
        # delayed-with-stockout vs delayed-but-stock-sufficient vs on-time-but-planned-shortage vs uncalculable
        any_delayed = any((s["delay_days"] or 0) > 0 for s in shp_list)
        any_missing_eta = any(s["eta_pending"] for s in shp_list)
        any_arrived_not_shelved = any(s["arrived_not_shelved"] for s in shp_list)
        any_conflict = any("carrier_warehouse_conflict" in s["anomaly_codes"] for s in shp_list)

        if not sim["calculable"]:
            risk_classification = "demand_unknown"
            risk_label = "销量缺失/受限，断货待核"
        elif sim["delay_added_shortage_qty"] and sim["delay_added_shortage_qty"] > 0:
            risk_classification = "delay_induced_stockout"
            risk_label = f"延误新增断货 {sim['delay_added_shortage_qty']} 件（{sim['delay_added_stockout_days']} 天）"
        elif sim["total_shortage_qty"] and sim["total_shortage_qty"] > 0:
            risk_classification = "planned_baseline_stockout"
            risk_label = f"原计划已有缺口 {sim['total_shortage_qty']} 件（非本次延误新增）"
        elif any_delayed:
            risk_classification = "delayed_stock_sufficient"
            risk_label = "货件延误但当前库存充足，预计不断货"
        elif any_missing_eta or any_arrived_not_shelved or any_conflict:
            risk_classification = "tracking_or_eta_watch"
            risk_label = "ETA 缺失或到仓未上架，需核对"
        else:
            risk_classification = "healthy"
            risk_label = "在途履约与库存覆盖正常"

        tl_entry = {
            "sku_id": sku_id,
            "sku_code": sku_code,
            "warehouse_id": wh_id,
            "warehouse_code": wh.code,
            "warehouse_name": wh.name,
            "stock_pool": ops.stock_pool(wh),
            "initial_available": initial_available,
            "on_hand": int(bal["on_hand"]) if bal else 0,
            "reserved": int(bal["reserved"]) if bal else 0,
            "inspection_hold": int(bal["inspection_hold"]) if bal else 0,
            "damaged": int(bal["damaged"]) if bal else 0,
            "balance_inbound": balance_inbound,
            "shipments_remaining_total": shipments_remaining_total,
            "shipment_count": len(shp_list),
            "shipment_nos": [s["shipment_no"] for s in shp_list],
            "inbound_reconciliation": recon,
            "demand": demand_info,
            "cross_site_diff_note": cross_site_diff_note,
            "site_cover_days": site_cover_days,
            "risk_classification": risk_classification,
            "risk_label": risk_label,
            "simulation": sim,
        }
        timelines.append(tl_entry)
        timeline_by_pair[(sku_id, wh_id)] = tl_entry

    # 4. Compute deterministic priority score & enrich each active shipment with timeline context
    for shp in active_fba:
        tl = timeline_by_pair[(shp["sku_id"], shp["warehouse_id"])]
        sim = tl["simulation"]
        bal = balance_by_pair.get((shp["sku_id"], shp["warehouse_id"]), {})
        legacy_cover = bal.get("cover_days")
        legacy_eta = shp["days_until_eta"]
        legacy_gap = (
            max(0, round(legacy_eta - float(legacy_cover), 1))
            if legacy_eta is not None and legacy_cover is not None
            else None
        )
        shp["cover_days"] = legacy_cover
        shp["site_cover_days"] = tl["site_cover_days"]
        shp["stockout_gap_days"] = legacy_gap
        shp["timeline_risk_classification"] = tl["risk_classification"]
        shp["timeline_risk_label"] = tl["risk_label"]
        shp["delay_added_shortage_qty"] = sim["delay_added_shortage_qty"]
        shp["total_shortage_qty"] = sim["total_shortage_qty"]
        shp["first_stockout_date"] = sim["first_stockout_date"]
        shp["recovery_date"] = sim["recovery_date"]
        shp["same_pair_other_shipments"] = [
            s["shipment_no"]
            for s in by_pair_shipments[(shp["sku_id"], shp["warehouse_id"])]
            if s["id"] != shp["id"]
        ]

        score = 0
        if (sim["delay_added_shortage_qty"] or 0) > 0:
            score += 60 + min(30, int(sim["delay_added_shortage_qty"] or 0))
        elif (sim["total_shortage_qty"] or 0) > 0:
            score += 45 + min(20, int(sim["total_shortage_qty"] or 0))
        if shp["eta_pending"]:
            score += 35
        if shp["arrived_not_shelved"]:
            score += 35
        if "eta_overdue" in shp["anomaly_codes"]:
            score += 40
        if "carrier_warehouse_conflict" in shp["anomaly_codes"]:
            score += 30
        if "carrier_exception" in shp["anomaly_codes"]:
            score += 20
        if (shp["delay_days"] or 0) > 0:
            score += min(15, int(shp["delay_days"]))
        if "stale_tracking" in shp["anomaly_codes"] or "no_tracking_nodes" in shp["anomaly_codes"]:
            score += 10
        if shp["is_focus"]:
            score += 5

        shp["priority_score"] = score
        if score >= 60:
            shp["priority"] = "P0"
        elif score >= 30:
            shp["priority"] = "P1"
        elif score >= 10:
            shp["priority"] = "P2"
        else:
            shp["priority"] = "normal"

    # Sort priority queue: focus first if requested, then priority_score desc, then shipment_no
    active_fba.sort(key=lambda s: (not s["is_focus"], -s["priority_score"], s["shipment_no"]))

    # 5. Collect pending FBA shipment plans & open POs in authorized scope (for transfer/channel switch options)
    pending_plans = ops.plans(db, user, pending=True)
    if scope_ctx["sku_code"]:
        pending_plans = [
            p for p in pending_plans
            if any(i["sku_code"] == scope_ctx["sku_code"] for i in p["items"])
        ]

    # Domestic / other warehouse available stock for potential transfer remedy (authorized warehouses only)
    all_auth_balances = list(
        db.execute(
            select(InventoryBalance, SKU.sku_code, Warehouse)
            .join(SKU, InventoryBalance.sku_id == SKU.id)
            .join(Warehouse, InventoryBalance.warehouse_id == Warehouse.id)
            .where(InventoryBalance.warehouse_id.in_(auth_wh_ids) if auth_wh_ids else False)
        ).all()
    )
    source_stock_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    # Subtract unapproved draft/submitted outbound plan quantities from source warehouse available stock
    draft_held: dict[tuple[str, str], int] = defaultdict(int)
    for p in db.scalars(
        select(FbaShipmentPlan)
        .options(selectinload(FbaShipmentPlan.items))
        .where(FbaShipmentPlan.status.in_(("draft", "submitted")))
    ):
        for it in p.items:
            draft_held[(p.from_warehouse_id, it.sku_id)] += int(it.planned_qty)

    for bal_obj, code, wh in all_auth_balances:
        held_by_drafts = draft_held.get((wh.id, bal_obj.sku_id), 0)
        free_for_transfer = max(0, int(bal_obj.available) - held_by_drafts)
        source_stock_by_sku[bal_obj.sku_id].append({
            "warehouse_id": wh.id,
            "warehouse_code": wh.code,
            "warehouse_name": wh.name,
            "warehouse_type": wh.warehouse_type,
            "stock_pool": ops.stock_pool(wh),
            "available": int(bal_obj.available),
            "draft_plan_held": held_by_drafts,
            "free_for_transfer": free_for_transfer,
            "inspection_hold": int(bal_obj.inspection_hold),
        })

    # Open purchase orders arriving at authorized source warehouses
    open_pos_by_sku: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for po in db.scalars(
        select(PurchaseOrder)
        .options(selectinload(PurchaseOrder.items))
        .where(PurchaseOrder.status.in_(("approved", "partially_received")))
    ):
        if not user.can_access_warehouse(po.warehouse_id):
            continue
        for item in po.items:
            rem = int(item.ordered_qty - item.received_qty)
            if rem <= 0:
                continue
            open_pos_by_sku[item.sku_id].append({
                "po_no": po.po_no,
                "warehouse_id": po.warehouse_id,
                "status": po.status,
                "remaining_qty": rem,
                "expected_date": po.expected_date.isoformat() if po.expected_date else None,
            })

    # Actual receipt dates for delivered / partially received shipments (for post-arrival review)
    receipt_txns = list(
        db.scalars(
            select(InventoryTransaction)
            .where(
                InventoryTransaction.txn_type == "receive_fba_transfer",
                InventoryTransaction.warehouse_id.in_(auth_wh_ids) if auth_wh_ids else False,
            )
            .order_by(InventoryTransaction.created_at.desc())
        )
    )
    receipt_dates_by_ref: dict[tuple[str, str, str], date] = {}
    for txn in receipt_txns:
        key = (txn.ref_id, txn.sku_id, txn.warehouse_id)
        if key not in receipt_dates_by_ref:
            receipt_dates_by_ref[key] = _to_utc_date(txn.created_at) or as_of

    return {
        "as_of": as_of.isoformat(),
        "as_of_date": as_of,
        "as_of_is_demo_default": scope_ctx["as_of_is_demo_default"],
        "inventory_as_of": inv_as_of.isoformat(),
        "active_shipments": active_fba,
        "delivered_shipments": delivered_fba,
        "excluded_non_supply": excluded_non_supply,
        "duplicate_shipments_skipped": duplicate_shipments_skipped,
        "timelines": timelines,
        "reconciliation_issues": reconciliation_issues,
        "holds": holds,
        "pending_returns": pending_returns,
        "pending_plans": pending_plans,
        "source_stock_by_sku": dict(source_stock_by_sku),
        "open_pos_by_sku": dict(open_pos_by_sku),
        "receipt_dates_by_ref": receipt_dates_by_ref,
        "balances": balance_rows,
    }
