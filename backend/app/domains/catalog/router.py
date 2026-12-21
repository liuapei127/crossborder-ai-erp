from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.routing import APIRoute
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, Json, PositiveFloat, PositiveInt
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit import write_audit_log
from app.core.changes import Change, change_fields, commit_change, replay
from app.core.database import get_db
from app.models.entities import CompetitorSnapshot
from .listing_optimization import review
from . import product_review, media
from app.core.security import UserContext, get_current_user
from app.domains.catalog.service import (
    MARKETS, CatalogScope, archive_precheck, barcode_of, compliance_of, listing_item, market_of,
    normalize_barcode, set_barcode,
)
from app.domains.system.router import create_handoff_todo
from app.models.entities import Listing, Platform, Product, SKU, Store, Supplier, SupplierQuote


class CatalogRoute(APIRoute):
    """仅 HTTP 层把 UserContext 的权限异常转换为 403，工具保留 PermissionError。"""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except PermissionError as exc:
                raise HTTPException(403, str(exc)) from exc

        return handle


router = APIRouter(prefix="/api/catalog", tags=["商品中心与多平台 Listing"], route_class=CatalogRoute)


def _scope(db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    return CatalogScope(db, user)


media.install(router, _scope)


def _editor(scope: CatalogScope = Depends(_scope)):
    if scope.user.role != "admin" and not any(scope.user.can_do_action(a) for a in ("listing", "purchase")):
        raise PermissionError("需要商品运营或采购权限")
    return scope


def _quotes_access(scope: CatalogScope = Depends(_scope)):
    if not scope.user.can_view_cost:
        raise PermissionError("无采购成本查看权")
    return scope


def _buyer(scope: CatalogScope = Depends(_quotes_access)):
    if scope.user.role != "admin":
        scope.user.require_action("purchase")
    return scope


def _listing_editor(scope: CatalogScope = Depends(_scope)):
    scope.user.require_action("listing")
    return scope


Scope = Annotated[CatalogScope, Depends(_scope)]
Editor = Annotated[CatalogScope, Depends(_editor)]
Buyer = Annotated[CatalogScope, Depends(_buyer)]
ListingEditor = Annotated[CatalogScope, Depends(_listing_editor)]
Money = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
Currency = Annotated[str, Field(pattern="^[A-Z]{3}$")]


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class Specs(Payload):
    product_cm: tuple[PositiveFloat, PositiveFloat, PositiveFloat] | None = None
    box_cm: tuple[PositiveFloat, PositiveFloat, PositiveFloat] | None = None
    weight_g: PositiveFloat | None = None
    material: str | None = None


class SkuChanges(Payload):
    title: str | None = Field(None, min_length=1, max_length=200)
    barcode: str | None = Field(None, max_length=64)
    sale_price: Money | None = None
    safety_stock: int | None = Field(None, ge=0)
    moq: PositiveInt | None = None
    unit_cost: Decimal | None = Field(None, max_digits=12, decimal_places=2)
    default_supplier_id: str | None = None
    us_compliance: str | None = Field(None, max_length=128)
    uk_compliance: str | None = Field(None, max_length=128)
    eu_compliance: str | None = Field(None, max_length=128)
    hs_code: str | None = Field(None, max_length=32)
    declared_name: str | None = Field(None, max_length=200)
    declared_value: Decimal | None = Field(None, ge=0, max_digits=12, decimal_places=2)
    origin_country: str | None = Field(None, max_length=32)
    carton_qty: int | None = Field(None, gt=0)
    carton_length_cm: Decimal | None = Field(None, gt=0, max_digits=8, decimal_places=2)
    carton_width_cm: Decimal | None = Field(None, gt=0, max_digits=8, decimal_places=2)
    carton_height_cm: Decimal | None = Field(None, gt=0, max_digits=8, decimal_places=2)
    carton_weight_kg: Decimal | None = Field(None, gt=0, max_digits=8, decimal_places=3)
    specs: Specs | Json[Specs] | None = Field(
        None, validation_alias=AliasChoices("specs", "specs_json")
    )


class NewSku(SkuChanges):
    sku_code: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    sale_price: Money
    currency: Currency = "USD"
    store_id: str | None = None
    product_id: str | None = None
    product_name: str | None = Field(None, max_length=200)
    category: str = Field("未分类", max_length=80)
    brand: str = Field("DemoBrand", max_length=80)


def _sku(scope: CatalogScope, key: str, *, by_code=False, by_id=False) -> SKU:
    sku = None if by_code else scope.db.get(SKU, key)
    if sku is None and not by_id:
        sku = scope.db.scalar(select(SKU).where(SKU.sku_code == key))
    if sku is None:
        raise HTTPException(404, "SKU 不存在")
    scope.require_sku(sku)
    return sku


def _save(scope: CatalogScope, action: str, row, duplicate: str | None = None):
    write_audit_log(scope.db, user_id=scope.user.user_id, action=f"catalog.{action}",
                    resource_type=action.split("_")[0], resource_id=row.id)
    try:
        scope.db.commit()
    except IntegrityError as exc:
        scope.db.rollback()
        if duplicate and any(k in str(exc.orig).lower() for k in ("unique", "duplicate entry", "1062")):
            raise HTTPException(400, duplicate) from exc
        raise


def _quote_item(quote: SupplierQuote, sku: SKU, supplier: Supplier) -> dict:
    return {
        "id": quote.id, "sku_id": sku.id, "sku_code": sku.sku_code,
        "supplier_id": supplier.id, "supplier_name": supplier.name,
        "version_no": quote.version_no, "unit_cost": float(quote.unit_cost), "currency": quote.currency,
        "moq": quote.moq, "lead_time_days": quote.lead_time_days, "is_selected": quote.is_selected,
        "note": quote.note, "created_by": quote.created_by, "created_at": quote.created_at,
    }


def _quotes(scope: CatalogScope, sku: SKU | None = None):
    if not scope.user.can_view_cost:
        return []
    stmt = select(SupplierQuote, SKU, Supplier).join_from(SupplierQuote, SKU).join_from(SupplierQuote, Supplier)
    if sku:
        stmt = stmt.where(SupplierQuote.sku_id == sku.id)
    elif not scope.unrestricted:
        stmt = stmt.where(scope.sku_filter())
    return [_quote_item(*row) for row in scope.db.execute(stmt.order_by(SupplierQuote.created_at.desc()))]


def _detail(scope: CatalogScope, sku: SKU):
    return {"demo": True, **scope.sku_item(sku), "listings": scope.listing_items([sku.id]),
            "quotes": _quotes(scope, sku)}


@router.get("/skus")
def list_skus(scope: Scope):
    return {"demo": True, "items": scope.sku_items()}


@router.get("/skus/{sku_id_or_code}")
def get_sku(sku_id_or_code: str, scope: Scope):
    return _detail(scope, _sku(scope, sku_id_or_code))


DUPLICATE_SKU = "SKU 编码重码，已存在相同编码"
DUPLICATE_BARCODE = "商品条码重复，已存在相同条码"


def _check_duplicate_barcode(db: Session, barcode: str | None, *, exclude_sku_id: str | None = None) -> None:
    if not barcode:
        return
    for other in db.scalars(select(SKU)):
        if exclude_sku_id and other.id == exclude_sku_id:
            continue
        if barcode_of(other) == barcode:
            raise HTTPException(400, DUPLICATE_BARCODE)


def _apply_changes(scope: CatalogScope, sku: SKU, body: SkuChanges):
    changes = body.model_dump(include=set(SkuChanges.model_fields), exclude_unset=True,
                              exclude_none=isinstance(body, NewSku))
    for market in MARKETS:
        if f"{market.lower()}_compliance" in changes and market not in scope.markets:
            raise PermissionError("无权修改其他站点合规信息")
    if "unit_cost" in changes or "default_supplier_id" in changes:
        if not scope.user.can_view_cost:
            raise PermissionError("无权修改采购成本或供应商")
        if "unit_cost" in changes:
            if not body.unit_cost or body.unit_cost <= 0:
                raise HTTPException(400, "采购成本必须大于 0")
            if sku.status == "pending_cost":
                sku.status = "active"
        if body.default_supplier_id is not None and not scope.db.get(Supplier, body.default_supplier_id):
            raise HTTPException(400, "供应商不存在")
    if "barcode" in changes:
        barcode = normalize_barcode(changes.pop("barcode"))
        _check_duplicate_barcode(scope.db, barcode, exclude_sku_id=sku.id)
        set_barcode(sku, barcode)
    if "specs" in changes:
        specs = json.loads(sku.specs_json or "{}")
        specs.update(changes.pop("specs") or {})
        sku.specs_json = json.dumps(specs if body.specs else {}, ensure_ascii=False)
    for field, value in changes.items():
        if value is None and field in {"title", "sale_price", "moq", "safety_stock"}:
            raise HTTPException(400, f"{field} 不能为空")
        setattr(sku, field, value)


@router.post("/skus")
def create_sku(body: NewSku, scope: Editor):
    db, user = scope.db, scope.user
    if db.scalar(select(SKU.id).where(SKU.sku_code == body.sku_code)):
        raise HTTPException(400, DUPLICATE_SKU)
    if user.can_view_cost and (not body.unit_cost or body.unit_cost <= 0):
        raise HTTPException(400, "采购成本必须大于 0")
    if body.store_id:
        user.require_store_access(body.store_id)
        store = scope.stores.get(body.store_id)
        if not store or store.currency != body.currency:
            raise HTTPException(400, "店铺不存在或币种不符")
    else:
        store = next((s for s in scope.stores.values() if s.currency == body.currency), None)
        if not store and not scope.unrestricted:
            raise PermissionError("没有该币种的授权店铺")
    if body.product_id:
        product = db.get(Product, body.product_id)
        if not product:
            raise HTTPException(400, "商品不存在")
    else:
        product = Product(id=f"prod-{uuid4().hex}", code=f"PRD-{uuid4().hex}",
                          name=body.product_name or body.title, category=body.category, brand=body.brand)
    sku = SKU(id=f"sku-{uuid4().hex}", product=product, sku_code=body.sku_code, currency=body.currency,
              status="active" if user.can_view_cost else "pending_cost", unit_cost=Decimal("0"))
    _apply_changes(scope, sku, body)
    if not user.can_view_cost:
        attrs = json.loads(sku.attributes_json or "{}")
        attrs["draft_store_id"] = store.id if store else None
        sku.attributes_json = json.dumps(attrs, ensure_ascii=False)
        create_handoff_todo(db, title=f"请补齐 {sku.sku_code} 的供应商与采购成本",
                            target_role="admin", target_module="catalog", ref_type="sku",
                            ref_id=sku.sku_code, source_role=user.role, source_user_id=user.user_id,
                            store_id=store.id if store else None)
    db.add(sku)
    _save(scope, "sku_create", sku, DUPLICATE_SKU)
    return _detail(scope, sku)


@router.patch("/skus/{sku_id_or_code}")
def edit_sku(sku_id_or_code: str, body: SkuChanges, scope: Editor):
    sku = _sku(scope, sku_id_or_code)
    _apply_changes(scope, sku, body)
    _save(scope, "sku_update", sku)
    return _detail(scope, sku)


@router.get("/skus/{sku_id}/product-reviews")
def product_versions(sku_id: str, scope: Scope):
    return product_review.history(scope, sku_id)


@router.post("/skus/{sku_id}/product-reviews")
def review_product(sku_id: str, body: product_review.Confirmation, scope: Editor):
    return product_review.confirm(scope, sku_id, body)


@router.get("/skus/{sku_id_or_code}/archive-precheck")
def precheck(sku_id_or_code: str, scope: Scope):
    return archive_precheck(scope.db, scope.user, _sku(scope, sku_id_or_code))


@router.post("/skus/{sku_id_or_code}/archive")
def archive(sku_id_or_code: str, scope: Editor):
    sku = _sku(scope, sku_id_or_code)
    # Serialize the dependency check with purchase creation and receipt for this SKU.
    scope.db.refresh(sku, with_for_update=True)
    check = archive_precheck(scope.db, scope.user, sku)
    if not check["can_archive"]:
        raise HTTPException(400, check)
    sku.status = "archived"
    _save(scope, "sku_archive", sku)
    return {"demo": True, **scope.sku_item(sku)}


@router.get("/stores")
def list_stores(scope: Scope):
    rows = scope.db.execute(select(Store, Platform).join(Platform).where(Store.id.in_(scope.stores)))
    return {"demo": True, "items": [
        {"id": st.id, "platform_id": st.platform_id, "store_code": st.store_code, "store_name": st.store_name,
         "platform_name": plat.name, "marketplace": st.marketplace, "currency": st.currency,
         "auth_status": st.auth_status, "status": st.status} for st, plat in rows
    ]}


class StoreChanges(Payload):
    store_name: str | None = Field(None, min_length=1, max_length=120)
    marketplace: str | None = Field(None, min_length=2, max_length=16)
    currency: Currency | None = None
    auth_status: str | None = Field(None, min_length=1, max_length=32)
    status: Literal["active", "disabled"] | None = None


class NewStore(StoreChanges):
    platform_id: str = "plat-amz"
    store_code: str = Field(min_length=1, max_length=64)
    store_name: str = Field(min_length=1, max_length=120)
    marketplace: str = Field(min_length=2, max_length=16)
    currency: Currency


@router.post("/stores")
def create_store(body: NewStore, scope: Scope):
    scope.user.require_roles(["admin"])
    if not scope.db.get(Platform, body.platform_id):
        raise HTTPException(400, "平台不存在")
    row = Store(id=f"store-{uuid4().hex[:10]}", **body.model_dump())
    scope.db.add(row)
    _save(scope, "store_create", row, "同平台店铺编码重复")
    plat = scope.db.get(Platform, row.platform_id)
    return {"demo": True, "id": row.id, "platform_id": row.platform_id, "store_code": row.store_code,
            "store_name": row.store_name, "platform_name": plat.name if plat else "", "marketplace": row.marketplace,
            "currency": row.currency, "auth_status": row.auth_status, "status": row.status}


@router.patch("/stores/{store_id}")
def update_store(store_id: str, body: StoreChanges, scope: Scope):
    scope.user.require_roles(["admin"])
    row = scope.db.get(Store, store_id)
    if not row:
        raise HTTPException(404, "店铺不存在")
    for field, value in body.model_dump(exclude_unset=True).items():
        if value is None:
            raise HTTPException(400, f"{field} 不能为空")
        setattr(row, field, value)
    _save(scope, "store_update", row)
    plat = scope.db.get(Platform, row.platform_id)
    return {"demo": True, "id": row.id, "platform_id": row.platform_id, "store_code": row.store_code,
            "store_name": row.store_name, "platform_name": plat.name if plat else "", "marketplace": row.marketplace,
            "currency": row.currency, "auth_status": row.auth_status, "status": row.status}


class ListingChanges(Payload):
    store_id: str | None = None
    asin: str | None = Field(None, min_length=1, max_length=32)
    msku: str | None = Field(None, min_length=1, max_length=64)
    fnsku: str | None = Field(None, max_length=32)
    title: str | None = Field(None, min_length=1, max_length=300)
    bullet_points: str | None = None
    keywords: str | None = None
    listing_status: str | None = Field(None, min_length=1, max_length=24)


class NewListing(ListingChanges):
    store_id: str
    sku_id: str
    asin: str = Field(min_length=1, max_length=32)
    msku: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=300)
    listing_status: str = Field("active", min_length=1, max_length=24)


