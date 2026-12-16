from __future__ import annotations

"""
【库存核心契约】统一库存事务服务。
全系统唯一允许变更 inventory_balances 的入口：
- post_inbound: 采购收货入库调用
- post_outbound: 销售订单发货调用
- post_return_inbound: 退货质检入库调用（次品绝不进入可用库存）
所有操作强制校验 request_key 幂等与仓库数据权限，并写入 inventory_transactions 与 audit_logs。
"""

import hashlib
import json
import uuid
from datetime import date, datetime, timezone

from sqlalchemy import case, select, update
from sqlalchemy.orm import Session

from app.core.audit import write_audit_log
from app.core.security import UserContext
from app.models.entities import InventoryBalance, InventoryTransaction, Shipment, SKU, Warehouse, utcnow


def refresh_inbound_eta(db: Session, sku_id: str, warehouse_id: str):
    """Only metadata changes. Do not count the full pool before its last shipment arrives."""
    db.flush()
    balance = db.scalar(select(InventoryBalance).where(
        InventoryBalance.sku_id == sku_id, InventoryBalance.warehouse_id == warehouse_id
    ).with_for_update())
    if not balance or not balance.inbound:
        return
    dates = db.scalars(select(Shipment.estimated_eta).where(
        Shipment.sku_id == sku_id, Shipment.warehouse_id == warehouse_id,
        Shipment.shipment_type == "fba_inbound", Shipment.status.in_(("shipped", "delayed"))
    )).all()
    if dates:
        balance.inbound_eta = max(dates) if all(dates) else None


def _get_or_create_balance(db: Session, sku_id: str, warehouse_id: str) -> InventoryBalance:
    stmt = select(InventoryBalance).where(
        InventoryBalance.sku_id == sku_id,
        InventoryBalance.warehouse_id == warehouse_id,
    ).with_for_update()
    balance = db.execute(stmt).scalar_one_or_none()
    if balance is None:
        balance = InventoryBalance(
            id=f"inv-{uuid.uuid4().hex[:10]}",
            sku_id=sku_id,
            warehouse_id=warehouse_id,
            on_hand=0,
            reserved=0,
            inspection_hold=0,
            inbound=0,
            damaged=0,
        )
        db.add(balance)
        db.flush()
    return balance


def _find_existing_txn(db: Session, request_key: str) -> InventoryTransaction | None:
    stmt = select(InventoryTransaction).where(InventoryTransaction.request_key == request_key)
    return db.execute(stmt).scalar_one_or_none()


def post_inbound(
    db: Session,
    *,
    user: UserContext,
    sku_id: str,
    warehouse_id: str,
    qty: int,
    ref_type: str,
    ref_id: str,
    request_key: str,
    qc_status: str = "passed",
    note: str = "",
) -> tuple[InventoryTransaction, InventoryBalance, bool]:
    """
    采购入库过账。返回 (txn, balance, idempotent_replay)。
    - qc_status == 'passed': 增加 on_hand
    - qc_status == 'hold': 增加 on_hand 与 inspection_hold（不计入 available）
    - qc_status == 'damaged': 增加 on_hand 与 damaged（不计入 available）
    """
    user.require_warehouse_access(warehouse_id)
    if qty <= 0:
        raise ValueError("入库数量必须大于 0")

    existing = _find_existing_txn(db, request_key)
    if existing:
        balance = _get_or_create_balance(db, sku_id, warehouse_id)
        return existing, balance, True

    balance = _get_or_create_balance(db, sku_id, warehouse_id)
    balance.on_hand += qty
    if qc_status == "hold":
        balance.inspection_hold += qty
    elif qc_status == "damaged":
        balance.damaged += qty
    if ref_type not in ("purchase_order", "return_order") and balance.inbound >= qty:
        balance.inbound -= qty
    balance.updated_at = datetime.now(timezone.utc)

    txn = InventoryTransaction(
        id=f"itxn-{uuid.uuid4().hex[:10]}",
        txn_no=f"ITXN-IN-{uuid.uuid4().hex[:8].upper()}",
        sku_id=sku_id,
        warehouse_id=warehouse_id,
        txn_type="purchase_inbound",
        qty_delta=qty,
        ref_type=ref_type,
        ref_id=ref_id,
        request_key=request_key,
        operator_id=user.user_id,
        note=note or f"采购入库过账（质检:{qc_status}）",
    )
    db.add(txn)
    write_audit_log(
        db,
        user_id=user.user_id,
        action="inventory.post_inbound",
        resource_type="inventory_balance",
        resource_id=f"{sku_id}@{warehouse_id}",
        detail=f"qty={qty}, qc={qc_status}, ref={ref_type}:{ref_id}, key={request_key}",
    )
    db.flush()
    return txn, balance, False


