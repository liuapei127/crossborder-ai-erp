"""Supplier-specific procurement multiples, independent of physical shipping cartons."""
import json
from math import ceil

from app.models.entities import SKU, Supplier
from .guards import lock_skus, PlanConflict


def rules(sku):
    return json.loads(sku.attributes_json or "{}").get("purchase_packs", {})


def describe(sku, supplier_id):
    setting = rules(sku).get(supplier_id or "*", {})
    units = setting.get("multiple") or sku.carton_qty or 10
    source = "供应商约定" if setting.get("multiple") else "SKU 装箱数" if sku.carton_qty else "默认包装"
    dims = [sku.carton_length_cm, sku.carton_width_cm, sku.carton_height_cm]
    volume = float(dims[0] * dims[1] * dims[2] / 1000000) if all(dims) else None
    return dict(multiple=units, source=source, carton_qty=sku.carton_qty,
                weight_kg=float(sku.carton_weight_kg) if sku.carton_weight_kg else None,
                volume_m3=volume, capacity=setting.get("capacity"))


def boxes(pack, qty):
    count = ceil(qty / pack["carton_qty"]) if pack["carton_qty"] else None
    return dict(cartons=count, gross_kg=round(count * pack["weight_kg"], 3)
                if count is not None and pack["weight_kg"] else None,
                cubic_m=round(count * pack["volume_m3"], 6)
                if count is not None and pack["volume_m3"] else None)


def round_order(qty, moq, multiple):
    return ((max(qty, moq) + multiple - 1) // multiple) * multiple if qty > 0 else 0


def configure(db, user, body):
    from .service import _audit
    from .watch import require_view, visible_skus
    require_view(user)
    user.require_roles(["buyer", "admin"])
    user.require_action("purchase")
    if body.sku_id not in {s.id for s in visible_skus(db, user)}:
        raise PermissionError("无权配置该商品")
    lock_skus(db, [body.sku_id])
    sku, supplier = db.get(SKU, body.sku_id), db.get(Supplier, body.supplier_id)
    if not supplier or supplier.status != "active":
        raise ValueError("请选择有效供应商")
    old = describe(sku, supplier.id)
    if old["multiple"] != body.previous or old["capacity"] != body.previous_capacity:
        raise PlanConflict("包装或产能已变化，请刷新")
    attrs = json.loads(sku.attributes_json or "{}")
    values = attrs.setdefault("purchase_packs", {})
    if body.multiple is None and body.capacity is None:
        values.pop(supplier.id, None)
    else:
        values[supplier.id] = dict(multiple=body.multiple, capacity=body.capacity)
    sku.attributes_json = json.dumps(attrs, ensure_ascii=False)
    new = describe(sku, supplier.id)
    _audit(db, user, "packing", "sku", sku.id, dict(supplier=supplier.id, before=old, after=new))
    db.flush()
    return new


def minimum(db, sku, supplier_id):
    from sqlalchemy import select
    from app.models.entities import SupplierQuote
    quote = db.scalar(select(SupplierQuote).where(SupplierQuote.sku_id == sku.id,
        SupplierQuote.supplier_id == supplier_id).order_by(SupplierQuote.version_no.desc()).limit(1))
    return quote.moq if quote and quote.currency == sku.currency and quote.moq > 0 else sku.moq


def validate_quantity(qty, moq, pack):
    if pack["capacity"] and qty > pack["capacity"]:
        raise ValueError("超出供应商单批产能")
    if qty < moq or qty % pack["multiple"]:
        raise ValueError(f"采购数量须达到起订量 {moq} 件并满足 {pack['multiple']} 件包装倍数")
