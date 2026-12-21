"""商品接口和 AI 只读工具共用的可见范围及字段投影。"""
from __future__ import annotations

import json
from collections import defaultdict

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, joinedload

from app.core.security import UserContext
from app.models.entities import InventoryBalance, Listing, PurchaseOrder, PurchaseOrderItem, SKU, Store

MARKETS = ("US", "UK", "EU")


def market_of(store: Store) -> str:
    return "EU" if store.marketplace == "DE" else store.marketplace


def compliance_of(sku: SKU, market: str) -> str | None:
    return getattr(sku, f"{market.lower()}_compliance", None)


def normalize_barcode(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip().upper()
    return cleaned or None


def barcode_of(sku: SKU) -> str | None:
    raw = json.loads(sku.attributes_json or "{}").get("barcode")
    return normalize_barcode(str(raw)) if raw is not None else None


def set_barcode(sku: SKU, value: str | None) -> None:
    attrs = json.loads(sku.attributes_json or "{}")
    cleaned = normalize_barcode(value)
    if cleaned is None:
        attrs.pop("barcode", None)
    else:
        attrs["barcode"] = cleaned
    sku.attributes_json = json.dumps(attrs, ensure_ascii=False)


def listing_item(row: Listing, sku: SKU, store: Store) -> dict:
    return {
        "id": row.id, "store_id": store.id, "store_code": store.store_code,
        "marketplace": store.marketplace, "sku_id": sku.id, "sku_code": sku.sku_code,
        "asin": row.asin, "msku": row.msku, "fnsku": row.fnsku, "title": row.title,
        "bullet_points": row.bullet_points, "keywords": row.keywords,
        "version_label": row.version_label, "listing_status": row.listing_status,
        "compliance": compliance_of(sku, market_of(store)),
        "specs": json.loads(sku.specs_json or "{}"),
    }


class CatalogScope:
    def __init__(self, db: Session, user: UserContext):
        self.db = db
        self.user = user
        self.unrestricted = user.role == "admin" or "*" in user.allowed_store_ids
        self.stores = {s.id: s for s in db.scalars(select(Store)) if user.can_access_store(s.id)}
        self.markets = set(MARKETS) if self.unrestricted else {market_of(s) for s in self.stores.values()}
        self.currencies = {s.currency for s in self.stores.values()}

    def _draft_visible(self, sku: SKU) -> bool:
        # 草稿还没有 Listing。创建时记录所属店铺，避免放行所有待核价商品。
        return (sku.status == "pending_cost" and
                json.loads(sku.attributes_json or "{}").get("draft_store_id") in self.stores)

    def sku_filter(self):
        if self.unrestricted:
            return True
        listed = select(Listing.sku_id).where(Listing.store_id.in_(self.stores))
        drafts = self.db.scalars(select(SKU).where(SKU.status == "pending_cost"))
        return or_(SKU.id.in_(listed), SKU.id.in_([s.id for s in drafts if self._draft_visible(s)]))

    def require_sku(self, sku: SKU) -> None:
        if self.unrestricted or self._draft_visible(sku):
            return
        if not self.db.scalar(select(Listing.id).where(
            Listing.sku_id == sku.id, Listing.store_id.in_(self.stores)
        ).limit(1)):
            raise PermissionError("该 SKU 不在授权店铺范围")

    def listing_items(self, sku_ids: list[str] | None = None, store_id: str | None = None) -> list[dict]:
        stmt = select(Listing, SKU).join(SKU).where(Listing.store_id.in_(self.stores))
        if sku_ids is not None:
            stmt = stmt.where(Listing.sku_id.in_(sku_ids))
        if store_id:
            self.user.require_store_access(store_id)
            stmt = stmt.where(Listing.store_id == store_id)
        return [listing_item(row, sku, self.stores[row.store_id])
                for row, sku in self.db.execute(stmt.order_by(Listing.id))]

    def sku_item(self, sku: SKU) -> dict:
        product = sku.product
        compliance = {m: compliance_of(sku, m) for m in MARKETS if m in self.markets}
        show_price = self.unrestricted or sku.currency in self.currencies
        return {
            "id": sku.id, "sku_code": sku.sku_code, "barcode": barcode_of(sku), "title": sku.title,
            "product_id": product.id, "product_code": product.code, "product_name": product.name,
            "category": product.category, "brand": product.brand,
            "unit_cost": float(sku.unit_cost) if self.user.can_view_cost and show_price else None,
            "cost_masked": not self.user.can_view_cost or not show_price,
            "sale_price": float(sku.sale_price) if show_price else None,
            "currency": sku.currency if show_price else None,
            "safety_stock": sku.safety_stock, "moq": sku.moq,
            "default_supplier_id": sku.default_supplier_id, "status": sku.status,
            "hs_code": sku.hs_code, "declared_name": sku.declared_name,
            "declared_value": float(sku.declared_value) if sku.declared_value is not None else None,
            "origin_country": sku.origin_country,
            "carton_qty": sku.carton_qty,
            "carton_length_cm": float(sku.carton_length_cm) if sku.carton_length_cm is not None else None,
            "carton_width_cm": float(sku.carton_width_cm) if sku.carton_width_cm is not None else None,
            "carton_height_cm": float(sku.carton_height_cm) if sku.carton_height_cm is not None else None,
            "carton_weight_kg": float(sku.carton_weight_kg) if sku.carton_weight_kg is not None else None,
            "specs": json.loads(sku.specs_json or "{}"), "visible_compliance": compliance,
            **{f"{m.lower()}_compliance": compliance.get(m) for m in MARKETS},
        }

    def sku_items(self, sku_code: str | None = None, *, include_listings: bool = False) -> list[dict]:
        stmt = select(SKU).options(joinedload(SKU.product)).order_by(SKU.sku_code)
        if sku_code is not None:
            stmt = stmt.where(SKU.sku_code == sku_code)
        else:
            stmt = stmt.where(self.sku_filter())
        skus = self.db.scalars(stmt).all()
        if sku_code is not None and skus:
            self.require_sku(skus[0])
        listings = defaultdict(list)
        if include_listings:
            for item in self.listing_items([sku.id for sku in skus]):
                listings[item["sku_id"]].append(item)
        result = []
        for sku in skus:
            item = self.sku_item(sku)
            if include_listings:
                item["listings"] = listings[sku.id]
            result.append(item)
        return result


def archive_precheck(db: Session, user: UserContext, sku: SKU) -> dict:
    # 全局依赖决定是否可归档，权限只决定响应中能显示哪些引用。
    blockers = []

    def add(visible: bool, **details):
        blockers.append({"restricted": False, **details} if visible else {
            "restricted": True, "summary": "存在未授权站点或仓库的在途/在售依赖，不可归档",
        })

    for po in db.scalars(select(PurchaseOrder).where(
        PurchaseOrder.items.any(PurchaseOrderItem.sku_id == sku.id),
        PurchaseOrder.status.not_in(("received", "closed", "cancelled")),
    )):
        add(user.can_access_warehouse(po.warehouse_id), type="purchase_order", ref_id=po.id,
            warehouse_id=po.warehouse_id, po_no=po.po_no, status=po.status, summary=f"未结采购单 {po.po_no}")
    for bal in db.scalars(select(InventoryBalance).where(
        InventoryBalance.sku_id == sku.id,
        or_(InventoryBalance.on_hand > 0, InventoryBalance.inbound > 0, InventoryBalance.reserved > 0),
    )):
        add(user.can_access_warehouse(bal.warehouse_id), type="inventory", ref_id=bal.id,
            warehouse_id=bal.warehouse_id, on_hand=bal.on_hand, inbound=bal.inbound,
            reserved=bal.reserved, summary=f"仓库 {bal.warehouse_id} 仍有库存、在途或预留")
    for row in db.scalars(select(Listing).where(Listing.sku_id == sku.id, Listing.listing_status == "active")):
        add(user.can_access_store(row.store_id), type="listing", ref_id=row.id, store_id=row.store_id,
            asin=row.asin, msku=row.msku, summary=f"在售 Listing {row.msku}")
    return {"demo": True, "sku_code": sku.sku_code, "can_archive": not blockers,
            "blocker_count": len(blockers), "blockers": blockers}