def _listing(scope: CatalogScope, listing_id: str):
    row = scope.db.get(Listing, listing_id)
    if not row:
        raise HTTPException(404, "Listing 不存在")
    scope.user.require_store_access(row.store_id)
    return row


@router.get("/listings")
def list_listings(scope: Scope, store_id: str | None = None):
    return {"demo": True, "items": scope.listing_items(store_id=store_id)}


@router.get("/listings/{listing_id}")
def get_listing(listing_id: str, scope: Scope):
    row = _listing(scope, listing_id)
    return {"demo": True, **listing_item(row, scope.db.get(SKU, row.sku_id), scope.stores[row.store_id])}


DUPLICATE_MSKU = "同一店铺 MSKU 重复"


@router.post("/listings")
def create_listing(body: NewListing, scope: ListingEditor):
    scope.user.require_store_access(body.store_id)
    if body.store_id not in scope.stores:
        raise HTTPException(400, "店铺不存在")
    sku = _sku(scope, body.sku_id, by_id=True)
    if sku.status == "archived":
        raise HTTPException(400, "已归档 SKU 不可创建 Listing")
    row = Listing(id=f"lst-{uuid4().hex}", version_label="v1.0", **body.model_dump())
    scope.db.add(row)
    _save(scope, "listing_create", row, DUPLICATE_MSKU)
    return get_listing(row.id, scope)


