from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    DateTime as _BaseDateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.mysql import DATETIME as _MySQLDateTime
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


def DateTime(timezone: bool = False):
    return _BaseDateTime(timezone=timezone).with_variant(_MySQLDateTime(fsp=6), "mysql")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ============================================================
# 0. 系统治理：用户、角色、数据权限、审计日志
# ============================================================
class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    password: Mapped[str] = mapped_column(String(128), default="123456")
    job_title: Mapped[str] = mapped_column(String(64), default="")
    home_module: Mapped[str] = mapped_column(String(32), default="dashboard")
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(64))
    role: Mapped[str] = mapped_column(String(32))
    allowed_store_ids: Mapped[str] = mapped_column(String(255), default="*")
    allowed_warehouse_ids: Mapped[str] = mapped_column(String(255), default="*")
    status: Mapped[str] = mapped_column(String(20), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(40), index=True)
    action: Mapped[str] = mapped_column(String(80), index=True)
    resource_type: Mapped[str] = mapped_column(String(64))
    resource_id: Mapped[str] = mapped_column(String(64))
    result: Mapped[str] = mapped_column(String(32), default="success")
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    trace_id: Mapped[str] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ============================================================
# 1. 商品中心与多平台 Listing
# ============================================================
class Product(Base):
    __tablename__ = "products"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(80))
    brand: Mapped[str] = mapped_column(String(80), default="DemoBrand")
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    skus: Mapped[list["SKU"]] = relationship(back_populates="product")


