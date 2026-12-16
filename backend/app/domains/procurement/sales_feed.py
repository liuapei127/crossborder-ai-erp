"""Amazon All Orders TSV -> immutable shipped history. Never dispatch or post inventory."""
import csv
from datetime import date, datetime
from collections import defaultdict
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
from uuid import uuid4

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.audit import write_audit_log
from app.models.entities import Listing, SalesOrder, SalesOrderItem, SKU, Store
from . import service
from .guards import PlanConflict

MAX_SIZE = 8 * 1024 * 1024
COLUMNS = {"amazon-order-id", "purchase-date", "order-status", "fulfillment-channel",
           "sku", "quantity", "currency", "item-price"}
CHANNELS = {"amazon": "fba", "merchant": "fbm", "afn": "fba", "mfn": "fbm"}
SITES = {"US": "amazon.com", "UK": "amazon.co.uk", "DE": "amazon.de"}


class Report(BaseModel):
    store_id: str = Field(min_length=1, max_length=40)
    tsv: str = Field(min_length=1, max_length=MAX_SIZE)
    confirm: bool = False
    coverage_start: date | None = None
    coverage_end: date | None = None


def require_admin(user):
    user.require_roles(["admin"])
    user.require_module_access("procurement")
    user.require_action("ops")
    if not user.explicit_identity:
        raise PermissionError("请使用明确的管理员身份")


def parse(tsv, store, mapping):
    if len(tsv.encode("utf8")) > MAX_SIZE:
        raise ValueError("报表不能超过 8 MiB")
    reader = csv.DictReader(io.StringIO(tsv.lstrip("\ufeff"), newline=""), delimiter="\t", strict=True)
    fields = reader.fieldnames or []
    if not COLUMNS.issubset(fields) or len(fields) != len(set(fields)):
        raise ValueError("需要 Amazon 全部订单报告，UTF-8 编码，制表符分隔，请核对表头")
    orders, seen, skipped = {}, set(), 0
    for raw in reader:
        n = reader.line_num
        if None in raw or None in raw.values():
            raise ValueError(f"第 {n} 行列数异常")
        row = {k: v.strip() for k, v in raw.items()}
        if (row["order-status"].lower() != "shipped"
                or row.get("item-status", "").lower() not in ("", "shipped")):
            skipped += 1
            continue
        site = row.get("sales-channel", "").lower()
        if row["currency"] != store.currency or (site and site != SITES.get(store.marketplace)):
            raise ValueError(f"第 {n} 行站点或币种不匹配")
        code = row["sku"]
        if not mapping.get(code):
            raise ValueError(f"第 {n} 行 MSKU 未唯一关联有效商品，请先处理店铺映射")
        key = row["amazon-order-id"]
        item_key = row.get("order-item-id") or code
        if not key or len(key) > 80 or (key, item_key) in seen:
            raise ValueError(f"第 {n} 行订单号异常或重复明细")
        seen.add((key, item_key))
        try:
            day = datetime.fromisoformat(row["purchase-date"]).date()
            channel = CHANNELS[row["fulfillment-channel"].lower()]
            qty, amount = int(row["quantity"]), Decimal(row["item-price"])
            if (day > service.decision_day() or not 1 <= qty <= 1000000 or not amount.is_finite()
                    or not 0 < amount < 10**10 or amount != amount.quantize(Decimal(".01"))):
                raise ValueError
        except (KeyError, ValueError, InvalidOperation, OverflowError):
            raise ValueError(f"第 {n} 行下单日期、履约渠道、数量或货款异常") from None
        target = orders.setdefault(key, (day, channel, []))
        if target[:2] != (day, channel):
            raise ValueError(f"第 {n} 行与同单日期或渠道不一致")
        # Split the remainder into a second line to preserve the exact order amount.
        cents, remainder = divmod(int(amount * 100), qty)
        if not cents:
            raise ValueError(f"第 {n} 行单件金额不足一分")
        for count, price in ((qty - remainder, cents), (remainder, cents + 1)):
            if count:
                target[2].append((mapping[code], count, Decimal(price) / 100))
    return orders, skipped


