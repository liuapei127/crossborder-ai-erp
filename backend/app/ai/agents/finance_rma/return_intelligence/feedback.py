from collections import Counter
from datetime import date, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select

from app.core.security import UserContext
from app.domains.finance_rma.service import DEMO_DATE, visible
from app.models.entities import CustomerTicket, Listing, ProductReview, ReturnOrder, SalesOrder, SalesOrderItem, SKU
from .semantics import excerpt

SOURCES = {"return": ReturnOrder, "ticket": CustomerTicket, "review": ProductReview}
ENUM = ["size_mismatch", "quality_defect", "packaging_damaged", "not_as_described", "buyer_remorse", "unclassified"]


class Scope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    sku_code: str | None = Field(None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    store_id: str | None = Field(None, min_length=1, max_length=40, pattern=r"^[A-Za-z0-9._-]+$")
    source: Literal["all", "return", "review", "ticket"] = "all"
    as_of: date | None = Field(None, ge=date(2001, 1, 1), le=date(2099, 12, 31))
    days: int = Field(7, ge=1, le=90, strict=True)
    mode: Literal["auto", "rules"] = "auto"


def parse(params):
    try:
        return Scope.model_validate(params)
    except ValidationError:
        raise ValueError("请核对售后筛选字段、来源、日期与每期天数（1–90）") from None


class Feedback(BaseModel):
    eid: str
    source: Literal["return", "review", "ticket"]
    number: str
    store: str
    sku: str | None
    day: date
    reported_at: datetime = Field(exclude=True)
    text: str
    order: str | None = None
    reason: str | None = None
    rating: int | None = None
    requested: int | None = None
    damaged: int | None = None
    status: str
    subject: str = ""

    @property
    def key(self):
        return (self.store, self.order, self.sku)


def collect(db, user: UserContext, scope: Scope, legacy=False):
    user.require_module_access("rma")
    if scope.store_id:
        user.require_store_access(scope.store_id)
    if user.role != "admin" and not user.allowed_store_ids:
        raise PermissionError("未授权售后店铺")
    sku = scope.sku_code.upper() if scope.sku_code else None
    if sku and user.role != "admin" and "*" not in user.allowed_store_ids:
        allowed = visible(select(Listing.id).join(SKU).where(SKU.sku_code == sku), Listing, user)
        if scope.store_id:
            allowed = allowed.where(Listing.store_id == scope.store_id)
        if db.scalar(allowed.limit(1)) is None:
            raise PermissionError("该 SKU 不在授权店铺范围")
    queries = {}
    for src, model in SOURCES.items():
        if scope.source not in ("all", src):
            continue
        timestamp = model.requested_at if src == "return" else model.created_at
        code = model.sku_code if src == "ticket" else SKU.sku_code
        stmt = visible(select(model, code), model, user)
        if src != "ticket":
            stmt = stmt.join(SKU, SKU.id == model.sku_id)
        if scope.store_id:
            stmt = stmt.where(model.store_id == scope.store_id)
        if sku:
            stmt = stmt.where(code == sku)
        if src == "return" and user.role != "admin" and "*" not in user.allowed_warehouse_ids:
            if not user.allowed_warehouse_ids and scope.source == "return":
                raise PermissionError("未授权退货仓库")
            stmt = stmt.where(ReturnOrder.warehouse_id.in_(user.allowed_warehouse_ids))
        queries[src] = (stmt, timestamp, model)
    end = scope.as_of
    if not end:
        dates = [db.scalar(stmt.with_only_columns(func.max(ts), maintain_column_froms=True))
                 for stmt, ts, _ in queries.values()]
        end = max([DEMO_DATE] + [d.date() for d in dates if d])
    start = end - timedelta(days=scope.days - 1)
    rows = []
    links = {}
    for src, (stmt, ts, model) in queries.items():
        if not legacy:
            stmt = stmt.where(ts >= start - timedelta(days=scope.days), ts < end + timedelta(days=1)).limit(37)
        for row, code in db.execute(stmt.order_by(ts.desc(), model.id)):
            if not legacy and len(rows) >= 36:
                raise ValueError("两期合计超过 36 条，请缩短日期或按店铺、SKU、来源分组核对")
            data = dict(eid=f"E{len(rows)+1}", store=row.store_id, sku=code, source=src,
                        day=getattr(row, ts.key).date(), reported_at=getattr(row, ts.key), status=row.status)
            if src == "return":
                balanced = (row.received_qty > 0 and row.status in {"received", "closed"}
                            and min(row.qc_sellable_qty, row.qc_damaged_qty, row.hold_qty or 0) >= 0
                            and row.received_qty <= row.requested_qty
                            and row.qc_sellable_qty + row.qc_damaged_qty + (row.hold_qty or 0) == row.received_qty)
                data.update(number=row.return_no, text=excerpt(row.customer_comment),
                            reason=row.reason_category if row.reason_category in ENUM else "unclassified",
                            requested=row.requested_qty,
                            damaged=row.qc_damaged_qty if balanced and row.received_qty > (row.hold_qty or 0) else None)
            elif src == "review":
                data.update(number=row.review_no, text=excerpt(row.content), rating=row.rating,
                            reason=row.topic if row.topic in ENUM else "unclassified")
            else:
                data.update(number=row.ticket_no, text=excerpt(row.customer_message), subject=excerpt(row.subject))
            item = Feedback(**data)
            if getattr(row, "order_id", None) and code:
                links[item.eid] = row.order_id
            rows.append(item)
    if links:
        # A document number in prose or a similar message is never a linkage key.
        stmt = select(SalesOrder.id, SalesOrder.store_id, SKU.sku_code, SalesOrder.order_no).join(
            SalesOrderItem, SalesOrderItem.order_id == SalesOrder.id).join(SKU, SKU.id == SalesOrderItem.sku_id)
        checked = {(oid, sid, code): no for oid, sid, code, no in db.execute(
            visible(stmt, SalesOrder, user).where(SalesOrder.id.in_(set(links.values()))))}
        for row in rows:
            row.order = checked.get((links.get(row.eid), row.store, row.sku))
    return rows, start, end


def legacy_result(rows):
    samples = [dict(return_no=r.number, sku_code=r.sku, qty=r.requested,
                    qc_damaged_qty=r.damaged, reason_category=r.reason, comment=r.text)
               for r in rows if r.source == "return"]
    return dict(samples=samples, sample_count=len(samples), allowed_enum=ENUM,
                category_distribution=dict(Counter(x["reason_category"] for x in samples)),
                reviews=[dict(review_no=r.number, sku_code=r.sku, store_id=r.store, topic=r.reason,
                              rating=r.rating, content=r.text) for r in rows if r.source == "review"],
                tickets=[dict(ticket_no=r.number, sku_code=r.sku, store_id=r.store, subject=r.subject,
                              status=r.status, message=r.text) for r in rows if r.source == "ticket"])