class SKU(Base):
    __tablename__ = "skus"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    us_compliance: Mapped[str | None] = mapped_column(String(128))
    uk_compliance: Mapped[str | None] = mapped_column(String(128))
    eu_compliance: Mapped[str | None] = mapped_column(String(128))
    specs_json: Mapped[str | None] = mapped_column(Text)
    hs_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    declared_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    declared_value: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    origin_country: Mapped[str | None] = mapped_column(String(32), nullable=True)
    carton_qty: Mapped[int | None] = mapped_column(Integer, nullable=True)
    carton_length_cm: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    carton_width_cm: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    carton_height_cm: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    carton_weight_kg: Mapped[Decimal | None] = mapped_column(Numeric(8, 3), nullable=True)
    sku_code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    product_id: Mapped[str] = mapped_column(ForeignKey("products.id"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    unit_cost: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    sale_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    safety_stock: Mapped[int] = mapped_column(Integer, default=30)
    moq: Mapped[int] = mapped_column(Integer, default=50)
    default_supplier_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    attributes_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    product: Mapped["Product"] = relationship(back_populates="skus")


class Platform(Base):
    __tablename__ = "platforms"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(64))


class Store(Base):
    __tablename__ = "stores"
    __table_args__ = (UniqueConstraint("platform_id", "store_code", name="uq_platform_store_code"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    platform_id: Mapped[str] = mapped_column(ForeignKey("platforms.id"))
    store_code: Mapped[str] = mapped_column(String(64), index=True)
    store_name: Mapped[str] = mapped_column(String(120))
    marketplace: Mapped[str] = mapped_column(String(16))  # US | UK | DE
    currency: Mapped[str] = mapped_column(String(8))  # USD | GBP | EUR
    auth_status: Mapped[str] = mapped_column(String(32), default="demo_simulated")
    status: Mapped[str] = mapped_column(String(20), default="active")


class Listing(Base):
    __tablename__ = "listings"
    __table_args__ = (UniqueConstraint("store_id", "msku", name="uq_store_msku"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    keywords: Mapped[str | None] = mapped_column(Text)
    version_label: Mapped[str | None] = mapped_column(String(24), default="v1.0")
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    store_id: Mapped[str] = mapped_column(ForeignKey("stores.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    asin: Mapped[str] = mapped_column(String(32), index=True)
    msku: Mapped[str] = mapped_column(String(64))
    fnsku: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(300))
    bullet_points: Mapped[str | None] = mapped_column(Text, nullable=True)
    listing_status: Mapped[str] = mapped_column(String(24), default="active")


# ============================================================
# 2. 采购供应链全闭环
# ============================================================
class Supplier(Base):
    __tablename__ = "suppliers"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(150))
    contact_name: Mapped[str] = mapped_column(String(80), default="演示联系人")
    lead_time_days: Mapped[int] = mapped_column(Integer, default=14)
    on_time_rate: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("0.92"))
    qc_pass_rate: Mapped[Decimal] = mapped_column(Numeric(5, 2), default=Decimal("0.97"))
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    status: Mapped[str] = mapped_column(String(20), default="active")


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    po_no: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    supplier_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"), index=True)
    warehouse_id: Mapped[str] = mapped_column(ForeignKey("warehouses.id"), index=True)
    order_date: Mapped[date] = mapped_column(Date)
    expected_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    status: Mapped[str] = mapped_column(String(32), default="draft")
    # draft | submitted | approved | rejected | partially_received | received | closed | cancelled
    source_draft_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    source_recommendation_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    approved_by: Mapped[str | None] = mapped_column(String(40), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(40), default="u-admin")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    items: Mapped[list["PurchaseOrderItem"]] = relationship(back_populates="purchase_order", cascade="all, delete-orphan")


class PurchaseOrderItem(Base):
    __tablename__ = "purchase_order_items"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    po_id: Mapped[str] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    ordered_qty: Mapped[int] = mapped_column(Integer)
    received_qty: Mapped[int] = mapped_column(Integer, default=0)
    unit_cost: Mapped[Decimal] = mapped_column(Numeric(12, 2))

    purchase_order: Mapped["PurchaseOrder"] = relationship(back_populates="items")


class PurchaseReceipt(Base):
    __tablename__ = "purchase_receipts"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    receipt_no: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    po_id: Mapped[str] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    warehouse_id: Mapped[str] = mapped_column(ForeignKey("warehouses.id"), index=True)
    request_key: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    status: Mapped[str] = mapped_column(String(24), default="posted")
    received_by: Mapped[str] = mapped_column(String(40))
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PurchaseReceiptItem(Base):
    __tablename__ = "purchase_receipt_items"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    receipt_id: Mapped[str] = mapped_column(ForeignKey("purchase_receipts.id"), index=True)
    po_item_id: Mapped[str] = mapped_column(ForeignKey("purchase_order_items.id"))
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"))
    received_qty: Mapped[int] = mapped_column(Integer)
    qc_status: Mapped[str] = mapped_column(String(24), default="passed")  # passed | damaged | hold
    passed_qty: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    damaged_qty: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    hold_qty: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    inventory_txn_nos: Mapped[str | None] = mapped_column(Text, nullable=True)


class ReplenishmentRecommendation(Base):
    __tablename__ = "replenishment_recommendations"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    rec_no: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    target_warehouse_id: Mapped[str | None] = mapped_column(ForeignKey("warehouses.id"), nullable=True)
    supplier_id: Mapped[str | None] = mapped_column(ForeignKey("suppliers.id"), nullable=True)
    priority: Mapped[str] = mapped_column(String(8))
    risk_level: Mapped[str] = mapped_column(String(16))
    sales_window_days: Mapped[int] = mapped_column(Integer, default=7)
    target_cover_days: Mapped[int] = mapped_column(Integer, default=30)
    transit_days: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    daily_sales: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    available_qty: Mapped[int] = mapped_column(Integer)
    effective_inbound_qty: Mapped[int] = mapped_column(Integer)
    open_po_qty: Mapped[int] = mapped_column(Integer, default=0)
    net_shortage: Mapped[int] = mapped_column(Integer)
    recommended_qty: Mapped[int] = mapped_column(Integer)
    estimated_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(8))
    formula_text: Mapped[str] = mapped_column(Text)
    snapshot_json: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), default="open")
    linked_draft_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    linked_po_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    dismiss_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_by: Mapped[str] = mapped_column(String(40), default="u-admin")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


# ============================================================
# 3. 库存仓储与物流履约
# ============================================================
class Warehouse(Base):
    __tablename__ = "warehouses"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    warehouse_type: Mapped[str] = mapped_column(String(24))  # local_cn | fba_us | fba_uk | 3pl
    status: Mapped[str] = mapped_column(String(20), default="active")


class InventoryBalance(Base):
    __tablename__ = "inventory_balances"
    __table_args__ = (UniqueConstraint("sku_id", "warehouse_id", name="uq_sku_warehouse"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    warehouse_id: Mapped[str] = mapped_column(ForeignKey("warehouses.id"), index=True)
    on_hand: Mapped[int] = mapped_column(Integer, default=0)
    reserved: Mapped[int] = mapped_column(Integer, default=0)
    inspection_hold: Mapped[int] = mapped_column(Integer, default=0)
    inbound: Mapped[int] = mapped_column(Integer, default=0)
    damaged: Mapped[int] = mapped_column(Integer, default=0)
    avg_age_days: Mapped[int] = mapped_column(Integer, default=15)
    inbound_eta: Mapped[date | None] = mapped_column(Date, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    @property
    def available(self) -> int:
        # Global canonical formula: available = on_hand - reserved - damaged - inspection_hold
        return max(0, self.on_hand - self.reserved - self.damaged - self.inspection_hold)


class InventoryTransaction(Base):
    __tablename__ = "inventory_transactions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    txn_no: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    warehouse_id: Mapped[str] = mapped_column(ForeignKey("warehouses.id"), index=True)
    txn_type: Mapped[str] = mapped_column(String(32))
    # purchase_inbound | sales_outbound | return_sellable_inbound | return_damaged_inbound | adjustment | fba_transit
    qty_delta: Mapped[int] = mapped_column(Integer)
    ref_type: Mapped[str] = mapped_column(String(32))
    ref_id: Mapped[str] = mapped_column(String(64))
    request_key: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    request_fingerprint: Mapped[str | None] = mapped_column(String(64))
    operator_id: Mapped[str] = mapped_column(String(40))
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Shipment(Base):
    __tablename__ = "shipments"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    shipment_no: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    shipment_type: Mapped[str] = mapped_column(String(24), default="sales_fulfillment")  # sales_fulfillment | fba_inbound
    order_id: Mapped[str | None] = mapped_column(ForeignKey("sales_orders.id"), nullable=True, index=True)
    warehouse_id: Mapped[str] = mapped_column(ForeignKey("warehouses.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    qty: Mapped[int] = mapped_column(Integer)
    carrier: Mapped[str] = mapped_column(String(64), default="UPS-Demo")
    tracking_no: Mapped[str] = mapped_column(String(80))
    planned_eta: Mapped[date | None] = mapped_column(Date, nullable=True)
    estimated_eta: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="shipped")  # draft | ready | shipped | delayed | delivered
    request_key: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ============================================================
# 4. 销售订单与广告投放
# ============================================================
class SalesOrder(Base):
    __tablename__ = "sales_orders"
    __table_args__ = (UniqueConstraint("store_id", "platform_order_no", name="uq_store_platform_order"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    review_status: Mapped[str | None] = mapped_column(String(24), default="reviewed")
    frozen_reason: Mapped[str | None] = mapped_column(String(255))
    previous_status: Mapped[str | None] = mapped_column(String(32))
    msku_raw: Mapped[str | None] = mapped_column(String(100))
    order_no: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    platform_order_no: Mapped[str] = mapped_column(String(80), index=True)
    store_id: Mapped[str] = mapped_column(ForeignKey("stores.id"), index=True)
    order_date: Mapped[date] = mapped_column(Date, index=True)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    status: Mapped[str] = mapped_column(String(32), default="paid")
    # unpaid | paid | partially_shipped | shipped | delivered | cancelled | mapping_exception
    fulfillment_channel: Mapped[str] = mapped_column(String(24), default="fba")  # fba | fbm
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    items: Mapped[list["SalesOrderItem"]] = relationship(back_populates="sales_order", cascade="all, delete-orphan")


class SalesOrderItem(Base):
    __tablename__ = "sales_order_items"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("sales_orders.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    ordered_qty: Mapped[int] = mapped_column(Integer)
    shipped_qty: Mapped[int] = mapped_column(Integer, default=0)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))

    sales_order: Mapped["SalesOrder"] = relationship(back_populates="items")


class AdCampaign(Base):
    __tablename__ = "ad_campaigns"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    ad_type: Mapped[str | None] = mapped_column(String(16), default="SP")
    bidding_strategy: Mapped[str | None] = mapped_column(String(48), default="dynamic_down_only")
    dayparting_policy_id: Mapped[str | None] = mapped_column(String(40))
    store_id: Mapped[str] = mapped_column(ForeignKey("stores.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    campaign_name: Mapped[str] = mapped_column(String(160))
    daily_budget: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    status: Mapped[str] = mapped_column(String(20), default="enabled")


class AdDailyFact(Base):
    __tablename__ = "ad_daily_facts"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    store_id: Mapped[str] = mapped_column(ForeignKey("stores.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    campaign_id: Mapped[str] = mapped_column(ForeignKey("ad_campaigns.id"), index=True)
    fact_date: Mapped[date] = mapped_column(Date, index=True)
    spend: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    attributed_sales: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    clicks: Mapped[int] = mapped_column(Integer, default=0)
    orders: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    attribution_window: Mapped[str] = mapped_column(String(16), default="7d_click")


# ============================================================
# 5. 财务分析与售后逆向
# ============================================================
class FinancialTransaction(Base):
    __tablename__ = "financial_transactions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    txn_type: Mapped[str] = mapped_column(String(32), index=True)
    # revenue | cogs | platform_fee | ad_spend | refund
    store_id: Mapped[str] = mapped_column(ForeignKey("stores.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    ref_type: Mapped[str] = mapped_column(String(32))
    ref_id: Mapped[str] = mapped_column(String(64))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    txn_date: Mapped[date] = mapped_column(Date, index=True)


class ReturnOrder(Base):
    __tablename__ = "return_orders"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    warehouse_id: Mapped[str | None] = mapped_column(ForeignKey("warehouses.id"), default="wh-sz-cn")
    hold_qty: Mapped[int | None] = mapped_column(Integer, default=0)
    authorized_by: Mapped[str | None] = mapped_column(String(40))
    qc_by: Mapped[str | None] = mapped_column(String(40))
    return_no: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("sales_orders.id"), index=True)
    store_id: Mapped[str] = mapped_column(ForeignKey("stores.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    requested_qty: Mapped[int] = mapped_column(Integer)
    received_qty: Mapped[int] = mapped_column(Integer, default=0)
    qc_sellable_qty: Mapped[int] = mapped_column(Integer, default=0)
    qc_damaged_qty: Mapped[int] = mapped_column(Integer, default=0)
    reason_category: Mapped[str] = mapped_column(String(48), default="unclassified")
    # size_mismatch | quality_defect | packaging_damaged | not_as_described | buyer_remorse | unclassified
    customer_comment: Mapped[str] = mapped_column(Text)
    return_carrier: Mapped[str | None] = mapped_column(String(64), nullable=True)
    return_tracking_no: Mapped[str | None] = mapped_column(String(80), nullable=True)
    reject_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="requested")
    # requested | authorized | received | rejected | closed
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Refund(Base):
    __tablename__ = "refunds"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    refund_type: Mapped[str | None] = mapped_column(String(32), default="return_refund")
    approved_by: Mapped[str | None] = mapped_column(String(40))
    confirmed_by: Mapped[str | None] = mapped_column(String(40))
    reason: Mapped[str | None] = mapped_column(Text)
    refund_no: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("sales_orders.id"), index=True)
    return_id: Mapped[str | None] = mapped_column(ForeignKey("return_orders.id"), nullable=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    store_id: Mapped[str] = mapped_column(ForeignKey("stores.id"), index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    status: Mapped[str] = mapped_column(String(24), default="requested")
    # requested | approved | refunded
    request_key: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ============================================================
# 6. AI 引擎沉淀表：分析记录与草稿审批
# ============================================================
class AIAnalysis(Base):
    __tablename__ = "ai_analyses"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    trace_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[str] = mapped_column(String(40), index=True)
    scenario: Mapped[str] = mapped_column(String(64), index=True)
    input_json: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text)
    response_json: Mapped[str] = mapped_column(Text)
    model_name: Mapped[str] = mapped_column(String(64))
    prompt_version: Mapped[str] = mapped_column(String(32), default="v1.3")
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(24), default="success")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AIActionDraft(Base):
    __tablename__ = "ai_action_drafts"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    action_type: Mapped[str] = mapped_column(String(48), index=True)  # create_purchase_order | listing_update
    title: Mapped[str] = mapped_column(String(200))
    payload_json: Mapped[str] = mapped_column(Text)
    evidence_json: Mapped[str] = mapped_column(Text)
    graph_thread_id: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(24), default="pending_approval")
    # pending_approval | approved | rejected | expired | executed
    request_key: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    created_by: Mapped[str] = mapped_column(String(40))
    approved_by: Mapped[str | None] = mapped_column(String(40), nullable=True)
    executed_ref_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RolePermission(Base):
    __tablename__ = "role_permissions"

    role: Mapped[str] = mapped_column(String(32), primary_key=True)
    title: Mapped[str] = mapped_column(String(64))
    home_module: Mapped[str] = mapped_column(String(32), default="dashboard")
    allowed_modules: Mapped[str] = mapped_column(String(500))
    allowed_actions: Mapped[str] = mapped_column(String(255), default="")
    sop_hint: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class HandoffTodo(Base):
    __tablename__ = "handoff_todos"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    target_role: Mapped[str | None] = mapped_column(String(32), index=True)
    target_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), index=True)
    source_role: Mapped[str] = mapped_column(String(32), default="system")
    source_user_id: Mapped[str | None] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(200))
    detail: Mapped[str] = mapped_column(Text, default="")
    todo_type: Mapped[str] = mapped_column(String(40), default="review")
    target_module: Mapped[str] = mapped_column(String(32))
    target_tab: Mapped[str | None] = mapped_column(String(48))
    ref_type: Mapped[str] = mapped_column(String(48), default="")
    ref_id: Mapped[str] = mapped_column(String(64), index=True)
    store_id: Mapped[str | None] = mapped_column(ForeignKey("stores.id"))
    warehouse_id: Mapped[str | None] = mapped_column(ForeignKey("warehouses.id"))
    status: Mapped[str] = mapped_column(String(16), default="open")
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SupplierQuote(Base):
    __tablename__ = "supplier_quotes"
    __table_args__ = (UniqueConstraint("sku_id", "supplier_id", "version_no"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    supplier_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"), index=True)
    version_no: Mapped[int] = mapped_column(Integer)
    unit_cost: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(8))
    moq: Mapped[int] = mapped_column(Integer)
    lead_time_days: Mapped[int] = mapped_column(Integer)
    is_selected: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FbaShipmentPlan(Base):
    __tablename__ = "fba_shipment_plans"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    plan_no: Mapped[str] = mapped_column(String(64), unique=True)
    from_warehouse_id: Mapped[str] = mapped_column(ForeignKey("warehouses.id"))
    to_warehouse_id: Mapped[str] = mapped_column(ForeignKey("warehouses.id"))
    store_id: Mapped[str] = mapped_column(ForeignKey("stores.id"), index=True)
    carrier: Mapped[str] = mapped_column(String(64))
    channel_code: Mapped[str] = mapped_column(String(48))
    planned_eta: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(24), default="draft")
    created_by: Mapped[str] = mapped_column(String(40))
    approved_by: Mapped[str | None] = mapped_column(String(40))
    reject_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    shipment_no: Mapped[str | None] = mapped_column(String(64))
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    items: Mapped[list["FbaShipmentPlanItem"]] = relationship(cascade="all, delete-orphan")


class FbaShipmentPlanItem(Base):
    __tablename__ = "fba_shipment_plan_items"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    plan_id: Mapped[str] = mapped_column(ForeignKey("fba_shipment_plans.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    planned_qty: Mapped[int] = mapped_column(Integer)
    shipped_qty: Mapped[int] = mapped_column(Integer, default=0)
    received_qty: Mapped[int] = mapped_column(Integer, default=0)


class StocktakeSnapshot(Base):
    __tablename__ = "stocktake_snapshots"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    stocktake_no: Mapped[str] = mapped_column(String(64), unique=True)
    warehouse_id: Mapped[str] = mapped_column(ForeignKey("warehouses.id"), index=True)
    status: Mapped[str] = mapped_column(String(24), default="draft")
    created_by: Mapped[str] = mapped_column(String(40))
    posted_by: Mapped[str | None] = mapped_column(String(40))
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    items: Mapped[list["StocktakeItem"]] = relationship(cascade="all, delete-orphan")


class StocktakeItem(Base):
    __tablename__ = "stocktake_items"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    stocktake_id: Mapped[str] = mapped_column(ForeignKey("stocktake_snapshots.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    book_on_hand: Mapped[int] = mapped_column(Integer)
    counted_on_hand: Mapped[int | None] = mapped_column(Integer)
    variance_qty: Mapped[int] = mapped_column(Integer, default=0)
    adjustment_txn_no: Mapped[str | None] = mapped_column(String(64))


class AdKeywordFact(Base):
    __tablename__ = "ad_keyword_facts"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    campaign_id: Mapped[str] = mapped_column(ForeignKey("ad_campaigns.id"), index=True)
    store_id: Mapped[str] = mapped_column(ForeignKey("stores.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    term_type: Mapped[str] = mapped_column(String(24))
    keyword_text: Mapped[str] = mapped_column(String(255))
    match_type: Mapped[str] = mapped_column(String(24))
    bid: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    clicks: Mapped[int] = mapped_column(Integer)
    spend: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    orders: Mapped[int] = mapped_column(Integer)
    attributed_sales: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(20), default="enabled")


class AdDaypartingPolicy(Base):
    __tablename__ = "ad_dayparting_policies"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    marketplace: Mapped[str] = mapped_column(String(16))
    timezone: Mapped[str] = mapped_column(String(64))
    schedule_json: Mapped[str] = mapped_column(Text)
    est_weekly_saving: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(20), default="enabled")


class AdAutomationRule(Base):
    __tablename__ = "ad_automation_rules"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    rule_code: Mapped[str] = mapped_column(String(48), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    condition_text: Mapped[str] = mapped_column(Text)
    action_type: Mapped[str] = mapped_column(String(48))
    params_json: Mapped[str] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)


class AdCreativeAsset(Base):
    __tablename__ = "ad_creative_assets"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    asset_code: Mapped[str] = mapped_column(String(64), unique=True)
    store_id: Mapped[str] = mapped_column(ForeignKey("stores.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    ad_type: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(200))
    version_label: Mapped[str] = mapped_column(String(24))
    impressions: Mapped[int] = mapped_column(Integer)
    ctr_pct: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    cvr_pct: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    review_status: Mapped[str] = mapped_column(String(24))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class OffsiteAdRecord(Base):
    __tablename__ = "offsite_ad_records"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    record_code: Mapped[str] = mapped_column(String(64), unique=True)
    store_id: Mapped[str] = mapped_column(ForeignKey("stores.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    channel: Mapped[str] = mapped_column(String(32))
    campaign_or_creator: Mapped[str] = mapped_column(String(160))
    sample_status: Mapped[str] = mapped_column(String(48))
    attribution_code: Mapped[str] = mapped_column(String(80))
    spend: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    clicks: Mapped[int] = mapped_column(Integer)
    attributed_sales: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(8))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FreightBill(Base):
    __tablename__ = "freight_bills"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    bill_no: Mapped[str] = mapped_column(String(64), unique=True)
    store_id: Mapped[str] = mapped_column(ForeignKey("stores.id"), index=True)
    marketplace: Mapped[str] = mapped_column(String(16))
    shipment_ref: Mapped[str] = mapped_column(String(64))
    sku_code: Mapped[str] = mapped_column(String(64))
    qty: Mapped[int] = mapped_column(Integer)
    carrier: Mapped[str] = mapped_column(String(64))
    channel_code: Mapped[str] = mapped_column(String(48))
    currency: Mapped[str] = mapped_column(String(8))
    base_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    inspection_fee: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    total_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    quote_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    status: Mapped[str] = mapped_column(String(32))
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    booked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SettlementBatch(Base):
    __tablename__ = "settlement_batches"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    batch_no: Mapped[str] = mapped_column(String(64), unique=True)
    batch_type: Mapped[str] = mapped_column(String(32))
    store_id: Mapped[str] = mapped_column(ForeignKey("stores.id"), index=True)
    currency: Mapped[str] = mapped_column(String(8))
    period_label: Mapped[str] = mapped_column(String(64))
    expected_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    settled_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    diff_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    delay_hours: Mapped[int] = mapped_column(Integer, default=0)
    diff_reason: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32))
    confirmed_by: Mapped[str | None] = mapped_column(String(40))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class PaymentRequest(Base):
    __tablename__ = "payment_requests"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    req_no: Mapped[str] = mapped_column(String(64), unique=True)
    po_id: Mapped[str | None] = mapped_column(ForeignKey("purchase_orders.id"))
    supplier_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(32), default="draft")
    requested_by: Mapped[str] = mapped_column(String(40))
    approved_by: Mapped[str | None] = mapped_column(String(40))
    paid_by: Mapped[str | None] = mapped_column(String(40))
    payment_ref: Mapped[str | None] = mapped_column(String(80))
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExchangeRateVersion(Base):
    __tablename__ = "exchange_rate_versions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    version_no: Mapped[str] = mapped_column(String(64), unique=True)
    base_currency: Mapped[str] = mapped_column(String(8))
    quote_currency: Mapped[str] = mapped_column(String(8))
    rate: Mapped[Decimal] = mapped_column(Numeric(18, 8))
    effective_from: Mapped[date] = mapped_column(Date)
    is_future_only: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(24))
    created_by: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CommercialInvoice(Base):
    __tablename__ = "commercial_invoices"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    invoice_no: Mapped[str] = mapped_column(String(64), unique=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("sales_orders.id"), index=True)
    store_id: Mapped[str] = mapped_column(ForeignKey("stores.id"), index=True)
    currency: Mapped[str] = mapped_column(String(8))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    fx_version_no: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), default="draft")
    created_by: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CustomerTicket(Base):
    __tablename__ = "customer_tickets"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    ticket_no: Mapped[str] = mapped_column(String(64), unique=True)
    store_id: Mapped[str] = mapped_column(ForeignKey("stores.id"), index=True)
    order_id: Mapped[str | None] = mapped_column(ForeignKey("sales_orders.id"))
    sku_code: Mapped[str | None] = mapped_column(String(64))
    subject: Mapped[str] = mapped_column(String(200))
    customer_message: Mapped[str] = mapped_column(Text)
    ai_reply_draft: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(24), default="open")
    assigned_role: Mapped[str] = mapped_column(String(32), default="sales_cs")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ProductReview(Base):
    __tablename__ = "product_reviews"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    review_no: Mapped[str] = mapped_column(String(64), unique=True)
    store_id: Mapped[str] = mapped_column(ForeignKey("stores.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    rating: Mapped[int] = mapped_column(Integer)
    topic: Mapped[str] = mapped_column(String(80))
    content: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RecordedChange:
    """Append-only business history with a retry key and the actor at write time."""
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    request_key: Mapped[str] = mapped_column(String(80), unique=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    author_id: Mapped[str] = mapped_column(String(40))
    author: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CompetitorSnapshot(RecordedChange, Base):
    __tablename__ = "competitor_snapshots"
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    store_id: Mapped[str] = mapped_column(ForeignKey("stores.id"))
    asin: Mapped[str] = mapped_column(String(32))
    currency: Mapped[str] = mapped_column(String(8))
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    captured_at: Mapped[date] = mapped_column(Date)
    source: Mapped[str] = mapped_column(String(255))
    rating: Mapped[str] = mapped_column(String(80))
    specs: Mapped[str] = mapped_column(String(255))


class GoalVersion(RecordedChange, Base):
    __tablename__ = "goal_versions"
    __table_args__ = (UniqueConstraint("goal", "version"),)
    goal: Mapped[str] = mapped_column(String(32))
    version: Mapped[int] = mapped_column(Integer)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    unit: Mapped[str] = mapped_column(String(8))
    reason: Mapped[str] = mapped_column(String(120))


class TrackingNode(RecordedChange, Base):
    __tablename__ = "tracking_nodes"
    __table_args__ = (UniqueConstraint("shipment_id", "sequence"),)
    shipment_id: Mapped[str] = mapped_column(ForeignKey("shipments.id"))
    sequence: Mapped[int] = mapped_column(Integer)
    stage: Mapped[str] = mapped_column(String(32))
    detail: Mapped[str] = mapped_column(String(255))
    eta: Mapped[date | None] = mapped_column(Date)
    exception: Mapped[str] = mapped_column(String(64))
    owner: Mapped[str] = mapped_column(String(64))


class CashLedgerEntry(Base):
    """资金流水/银行日记账：独立于店铺+SKU 经营损益表，记录实际现金收付。"""
    __tablename__ = "cash_ledger_entries"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    entry_no: Mapped[str] = mapped_column(String(64), unique=True)
    direction: Mapped[str] = mapped_column(String(16), index=True)  # inflow | outflow
    category: Mapped[str] = mapped_column(String(32), index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(8), index=True)
    ref_type: Mapped[str] = mapped_column(String(32))
    ref_id: Mapped[str] = mapped_column(String(64), index=True)
    store_id: Mapped[str | None] = mapped_column(ForeignKey("stores.id"), index=True)
    counterparty: Mapped[str] = mapped_column(String(120), default="")
    payment_ref: Mapped[str | None] = mapped_column(String(80))
    operator_id: Mapped[str] = mapped_column(String(40))
    note: Mapped[str] = mapped_column(String(255), default="")
    entry_date: Mapped[date] = mapped_column(Date, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PurchaseOrderChange(Base):
    """已审批采购单的变更留痕（交期、数量、单价、备注调整）。"""
    __tablename__ = "purchase_order_changes"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    change_no: Mapped[str] = mapped_column(String(64), unique=True)
    po_id: Mapped[str] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    changed_by: Mapped[str] = mapped_column(String(40))
    reason: Mapped[str] = mapped_column(String(255))
    before_json: Mapped[str] = mapped_column(Text)
    after_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FbaPackingBox(Base):
    """FBA 发货计划装箱明细（箱数、重量、材积、贴标状态）。"""
    __tablename__ = "fba_packing_boxes"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    plan_id: Mapped[str] = mapped_column(ForeignKey("fba_shipment_plans.id"), index=True)
    box_no: Mapped[str] = mapped_column(String(48))
    carton_count: Mapped[int] = mapped_column(Integer, default=1)
    weight_kg: Mapped[Decimal] = mapped_column(Numeric(8, 2))
    length_cm: Mapped[Decimal] = mapped_column(Numeric(8, 2))
    width_cm: Mapped[Decimal] = mapped_column(Numeric(8, 2))
    height_cm: Mapped[Decimal] = mapped_column(Numeric(8, 2))
    fnsku_labeled: Mapped[bool] = mapped_column(Boolean, default=True)
    note: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class InventoryBatch(Base):
    """采购入库批次与实际含运费成本台账。"""
    __tablename__ = "inventory_batches"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    batch_no: Mapped[str] = mapped_column(String(64), unique=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    warehouse_id: Mapped[str] = mapped_column(ForeignKey("warehouses.id"), index=True)
    po_id: Mapped[str | None] = mapped_column(ForeignKey("purchase_orders.id"), nullable=True, index=True)
    receipt_id: Mapped[str | None] = mapped_column(ForeignKey("purchase_receipts.id"), nullable=True)
    qty_received: Mapped[int] = mapped_column(Integer)
    qty_remaining: Mapped[int] = mapped_column(Integer)
    unit_cost: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    freight_allocated: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=Decimal("0.00"))
    effective_unit_cost: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    received_date: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class OrderRiskRule(Base):
    """销售订单自动风控拦截规则。"""
    __tablename__ = "order_risk_rules"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    rule_code: Mapped[str] = mapped_column(String(48), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    max_amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    blocked_keyword: Mapped[str | None] = mapped_column(String(100), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CoordinationCase(Base):
    """跨部门产品整改协同单（由产品经理 PM 发起、跟进并复核结案）。"""
    __tablename__ = "coordination_cases"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    case_no: Mapped[str] = mapped_column(String(48), unique=True, index=True)
    sku_code: Mapped[str] = mapped_column(String(64), index=True)
    title: Mapped[str] = mapped_column(String(160))
    source_agent: Mapped[str] = mapped_column(String(48), default="Agent 10")
    owner_role: Mapped[str] = mapped_column(String(32), default="pm")
    status: Mapped[str] = mapped_column(String(24), default="open")  # open | closed
    created_by: Mapped[str] = mapped_column(String(40), default="u-pm")
    closed_by: Mapped[str | None] = mapped_column(String(40), nullable=True)
    closed_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    tasks: Mapped[list["CoordinationTask"]] = relationship(
        cascade="all, delete-orphan",
        order_by="CoordinationTask.seq",
    )


class CoordinationTask(Base):
    """跨部门产品整改协同子任务（由对应执行岗位各自登记回执，职责分离）。"""
    __tablename__ = "coordination_tasks"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("coordination_cases.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(160))
    target_role: Mapped[str] = mapped_column(String(32), index=True)
    assignee_name: Mapped[str] = mapped_column(String(64))
    target_module: Mapped[str] = mapped_column(String(32))
    target_tab: Mapped[str | None] = mapped_column(String(48), nullable=True)
    hint: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(24), default="pending")  # pending | done
    receipt_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    completed_by: Mapped[str | None] = mapped_column(String(40), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
