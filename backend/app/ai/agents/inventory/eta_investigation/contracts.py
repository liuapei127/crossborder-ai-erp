"""Strict request validation, scope guardrails, and Qwen planner schemas for Agent 07."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import UserContext
from app.domains.inventory import operations as ops
from app.domains.procurement import markets
from app.models.entities import InventoryBalance, SKU, Shipment, Store, Warehouse

ALLOWED_EXTRA_KEYS = frozenset({
    "shipment_id",
    "shipment_no",
    "carrier",
    "as_of",
    "horizon_days",
    "arrival_buffer_days",
    "daily_demand_override",
    "manual_expedite_rate",
    "manual_expedite_currency",
    "manual_expedite_days",
    "manual_expedite_qty",
    "analysis_mode",
})

FORBIDDEN_EXTRA_KEYS = frozenset({
    "store_id",
    "warehouse_id",
    "sku_code",
    "user",
    "user_id",
    "role",
    "allowed_store_ids",
    "allowed_warehouse_ids",
    "allowed_modules",
    "can_view_money",
    "can_view_cost",
    "receiving_warehouse_id",
})


class LogisticsRiskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku_code: str | None = Field(default=None, min_length=1, max_length=64)
    warehouse_id: str | None = Field(default=None, min_length=1, max_length=40)
    store_id: str | None = Field(default=None, min_length=1, max_length=40)
    sales_window_days: int = Field(default=7)
    question: str | None = Field(default=None, max_length=240)

    shipment_id: str | None = Field(default=None, min_length=1, max_length=64)
    shipment_no: str | None = Field(default=None, min_length=1, max_length=64)
    carrier: str | None = Field(default=None, min_length=1, max_length=64)
    as_of: date | None = None
    horizon_days: int = Field(default=30, ge=7, le=90)
    arrival_buffer_days: int = Field(default=0, ge=0, le=14)
    daily_demand_override: Decimal | None = Field(default=None, gt=0, le=Decimal("100000"))

    manual_expedite_rate: Decimal | None = Field(default=None, gt=0, le=Decimal("1000000"))
    manual_expedite_currency: Literal["USD", "GBP", "EUR", "CNY"] | None = None
    manual_expedite_days: int | None = Field(default=None, ge=1, le=60)
    manual_expedite_qty: int | None = Field(default=None, ge=1, le=1000000)

    analysis_mode: Literal["auto", "rules"] = "auto"

    @field_validator("sku_code", "warehouse_id", "store_id", "shipment_id", "shipment_no", "carrier", mode="before")
    @classmethod
    def _strip_optional(cls, v: Any) -> Any:
        if isinstance(v, str):
            v = v.strip()
            return v or None
        return v

    @field_validator("sales_window_days")
    @classmethod
    def _valid_window(cls, v: int) -> int:
        if v not in (7, 14, 30):
            raise ValueError("销量统计窗口仅支持 7、14 或 30 天")
        return v

    @field_validator("as_of")
    @classmethod
    def _valid_as_of(cls, v: date | None) -> date | None:
        if v is not None and not (date(2020, 1, 1) <= v <= date(2030, 12, 31)):
            raise ValueError("业务日期超出有效范围（2020-01-01 至 2030-12-31）")
        return v

    @model_validator(mode="after")
    def _check_manual_trial(self) -> "LogisticsRiskRequest":
        if self.manual_expedite_rate is not None and self.manual_expedite_currency is None:
            raise ValueError("人工假设加急单价必须同时指定币种（USD/GBP/EUR/CNY）")
        if self.manual_expedite_currency is not None and self.manual_expedite_rate is None:
            raise ValueError("指定人工假设币种时需同时填写人工假设单价")
        return self


class LogisticsPlannerDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["investigate", "finish"]
    checks: list[str] = Field(default_factory=list, max_length=2)
    focus_shipment_no: str | None = None
    evidence_ids: list[str] = Field(default_factory=list, max_length=12)
    recommended_option_code: str | None = None
    recommendation_reason: str = Field(default="", max_length=240)
    risk_highlight: str = Field(default="", max_length=200)
    inquiry_focus: str = Field(default="", max_length=180)


class LogisticsPlannerFinish(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_ids: list[str] = Field(min_length=1, max_length=12)
    recommended_option_code: str | None = None
    recommendation_reason: str = Field(default="", max_length=240)
    risk_highlight: str = Field(default="", max_length=200)
    inquiry_focus: str = Field(default="", max_length=180)


def validate_logistics_extra(extra: dict[str, Any] | None) -> None:
    """Validate raw extra dict at gateway level before merging."""
    if not extra:
        return
    if not isinstance(extra, dict):
        raise ValueError("extra 必须为对象")
    forbidden = set(extra.keys()) & FORBIDDEN_EXTRA_KEYS
    if forbidden:
        raise ValueError(f"附加参数禁止覆盖查询范围或权限字段: {', '.join(sorted(forbidden))}")
    unknown = set(extra.keys()) - ALLOWED_EXTRA_KEYS
    if unknown:
        raise ValueError(f"物流风险分析不支持附加参数: {', '.join(sorted(unknown))}")


def parse_logistics_request(params: dict[str, Any]) -> LogisticsRiskRequest:
    """Parse gateway-merged params into a strictly validated LogisticsRiskRequest."""
    clean: dict[str, Any] = {}
    ignored_defaults = {"target_cover_days", "transit_days", "recommendation_id", "session_id", "mode"}
    for key, val in (params or {}).items():
        if key in ignored_defaults or val is None:
            continue
        if key == "extra":
            if isinstance(val, dict):
                validate_logistics_extra(val)
                for ek, ev in val.items():
                    if ev is not None:
                        clean[ek] = ev
            continue
        clean[key] = val
    return LogisticsRiskRequest.model_validate(clean)


def validate_logistics_scope(
    db: Session,
    user: UserContext,
    req: LogisticsRiskRequest,
) -> dict[str, Any]:
    """Enforce RBAC (module, role, warehouse, store, money) and resolve canonical scope."""
    user.require_module_access("logistics")
    if user.role != "admin" and not user.allowed_warehouse_ids:
        raise PermissionError("当前账号没有授权仓库")

    if (
        req.manual_expedite_rate is not None
        or req.manual_expedite_currency is not None
    ) and not user.can_view_money:
        raise PermissionError("当前岗位无金额权限，不能进行运费假设试算")

    as_of = req.as_of or ops.DEMO_DATE

    warehouse: Warehouse | None = None
    if req.warehouse_id:
        user.require_warehouse_access(req.warehouse_id)
        warehouse = db.get(Warehouse, req.warehouse_id)
        if not warehouse:
            raise ValueError(f"仓库不存在: {req.warehouse_id}")

    store: Store | None = None
    if req.store_id:
        user.require_store_access(req.store_id)
        store = db.get(Store, req.store_id)
        if not store:
            raise ValueError(f"店铺不存在: {req.store_id}")
        if warehouse and warehouse.warehouse_type != "local_cn" and not markets.serves(warehouse, [store]):
            raise PermissionError("所选仓库不服务该店铺站点")

    sku: SKU | None = None
    if req.sku_code:
        sku = db.scalar(select(SKU).where(SKU.sku_code == req.sku_code))
        if not sku:
            raise ValueError(f"未找到 SKU: {req.sku_code}")
        if not req.warehouse_id:
            bal_whs = list(db.scalars(select(InventoryBalance.warehouse_id).where(InventoryBalance.sku_id == sku.id)))
            shp_whs = list(db.scalars(select(Shipment.warehouse_id).where(Shipment.sku_id == sku.id)))
            all_whs = set(bal_whs) | set(shp_whs)
            if all_whs and not any(user.can_access_warehouse(wid) for wid in all_whs):
                raise PermissionError("该 SKU 的库存与货件不在授权仓库范围")

    focus_shipment: Shipment | None = None
    if req.shipment_id or req.shipment_no:
        stmt = select(Shipment)
        if req.shipment_id and req.shipment_no:
            stmt = stmt.where(Shipment.id == req.shipment_id, Shipment.shipment_no == req.shipment_no)
        elif req.shipment_id:
            stmt = stmt.where((Shipment.id == req.shipment_id) | (Shipment.shipment_no == req.shipment_id))
        else:
            stmt = stmt.where(Shipment.shipment_no == req.shipment_no)
        focus_shipment = db.scalar(stmt)
        if not focus_shipment:
            raise ValueError("未找到指定的货件单据")
        user.require_warehouse_access(focus_shipment.warehouse_id)
        bound_store = ops.FBA_SETTLEMENT_STORES.get(focus_shipment.warehouse_id)
        if bound_store:
            user.require_store_access(bound_store)
        if warehouse and focus_shipment.warehouse_id != warehouse.id:
            raise ValueError("指定货件与筛选目的仓不一致")
        if sku and focus_shipment.sku_id != sku.id:
            raise ValueError("指定货件与筛选 SKU 不一致")
        if store and bound_store and bound_store != store.id:
            raise PermissionError("指定货件所属目的仓不属于所选店铺站点")

    authorized_warehouses = [
        w
        for w in db.scalars(select(Warehouse).order_by(Warehouse.id))
        if user.can_access_warehouse(w.id)
    ]
    if store:
        authorized_warehouses = [
            w for w in authorized_warehouses
            if w.warehouse_type == "local_cn" or markets.serves(w, [store])
        ]

    return {
        "as_of": as_of,
        "as_of_is_demo_default": req.as_of is None,
        "req": req,
        "sku_id": sku.id if sku else (focus_shipment.sku_id if focus_shipment else None),
        "sku_code": sku.sku_code if sku else (db.get(SKU, focus_shipment.sku_id).sku_code if focus_shipment else None),
        "warehouse_id": warehouse.id if warehouse else (focus_shipment.warehouse_id if focus_shipment else None),
        "store_id": store.id if store else None,
        "focus_shipment_id": focus_shipment.id if focus_shipment else None,
        "focus_shipment_no": focus_shipment.shipment_no if focus_shipment else None,
        "carrier": req.carrier,
        "authorized_warehouse_ids": [w.id for w in authorized_warehouses],
        "warehouses_by_id": {w.id: w for w in authorized_warehouses},
        "horizon_days": req.horizon_days,
        "arrival_buffer_days": req.arrival_buffer_days,
        "sales_window_days": req.sales_window_days,
    }