@router.patch("/listings/{listing_id}")
def edit_listing(listing_id: str, body: ListingChanges, scope: ListingEditor, version: str | None = None):
    row = _listing(scope, listing_id)
    original = version or row.version_label
    scope.db.refresh(row, with_for_update=True)
    if original != row.version_label:
        raise HTTPException(409, '版本变化，请刷新')
    if body.store_id is not None:
        scope.user.require_store_access(body.store_id)
        if body.store_id != row.store_id:
            raise HTTPException(400, "Listing 不能迁移店铺")
    if body.listing_status == "active" and scope.db.get(SKU, row.sku_id).status == "archived":
        raise HTTPException(400, "已归档 SKU 不可上架")
    for field, value in body.model_dump(exclude_unset=True, exclude={"store_id"}).items():
        if value is None and field not in {"bullet_points", "keywords", "fnsku"}:
            raise HTTPException(400, f"{field} 不能为空")
        setattr(row, field, value)
    major, _, minor = (row.version_label or "v1.0").rpartition(".")
    row.version_label = f"{major}.{int(minor) + 1}" if major and minor.isdigit() else "v1.1"
    _save(scope, "listing_update", row, DUPLICATE_MSKU)
    return get_listing(row.id, scope)


@router.get('/listings/{listing_id}/revisions')
def listing_versions(listing_id: str, scope: Scope):
    return review.history(scope, listing_id)


