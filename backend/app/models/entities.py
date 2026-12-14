from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ============================================================
# 0. 系统治理：用户、角色、数据权限、审计日志
# ============================================================
class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(64))
    role: Mapped[str] = mapped_column(String(32))  # admin | buyer | operator | warehouse | finance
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
    store_id: Mapped[str] = mapped_column(ForeignKey("stores.id"), index=True)
    sku_id: Mapped[str] = mapped_column(ForeignKey("skus.id"), index=True)
    asin: Mapped[str] = mapped_column(String(32), index=True)
    msku: Mapped[str] = mapped_column(String(64))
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
    order_no: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    platform_order_no: Mapped[str] = mapped_column(String(80), index=True)
    store_id: Mapped[str] = mapped_column(ForeignKey("stores.id"), index=True)
    order_date: Mapped[date] = mapped_column(Date, index=True)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    status: Mapped[str] = mapped_column(String(32), default="paid")
    # unpaid | paid | partially_shipped | shipped | cancelled | mapping_exception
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
    status: Mapped[str] = mapped_column(String(24), default="requested")
    # requested | authorized | received | closed
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Refund(Base):
    __tablename__ = "refunds"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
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