def totals(lines):
    values = defaultdict(lambda: (0, Decimal(0)))
    for sku, qty, price in lines:
        units, amount = values[sku]
        values[sku] = (units + qty, amount + qty * price)
    return dict(values)


def ingest(db, user, report, source="upload"):
    require_admin(user)
    user.require_store_access(report.store_id)
    store = db.get(Store, report.store_id, with_for_update=report.confirm)
    if not store or store.status != "active":
        raise ValueError("请选择有效店铺")
    mapping = {}
    for code, sku_id in db.execute(select(Listing.msku, SKU.id).join(SKU, Listing.sku_id == SKU.id)
            .where(Listing.store_id == store.id, Listing.listing_status == "active", SKU.status == "active")):
        mapping[code] = sku_id if mapping.get(code, sku_id) == sku_id else None
    try:
        orders, skipped = parse(report.tsv, store, mapping)
    except (csv.Error, UnicodeError):
        raise ValueError("无法解析报表，请检查制表符和引号") from None
    start, end = report.coverage_start, report.coverage_end
    if start or end:
        if not start or not end or not (start <= end < service.decision_day()) or (end-start).days >= 90:
            raise ValueError("完整报告须同时指定起止日期，最多 90 个已结束的自然日")
        if source == "upload" and any(not start <= day <= end for day, _, _ in orders.values()):
            raise ValueError("报告订单日期超出声明的完整期间")
    keys = list(orders)
    existing = {}
    for offset in range(0, len(keys), 500):
        existing.update((order.platform_order_no, order) for order in db.scalars(select(SalesOrder).where(
            SalesOrder.store_id == store.id, SalesOrder.platform_order_no.in_(keys[offset:offset+500]))))
    units, added = 0, 0
    for key, (day, channel, rows) in orders.items():
        if key in existing:
            prior = existing[key]
            if (prior.order_date != day or prior.fulfillment_channel != channel or prior.currency != store.currency
                    or prior.status not in ("shipped", "delivered")
                    or totals(rows) != totals((i.sku_id, i.shipped_qty, i.unit_price) for i in prior.items)):
                raise PlanConflict(f"订单 {key} 与已有日期、状态、渠道或明细不一致，请先核对原单")
            continue
        added += 1
        units += sum(q for _, q, _ in rows)
        if report.confirm:
            db.add(SalesOrder(id="so-" + uuid4().hex, order_no="AMZ-" + uuid4().hex,
                store_id=store.id, platform_order_no=key, currency=store.currency, order_date=day,
                status="shipped", review_status="pending_verify", fulfillment_channel=channel,
                items=[SalesOrderItem(id="soi-" + uuid4().hex, sku_id=sku, ordered_qty=q,
                        shipped_qty=q, unit_price=price) for sku, q, price in rows]))
    summary = dict(added=added, units=units, duplicates=len(existing), skipped=skipped,
                   through=max((d.isoformat() for d, _, _ in orders.values()), default=None), source=source)
    if start:
        summary.update(coverage_start=start.isoformat(), coverage_end=end.isoformat())
    if report.confirm:
        fingerprint = hashlib.sha256(json.dumps([store.id, report.tsv, str(start), str(end)]).encode()).hexdigest()
        audit_id = "feed-" + fingerprint[:32]
        from app.models.entities import AuditLog
        if db.get(AuditLog, audit_id):
            return dict(demo=True, confirmed=True, **summary)
        event = write_audit_log(db, user_id=user.user_id, action="procurement.sales_import", resource_type="store",
                        resource_id=store.id, detail=json.dumps(summary))
        event.id = audit_id
        try:
            db.flush()
        except IntegrityError:
            raise PlanConflict("订单已变更，请重新预览后导入") from None
    return dict(demo=True, confirmed=report.confirm, **summary)
