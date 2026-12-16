"""Explicit EasyPost carton quotes or flat per-unit rates. Never send on draft or approval."""
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from hashlib import sha256
import re
from decimal import Decimal
import json
from urllib.parse import urlsplit

import httpx
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import select

from app.core.audit import write_audit_log
from app.core.config import settings
from app.models.entities import AuditLog, SKU
from .decision import prepare, resolve_inputs
from .guards import PlanConflict


class QuoteRequest(BaseModel):
    sku_code: str
    store_id: str | None = None
    warehouse_id: str | None = None
    transit_days: int = Field(ge=0, le=90)
    target_cover_days: int = Field(ge=1, le=180)
    sales_window_days: int
    plan_hash: str


class Rate(BaseModel):
    ref: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_./-]+$")
    currency: str
    rate: Decimal = Field(ge=0, le=1000000, decimal_places=6)
    expires: AwareDatetime
    carton_price: Decimal | None = Field(None, gt=0, le=1000000, decimal_places=4)
    carton_units: int | None = Field(None, gt=0)
    signature: str | None = None


@dataclass(frozen=True)
class CartonRate:
    price: Decimal
    units: int

    def total(self, qty):
        return self.price * ((qty + self.units - 1) // self.units)

    def __float__(self):
        return float(self.price / self.units)


def parcel(sku, dest):
    try:
        route_config = json.loads(settings.agent12_easypost_routes)[dest]
        addresses = {field: {"id": route_config[field]} for field in ("from_address", "to_address")}
        if not all(re.fullmatch(r"adr_[a-zA-Z0-9]+", a["id"]) for a in addresses.values()):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise PlanConflict("请配置目的仓对应的 EasyPost 起运和收货地址 ID") from None
    dims = [sku.carton_length_cm, sku.carton_width_cm, sku.carton_height_cm]
    if any(not x or x <= 0 for x in [*dims, sku.carton_weight_kg, sku.carton_qty]):
        raise PlanConflict("请在商品资料补齐装箱数、外箱长宽高和毛重")
    sizes = {k: round(float(v) / 2.54, 4) for k, v in zip(("length", "width", "height"), dims)}
    sizes["weight"] = round(float(sku.carton_weight_kg) * 35.27396195, 4)
    shipment = dict(**addresses, parcel=sizes)
    stamp = sha256(json.dumps([shipment, sku.carton_qty], sort_keys=True).encode()).hexdigest()
    return shipment, stamp


def easypost(sku, query):
    shipment, stamp = parcel(sku, query["destination"])
    response = httpx.post("https://api.easypost.com/beta/rates", json={"shipment": shipment},
                          auth=(settings.agent12_easypost_key, ""), follow_redirects=False, timeout=10)
    response.raise_for_status()
    options = []
    for row in response.json()["rates"]:
        if (row.get("mode") != "production" or row.get("currency") != query["currency"]
                or type(row.get("delivery_days")) is not int
                or not 0 < row["delivery_days"] <= query["transit_days"]):
            continue
        price = Decimal(str(row["rate"]))
        if price.is_finite() and price > 0:
            options.append((price, row["delivery_days"], row["carrier"], row["service"]))
    if not options:
        raise PlanConflict("EasyPost 无符合币种、时效的正式运价，请检查渠道或调整头程天数")
    price, days, carrier, service = min(options)
    ref = re.sub(r"[^a-zA-Z0-9_./-]", "_", f"EasyPost/{carrier}/{service}/{days}d")[:80]
    return Rate(ref=ref, currency=query["currency"], rate=round(price / sku.carton_qty, 6),
                carton_price=price, carton_units=sku.carton_qty, signature=stamp,
                expires=datetime.now(timezone.utc) + timedelta(minutes=15))


def enabled():
    if settings.agent12_easypost_key:
        return bool(settings.agent12_easypost_routes)
    url = urlsplit(settings.agent12_freight_url)
    return url.scheme == "https" and bool(url.hostname) and not url.username


def route(plan, store, dest):
    return dict(sku_code=plan["sku_code"], store_id=store, destination=dest,
                transit_days=plan["transit_days"], currency=plan["currency"])


def request(db, user, body):
    from .watch import require_view
    from .strategy import strategy, StrategyOptions
    require_view(user)
    user.require_roles(["admin", "buyer"])
    user.require_action("purchase")
    if not enabled():
        raise PlanConflict("尚未配置实时报价服务")
    sku, _, inputs, scope = resolve_inputs(db, user, body.model_dump(exclude_none=True))
    plan = prepare(db, user, inputs, scope)
    result = strategy(db, user, sku, plan, None, StrategyOptions())
    if body.plan_hash != plan["plan_hash"] or len(result["forecasts"]) != 1 or len(result["destinations"]) != 1:
        raise PlanConflict("需要最新的单店单仓方案")
    query = route(plan, result["forecasts"][0]["store_id"], result["destinations"][0]["warehouse_id"])
    token = settings.agent12_freight_token
    try:
        if settings.agent12_easypost_key:
            rate = easypost(sku, query)
        else:
            response = httpx.post(settings.agent12_freight_url, json=query, timeout=5, follow_redirects=False,
                                  headers={"Authorization": f"Bearer {token}"} if token else {})
            response.raise_for_status()
            data = response.json()
            rate = Rate.model_validate({k: data[k] for k in ("ref", "currency", "rate", "expires")})
    except PlanConflict:
        raise
    except (httpx.HTTPError, ValueError, KeyError, TypeError, ArithmeticError, AttributeError):
        raise PlanConflict("实时报价请求失败或响应无效，请核对渠道或改用人工报价") from None
    if rate.currency != plan["currency"] or rate.expires <= datetime.now(timezone.utc):
        raise PlanConflict("渠道报价过期或币种不匹配")
    log = write_audit_log(db, user_id=user.user_id, action="procurement.freight_quote", resource_type="sku",
                          resource_id=sku.id, detail=json.dumps(dict(route=query, quote=rate.model_dump(mode="json"))))
    db.flush()
    return log.id


def read_rate(db, key, plan, store, dest):
    data = db.scalar(select(AuditLog.detail).where(AuditLog.id == key,
        AuditLog.action == "procurement.freight_quote", AuditLog.resource_id == plan["sku_id"]))
    saved = json.loads(data) if data else {}
    if saved.get("route") != route(plan, store, dest):
        raise PlanConflict("实时报价与当前线路不符，请重新询价")
    rate = Rate.model_validate(saved["quote"])
    if rate.expires <= datetime.now(timezone.utc):
        raise PlanConflict("实时报价已过期，请重新询价")
    if rate.carton_price is not None:
        if not settings.agent12_easypost_key or parcel(db.get(SKU, plan["sku_id"]), dest)[1] != rate.signature:
            raise PlanConflict("报价渠道、仓库地址或箱规已变，请重新询价")
        return (CartonRate(rate.carton_price, rate.carton_units),
                f"{rate.ref} · {rate.currency} {rate.carton_price}/{rate.carton_units} 件一箱，按批向上取整 · "
                f"本地有效至 {rate.expires.isoformat()}", key)
    return rate.rate, f"实时物流报价 {rate.ref} · 有效至 {rate.expires.isoformat()}", key