@router.post('/listings/{listing_id}/revisions')
def propose_listing(listing_id: str, body: review.Proposal, scope: ListingEditor):
    return review.save(scope, listing_id, body)


@router.post('/listings/{listing_id}/revisions/{draft_id}/{action}')
def decide_listing(listing_id: str, draft_id: str, action: Literal['confirm','cancel'], scope: ListingEditor):
    return review.decide(scope, listing_id, draft_id, action)


class NewQuote(Payload):
    sku_id: str
    supplier_id: str
    unit_cost: Money
    currency: Currency | None = None
    moq: PositiveInt
    lead_time_days: PositiveInt
    note: str = ""


@router.get("/quotes")
def list_quotes(scope: Annotated[CatalogScope, Depends(_quotes_access)], sku_code: str | None = None):
    sku = _sku(scope, sku_code, by_code=True) if sku_code else None
    return {"demo": True, "items": _quotes(scope, sku)}


@router.post("/quotes")
def create_quote(body: NewQuote, scope: Buyer):
    sku = _sku(scope, body.sku_id, by_id=True)
    supplier = scope.db.get(Supplier, body.supplier_id)
    if not supplier:
        raise HTTPException(400, "供应商不存在")
    if body.currency and body.currency != sku.currency:
        raise HTTPException(400, "报价币种必须与 SKU 一致")
    version = scope.db.scalar(select(func.max(SupplierQuote.version_no)).where(
        SupplierQuote.sku_id == sku.id, SupplierQuote.supplier_id == supplier.id
    ))
    row = SupplierQuote(id=f"quote-{uuid4().hex}", version_no=(version or 0) + 1,
                        created_by=scope.user.user_id, currency=sku.currency,
                        **body.model_dump(exclude={"currency"}))
    scope.db.add(row)
    _save(scope, "quote_create", row, "报价版本已更新，请重试")
    return {"demo": True, **_quote_item(row, sku, supplier)}


