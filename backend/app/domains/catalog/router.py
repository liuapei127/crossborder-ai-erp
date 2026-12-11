from __future__ import annotations

"""
【成员 A 业务域】商品中心与多平台 Listing：
Product / SKU / Platform / Store / Listing（SKU ↔ ASIN/MSKU 映射）
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import UserContext, get_current_user
from app.models.entities import Listing, Platform, Product, SKU, Store

router = APIRouter(prefix="/api/catalog", tags=["[A] 商品中心与多平台 Listing"])


@router.get("/skus")
def list_skus(db: Session = Depends(get_db), _user: UserContext = Depends(get_current_user)):
    stmt = select(SKU, Product).join(Product, SKU.product_id == Product.id)
    rows = db.execute(stmt).all()
    return {
        "demo": True,
        "items": [
            {
                "id": sku.id,
                "sku_code": sku.sku_code,
                "title": sku.title,
                "product_code": prod.code,
                "product_name": prod.name,
                "category": prod.category,
                "brand": prod.brand,
                "unit_cost": float(sku.unit_cost),
                "sale_price": float(sku.sale_price),
                "currency": sku.currency,
                "safety_stock": sku.safety_stock,
                "moq": sku.moq,
                "default_supplier_id": sku.default_supplier_id,
                "status": sku.status,
            }
            for sku, prod in rows
        ],
    }


@router.get("/stores")
def list_stores(db: Session = Depends(get_db), user: UserContext = Depends(get_current_user)):
    stmt = select(Store, Platform).join(Platform, Store.platform_id == Platform.id)
    rows = db.execute(stmt).all()
    return {
        "demo": True,
        "items": [
            {
                "id": st.id,
                "store_code": st.store_code,
                "store_name": st.store_name,
                "platform_name": plat.name,
                "marketplace": st.marketplace,
                "currency": st.currency,
                "auth_status": st.auth_status,
                "status": st.status,
            }
            for st, plat in rows
            if user.can_access_store(st.id)
        ],
    }


@router.get("/listings")
def list_listings(
    store_id: str | None = None,
    db: Session = Depends(get_db),
    user: UserContext = Depends(get_current_user),
):
    if store_id and not user.can_access_store(store_id):
        raise HTTPException(status_code=403, detail=f"无权查看店铺 {store_id} 的 Listing")

    stmt = (
        select(Listing, SKU, Store)
        .join(SKU, Listing.sku_id == SKU.id)
        .join(Store, Listing.store_id == Store.id)
    )
    if store_id:
        stmt = stmt.where(Listing.store_id == store_id)
    rows = db.execute(stmt).all()
    return {
        "demo": True,
        "items": [
            {
                "id": lst.id,
                "store_id": st.id,
                "store_code": st.store_code,
                "marketplace": st.marketplace,
                "sku_id": sku.id,
                "sku_code": sku.sku_code,
                "asin": lst.asin,
                "msku": lst.msku,
                "title": lst.title,
                "bullet_points": lst.bullet_points,
                "listing_status": lst.listing_status,
            }
            for lst, sku, st in rows
            if user.can_access_store(st.id)
        ],
    }