def post_outbound(
    db: Session,
    *,
    user: UserContext,
    sku_id: str,
    warehouse_id: str,
    qty: int,
    ref_type: str,
    ref_id: str,
    request_key: str,
    note: str = "",
) -> tuple[InventoryTransaction, InventoryBalance, bool]:
    """销售出库过账，严格校验可用库存 available >= qty。"""
    user.require_warehouse_access(warehouse_id)
    if qty <= 0:
        raise ValueError("出库数量必须大于 0")

    existing = _find_existing_txn(db, request_key)
    if existing:
        balance = _get_or_create_balance(db, sku_id, warehouse_id)
        return existing, balance, True

    balance = _get_or_create_balance(db, sku_id, warehouse_id)
    if balance.available < qty:
        raise ValueError(
            f"可用库存不足：{sku_id}@{warehouse_id} 可用={balance.available}（现有={balance.on_hand}, "
            f"锁定={balance.reserved}, 次品={balance.damaged}, 待检={balance.inspection_hold}），请求出库={qty}"
        )

    balance.on_hand -= qty
    balance.updated_at = datetime.now(timezone.utc)

    txn = InventoryTransaction(
        id=f"itxn-{uuid.uuid4().hex[:10]}",
        txn_no=f"ITXN-OUT-{uuid.uuid4().hex[:8].upper()}",
        sku_id=sku_id,
        warehouse_id=warehouse_id,
        txn_type="sales_outbound",
        qty_delta=-qty,
        ref_type=ref_type,
        ref_id=ref_id,
        request_key=request_key,
        operator_id=user.user_id,
        note=note or f"销售出库 ref={ref_id}",
    )
    db.add(txn)
    write_audit_log(
        db,
        user_id=user.user_id,
        action="inventory.post_outbound",
        resource_type="inventory_balance",
        resource_id=f"{sku_id}@{warehouse_id}",
        detail=f"qty=-{qty}, ref={ref_type}:{ref_id}, key={request_key}",
    )
    db.flush()
    return txn, balance, False


def post_return_inbound(
    db: Session,
    *,
    user: UserContext,
    sku_id: str,
    warehouse_id: str,
    sellable_qty: int,
    damaged_qty: int,
    ref_id: str,
    request_key: str,
) -> tuple[list[InventoryTransaction], InventoryBalance, bool]:
    """退货质检入库：良品入可用库存，次品只记 damaged 绝不计入 available。"""
    user.require_warehouse_access(warehouse_id)
    total = sellable_qty + damaged_qty
    if sellable_qty < 0 or damaged_qty < 0 or total <= 0:
        raise ValueError("退货入库数量合计必须大于 0")

    existing = _find_existing_txn(db, f"{request_key}:sellable") or _find_existing_txn(db, f"{request_key}:damaged")
    if existing:
        balance = _get_or_create_balance(db, sku_id, warehouse_id)
        return [existing], balance, True

    balance = _get_or_create_balance(db, sku_id, warehouse_id)
    txns: list[InventoryTransaction] = []
    if sellable_qty > 0:
        balance.on_hand += sellable_qty
        t1 = InventoryTransaction(
            id=f"itxn-{uuid.uuid4().hex[:10]}",
            txn_no=f"ITXN-RET-{uuid.uuid4().hex[:8].upper()}",
            sku_id=sku_id,
            warehouse_id=warehouse_id,
            txn_type="return_sellable_inbound",
            qty_delta=sellable_qty,
            ref_type="return_order",
            ref_id=ref_id,
            request_key=f"{request_key}:sellable",
            operator_id=user.user_id,
            note="退货质检良品入库",
        )
        db.add(t1)
        txns.append(t1)
    if damaged_qty > 0:
        balance.on_hand += damaged_qty
        balance.damaged += damaged_qty
        t2 = InventoryTransaction(
            id=f"itxn-{uuid.uuid4().hex[:10]}",
            txn_no=f"ITXN-DMG-{uuid.uuid4().hex[:8].upper()}",
            sku_id=sku_id,
            warehouse_id=warehouse_id,
            txn_type="return_damaged_inbound",
            qty_delta=damaged_qty,
            ref_type="return_order",
            ref_id=ref_id,
            request_key=f"{request_key}:damaged",
            operator_id=user.user_id,
            note="退货质检次品隔离入库（不可售）",
        )
        db.add(t2)
        txns.append(t2)

    balance.updated_at = datetime.now(timezone.utc)
    write_audit_log(
        db,
        user_id=user.user_id,
        action="inventory.post_return_inbound",
        resource_type="inventory_balance",
        resource_id=f"{sku_id}@{warehouse_id}",
        detail=f"sellable={sellable_qty}, damaged={damaged_qty}, ref={ref_id}",
    )
    db.flush()
    return txns, balance, False


