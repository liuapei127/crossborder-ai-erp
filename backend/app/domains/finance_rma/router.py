from __future__ import annotations

"""
【成员 D 业务域】财务分析与售后逆向：
- SKU 贡献利润核算（按币种隔离，显式标注公式与未计入费用项）
- ReturnOrder 退货单与 Refund 退款记录
"""

from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import UserContext, get_current_user
from app.models.entities import FinancialTransaction, Refund, ReturnOrder, SKU

router = APIRouter(prefix="/api/finance-rma", tags=["[D] 财务分析与售后逆向"])


def compute_profit_breakdown(
    db: Session,
    *,
    user: UserContext,
    days: int = 7,
    sku_code: str | None = None,
) -> dict:
    max_date = db.execute(select(func.max(FinancialTransaction.txn_date))).scalar() or date(2026, 12, 11)
    recent_start = max_date - timedelta(days=days - 1)
    prev_start = recent_start - timedelta(days=days)
    prev_end = recent_start - timedelta(days=1)

    skus = {k.id: k for k in db.execute(select(SKU)).scalars().all()}
    target_sku_id = None
    if sku_code:
        matched = next((k for k in skus.values() if k.sku_code == sku_code), None)
        if not matched:
            raise ValueError(f"未找到 SKU: {sku_code}")
        target_sku_id = matched.id

    def _agg(start_d: date, end_d: date) -> dict[tuple[str, str, str], dict[str, float]]:
        stmt = (
            select(
                FinancialTransaction.store_id,
                FinancialTransaction.sku_id,
                FinancialTransaction.currency,
                FinancialTransaction.txn_type,
                func.sum(FinancialTransaction.amount).label("amt"),
            )
            .where(FinancialTransaction.txn_date >= start_d, FinancialTransaction.txn_date <= end_d)
            .group_by(
                FinancialTransaction.store_id,
                FinancialTransaction.sku_id,
                FinancialTransaction.currency,
                FinancialTransaction.txn_type,
            )
        )
        if target_sku_id:
            stmt = stmt.where(FinancialTransaction.sku_id == target_sku_id)

        result: dict[tuple[str, str, str], dict[str, float]] = {}
        for row in db.execute(stmt).all():
            if not user.can_access_store(row.store_id):
                continue
            key = (row.store_id, row.sku_id, row.currency)
            bucket = result.setdefault(
                key,
                {"revenue": 0.0, "cogs": 0.0, "platform_fee": 0.0, "ad_spend": 0.0, "refund": 0.0},
            )
            bucket[row.txn_type] = round(float(row.amt or 0), 2)
        return result

    recent_map = _agg(recent_start, max_date)
    prev_map = _agg(prev_start, prev_end)

    items = []
    totals_by_currency: dict[str, dict[str, float]] = {}
    for key in sorted(set(recent_map.keys()) | set(prev_map.keys())):
        store_id, sku_id, currency = key
        cur = recent_map.get(key, {"revenue": 0.0, "cogs": 0.0, "platform_fee": 0.0, "ad_spend": 0.0, "refund": 0.0})
        prv = prev_map.get(key, {"revenue": 0.0, "cogs": 0.0, "platform_fee": 0.0, "ad_spend": 0.0, "refund": 0.0})
        cur_profit = round(cur["revenue"] - cur["cogs"] - cur["platform_fee"] - cur["ad_spend"] - cur["refund"], 2)
        prv_profit = round(prv["revenue"] - prv["cogs"] - prv["platform_fee"] - prv["ad_spend"] - prv["refund"], 2)
        margin_pct = round((cur_profit / cur["revenue"]) * 100, 2) if cur["revenue"] > 0 else 0.0

        sku_obj = skus.get(sku_id)
        items.append({
            "store_id": store_id,
            "sku_id": sku_id,
            "sku_code": sku_obj.sku_code if sku_obj else sku_id,
            "sku_title": sku_obj.title if sku_obj else sku_id,
            "currency": currency,
            "revenue": cur["revenue"],
            "cogs": cur["cogs"],
            "platform_fee": cur["platform_fee"],
            "ad_spend": cur["ad_spend"],
            "refund": cur["refund"],
            "contribution_profit": cur_profit,
            "contribution_margin_pct": margin_pct,
            "prev_contribution_profit": prv_profit,
            "profit_delta": round(cur_profit - prv_profit, 2),
            "ad_spend_delta": round(cur["ad_spend"] - prv["ad_spend"], 2),
            "refund_delta": round(cur["refund"] - prv["refund"], 2),
            "revenue_delta": round(cur["revenue"] - prv["revenue"], 2),
        })

        ct = totals_by_currency.setdefault(
            currency,
            {"revenue": 0.0, "cogs": 0.0, "platform_fee": 0.0, "ad_spend": 0.0, "refund": 0.0, "contribution_profit": 0.0},
        )
        for k in ("revenue", "cogs", "platform_fee", "ad_spend", "refund"):
            ct[k] = round(ct[k] + cur[k], 2)
        ct["contribution_profit"] = round(ct["contribution_profit"] + cur_profit, 2)

    return {
        "demo": True,
        "recent_range": f"{recent_start.isoformat()} ~ {max_date.isoformat()}",
        "prev_range": f"{prev_start.isoformat()} ~ {prev_end.isoformat()}",
        "formula": "贡献利润 = 销售净收入 - COGS - 平台费用 - 广告费用 - 退款",
        "excluded_items": ["头程物流费", "FBA 长期仓储费", "公司管理与人工费", "税费与汇兑损益"],
        "notice": "贡献利润不等于最终净利润；不同币种（如 USD 与 GBP）严格分币种汇总，不可直接相加。",
        "totals_by_currency": totals_by_currency,
        "items": items,
    }


