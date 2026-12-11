from __future__ import annotations

"""
【成员 C 核心契约】统一库存事务服务。
全系统唯一允许变更 inventory_balances 的入口：
- post_inbound: 组长采购收货入库调用
- post_outbound: 成员 B 销售订单发货调用
- post_return_inbound: 成员 D 退货质检入库调用（次品绝不进入可用库存）
所有操作强制校验 request_key 幂等与仓库数据权限，并写入 inventory_transactions 与 audit_logs。
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import write_audit_log
from app.core.security import UserContext
from app.models.entities import InventoryBalance, InventoryTransaction


def _get_or_create_balance(db: Session, sku_id: str, warehouse_id: str) -> InventoryBalance:
    stmt = select(InventoryBalance).where(
        InventoryBalance.sku_id == sku_id,
        InventoryBalance.warehouse_id == warehouse_id,
    )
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
    if balance.inbound >= qty:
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
    if total <= 0:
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