@router.post("/quotes/{quote_id}/select")
def select_quote(quote_id: str, scope: Buyer):
    row = scope.db.get(SupplierQuote, quote_id)
    if not row:
        raise HTTPException(404, "报价不存在")
    sku = _sku(scope, row.sku_id, by_id=True)
    if row.currency != sku.currency:
        raise HTTPException(400, "报价币种必须与 SKU 一致")
    scope.db.execute(update(SupplierQuote).where(
        SupplierQuote.sku_id == sku.id, SupplierQuote.id != row.id
    ).values(is_selected=False))
    row.is_selected = True
    sku.unit_cost, sku.moq, sku.default_supplier_id = row.unit_cost, row.moq, row.supplier_id
    if sku.status == "pending_cost":
        sku.status = "active"
    _save(scope, "quote_select", row)
    return {"demo": True, **_quote_item(row, sku, scope.db.get(Supplier, row.supplier_id))}


class Pricing(Payload):
    sku_code: str
    target_price: PositiveFloat
    est_acos_pct: float = Field(25.0, ge=0)
    platform_fee_pct: float = Field(15.0, ge=0)
    fulfillment_fee: float = Field(4.5, ge=0)
    head_haul_cost: float = Field(1.2, ge=0)
    marketplace: Literal["US", "UK", "EU"] | None = None
    custom_unit_cost: float | None = Field(None, ge=0)