@router.get("/profit")
def api_profit_breakdown(
    days: int = Query(default=7, ge=1, le=30),
    sku_code: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
):
    try:
        return compute_profit_breakdown(db, user=user, days=days, sku_code=sku_code)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/returns")
def list_returns(
    sku_code: str | None = Query(default=None),
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
):
    skus = {k.id: k.sku_code for k in db.execute(select(SKU)).scalars().all()}
    rows = db.execute(select(ReturnOrder).order_by(desc(ReturnOrder.requested_at))).scalars().all()
    items = []
    for r in rows:
        if not user.can_access_store(r.store_id):
            continue
        code = skus.get(r.sku_id, r.sku_id)
        if sku_code and code != sku_code:
            continue
        items.append({
            "id": r.id,
            "return_no": r.return_no,
            "order_id": r.order_id,
            "store_id": r.store_id,
            "sku_id": r.sku_id,
            "sku_code": code,
            "requested_qty": r.requested_qty,
            "received_qty": r.received_qty,
            "qc_sellable_qty": r.qc_sellable_qty,
            "qc_damaged_qty": r.qc_damaged_qty,
            "reason_category": r.reason_category,
            "customer_comment": r.customer_comment,
            "status": r.status,
            "requested_at": r.requested_at.isoformat(),
        })
    return {"demo": True, "items": items}


@router.get("/refunds")
def list_refunds(db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    skus = {k.id: k.sku_code for k in db.execute(select(SKU)).scalars().all()}
    rows = db.execute(select(Refund).order_by(desc(Refund.created_at))).scalars().all()
    return {
        "demo": True,
        "items": [
            {
                "id": r.id,
                "refund_no": r.refund_no,
                "order_id": r.order_id,
                "return_id": r.return_id,
                "sku_code": skus.get(r.sku_id, r.sku_id),
                "store_id": r.store_id,
                "amount": float(r.amount),
                "currency": r.currency,
                "status": r.status,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
            if user.can_access_store(r.store_id)
        ],
    }