def _post_change(
    db: Session, *, user: UserContext, sku_id: str, warehouse_id: str, ref_type: str,
    ref_id: str, request_key: str, note: str, operation: str,
    on_hand: int = 0, reserved: int = 0, hold: int = 0, damaged: int = 0,
    destination: str | None = None, eta: date | None = None,
) -> tuple[InventoryTransaction, InventoryBalance, bool]:
    """原子校验各库存桶。qty_delta 只记录现存变化，分桶变化写入审计。"""
    user.require_warehouse_access(warehouse_id)
    if not request_key.strip() or len(request_key) > 80:
        raise ValueError("request_key 不能为空或超过 80 个字符")
    changes = dict(on_hand=on_hand, reserved=reserved, inspection_hold=hold, damaged=damaged)
    if any(type(q) is not int for q in changes.values()) or not any(changes.values()):
        raise ValueError("数量必须为整数且变动不可为零")
    if destination and destination == warehouse_id:
        raise ValueError("发出仓与目的仓不能相同")
    detail = json.dumps(dict(operation=operation, sku_id=sku_id, warehouse_id=warehouse_id,
                             ref_type=ref_type, ref_id=ref_id, destination=destination,
                             eta=eta, **changes), default=str, ensure_ascii=False)
    fingerprint = hashlib.sha256(detail.encode()).hexdigest()
    existing = _find_existing_txn(db, request_key)
    if existing:
        if existing.request_fingerprint != fingerprint:
            raise ValueError("request_key 已被其他库存操作或参数使用")
        return existing, _get_or_create_balance(db, sku_id, warehouse_id), True

    if not db.get(SKU, sku_id) or not db.get(Warehouse, warehouse_id):
        raise ValueError("SKU 或仓库不存在")
    if destination and not db.get(Warehouse, destination):
        raise ValueError("目的仓不存在")
    balance = _get_or_create_balance(db, sku_id, warehouse_id)
    inv = InventoryBalance
    values = {key: getattr(inv, key) + value for key, value in changes.items() if value}
    if operation == "receive_fba_transfer":
        values["inbound"] = case((inv.inbound >= on_hand, inv.inbound - on_hand), else_=0)
        values["inbound_eta"] = case((inv.inbound <= on_hand, None), else_=inv.inbound_eta)

    # 把可用量、锁定量和待检量检查放入同一条 UPDATE，避免并发超占。
    result = db.execute(update(inv).where(
        inv.id == balance.id, inv.reserved + reserved >= 0, inv.damaged + damaged >= 0,
        inv.inspection_hold + hold >= 0,
        inv.on_hand + on_hand >= inv.reserved + reserved + inv.damaged + damaged + inv.inspection_hold + hold,
    ).values(**values, updated_at=utcnow()).execution_options(synchronize_session=False))
    if not result.rowcount:
        raise ValueError("可用库存不足，或锁定、待检数量不足")
    db.refresh(balance)
    if destination:
        # 国内仓发运只验证发出仓权限，不向发货人返回目的仓余额。
        target = _get_or_create_balance(db, sku_id, destination)
        inbound = {"inbound": inv.inbound - on_hand, "updated_at": utcnow()}
        if eta:
            inbound["inbound_eta"] = eta
        db.execute(update(inv).where(inv.id == target.id).values(**inbound))
        db.refresh(target)

    txn = InventoryTransaction(
        id=f"itxn-{uuid.uuid4().hex}", txn_no=f"ITXN-{uuid.uuid4().hex[:16].upper()}",
        sku_id=sku_id, warehouse_id=warehouse_id, txn_type=operation, qty_delta=on_hand,
        ref_type=ref_type, ref_id=ref_id, request_key=request_key, request_fingerprint=fingerprint,
        operator_id=user.user_id, note=note or operation,
    )
    db.add(txn)
    write_audit_log(db, user_id=user.user_id, action=f"inventory.{operation}",
                    resource_type="inventory_transaction", resource_id=txn.txn_no, detail=detail)
    db.flush()
    return txn, balance, False