@router.post("/pricing-calc")
def pricing_calc(body: Pricing, scope: Scope):
    masked = not scope.user.can_view_cost
    if masked and "custom_unit_cost" in body.model_fields_set:
        raise PermissionError("无权指定采购成本")
    sku = _sku(scope, body.sku_code, by_code=True)
    if not scope.unrestricted and sku.currency not in scope.currencies:
        raise PermissionError("无权查看该币种定价")
    market = body.marketplace
    if not market:
        stores = scope.db.scalars(select(Store).join(Listing).where(
            Listing.sku_id == sku.id, Store.id.in_(scope.stores)
        ).order_by((Store.currency == sku.currency).desc(), Store.id))
        store = stores.first() or next((s for s in scope.stores.values() if s.currency == sku.currency), None)
        market = market_of(store) if store else None
    if market and market not in scope.markets:
        raise PermissionError("无权查看该站点合规信息")
    compliance = compliance_of(sku, market) if market else None
    risk = "待补齐" in (compliance or "")
    price = body.target_price
    platform_fee = round(price * body.platform_fee_pct / 100, 2)
    ad_fee = round(price * body.est_acos_pct / 100, 2)
    gross = round(price - platform_fee - ad_fee - body.fulfillment_fee - body.head_haul_cost, 2)
    cost = profit = margin = None
    notice = None
    if masked:
        notice = "当前岗位无采购成本权限，采购底价与精确贡献利润已脱敏"
    else:
        cost = body.custom_unit_cost if body.custom_unit_cost is not None else float(sku.unit_cost)
        profit = round(gross - cost, 2)
        margin = round(profit / price * 100, 2)
    return {
        "demo": True, "sku_code": sku.sku_code, "currency": sku.currency, "marketplace": market,
        "target_price": price, "platform_fee": platform_fee, "ad_fee": ad_fee,
        "fulfillment_fee": body.fulfillment_fee, "head_haul_cost": body.head_haul_cost,
        "gross_margin_before_cogs": gross, "unit_cost": cost, "contribution_profit": profit,
        "margin_pct": margin, "cost_masked": masked, "notice": notice,
        "compliance_risk": risk, "compliance_warning": f"{market} 站点 {compliance}" if risk else None,
    }


class SnapshotInput(Change):
    store_id: str
    asin: str = Field(pattern=r"^[a-zA-Z0-9]{1,32}$")
    price: Money
    source: str = Field(min_length=1, max_length=255)
    captured_at: date
    rating: str = Field(default="", max_length=80)
    specs: str = Field(default="", max_length=255)


def _snapshot_store(scope, sku_id, store_id):
    scope.user.require_module_access("catalog")
    scope.user.require_store_access(store_id)
    if not scope.user.can_view_money or scope.user.role == "ads_specialist":
        raise PermissionError("无竞品资料查看权限")
    sku = scope.db.get(SKU, sku_id)
    if not sku:
        raise HTTPException(404, "商品不存在")
    scope.require_sku(sku)
    store = scope.stores.get(store_id)
    if not store or not scope.db.scalar(select(Listing.id).where(
        Listing.sku_id == sku_id, Listing.store_id == store_id
    )):
        raise HTTPException(422, "请先关联本站 Listing")
    return store


def _snapshot(row):
    return dict(id=row.id, store_id=row.store_id, sku_id=row.sku_id, asin=row.asin,
                currency=row.currency, price=float(row.price), captured_at=row.captured_at,
                rating=row.rating, specs=row.specs, source=row.source, author=row.author)


@router.get("/skus/{sku_id}/competitors")
def snapshots(sku_id: str, store_id: str, scope: Scope):
    _snapshot_store(scope, sku_id, store_id)
    model = CompetitorSnapshot
    rows = scope.db.scalars(select(model).where(model.sku_id == sku_id, model.store_id == store_id)
                            .order_by(model.captured_at.desc(), model.created_at.desc(), model.id))
    return {"demo": True, "items": [_snapshot(row) for row in rows]}


@router.post("/skus/{sku_id}/competitors")
def add_snapshot(sku_id: str, body: SnapshotInput, scope: ListingEditor):
    store = _snapshot_store(scope, sku_id, body.store_id)
    if body.captured_at > date.today():
        raise HTTPException(422, "抓取日期不能晚于今天")
    fields = change_fields(scope.user, body, sku_id, "COMP-" + market_of(store))
    old = replay(scope.db, CompetitorSnapshot, fields)
    if old:
        return _snapshot(old)
    row = CompetitorSnapshot(**fields, sku_id=sku_id, store_id=store.id, currency=store.currency,
                             asin=body.asin.upper(), price=body.price, rating=body.rating, specs=body.specs,
                             source=body.source, captured_at=body.captured_at)
    return _snapshot(commit_change(scope.db, row, "catalog.competitor.add", sku_id, fields))