def _positive(qty: int):
    if type(qty) is not int or qty <= 0:
        raise ValueError("数量必须为正整数")


def reserve_stock(db: Session, *, user: UserContext, sku_id: str, warehouse_id: str, qty: int,
                  ref_type: str, ref_id: str, request_key: str, note: str = ""):
    _positive(qty)
    return _post_change(db, user=user, sku_id=sku_id, warehouse_id=warehouse_id, reserved=qty,
                        operation="reserve_stock", ref_type=ref_type, ref_id=ref_id,
                        request_key=request_key, note=note)


def release_reserved_stock(db: Session, *, user: UserContext, sku_id: str, warehouse_id: str, qty: int,
                           ref_type: str, ref_id: str, request_key: str, note: str = ""):
    _positive(qty)
    return _post_change(db, user=user, sku_id=sku_id, warehouse_id=warehouse_id, reserved=-qty,
                        operation="release_reserved_stock", ref_type=ref_type, ref_id=ref_id,
                        request_key=request_key, note=note)


def ship_fba_transfer(db: Session, *, user: UserContext, sku_id: str, from_warehouse_id: str,
                      to_warehouse_id: str, qty: int, ref_id: str, request_key: str,
                      eta: date | None = None, note: str = ""):
    _positive(qty)
    if not to_warehouse_id:
        raise ValueError("必须指定目的仓")
    return _post_change(db, user=user, sku_id=sku_id, warehouse_id=from_warehouse_id,
                        destination=to_warehouse_id, eta=eta, on_hand=-qty, reserved=-qty,
                        operation="ship_fba_transfer", ref_type="fba_transfer", ref_id=ref_id,
                        request_key=request_key, note=note)


def receive_fba_transfer(db: Session, *, user: UserContext, sku_id: str, to_warehouse_id: str,
                         qty: int, ref_id: str, request_key: str, note: str = ""):
    _positive(qty)
    return _post_change(db, user=user, sku_id=sku_id, warehouse_id=to_warehouse_id, on_hand=qty,
                        operation="receive_fba_transfer", ref_type="fba_transfer", ref_id=ref_id,
                        request_key=request_key, note=note)


def release_inspection_hold(db: Session, *, user: UserContext, sku_id: str, warehouse_id: str,
                            to_sellable_qty: int, to_damaged_qty: int, ref_type: str,
                            ref_id: str, request_key: str, note: str = ""):
    if any(type(q) is not int or q < 0 for q in (to_sellable_qty, to_damaged_qty)):
        raise ValueError("复检数量必须是非负整数")
    return _post_change(db, user=user, sku_id=sku_id, warehouse_id=warehouse_id,
                        hold=-(to_sellable_qty + to_damaged_qty), damaged=to_damaged_qty,
                        operation="release_inspection_hold", ref_type=ref_type, ref_id=ref_id,
                        request_key=request_key, note=note)


def post_stocktake_adjustment(db: Session, *, user: UserContext, sku_id: str, warehouse_id: str,
                              variance_qty: int, ref_id: str, request_key: str, note: str = ""):
    return _post_change(db, user=user, sku_id=sku_id, warehouse_id=warehouse_id, on_hand=variance_qty,
                        operation="post_stocktake_adjustment", ref_type="stocktake", ref_id=ref_id,
                        request_key=request_key, note=note)
