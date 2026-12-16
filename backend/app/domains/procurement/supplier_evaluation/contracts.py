"""Request contracts, scope validation, and LangGraph planner schema for Agent 02."""
from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import UserContext
from app.domains.procurement import decision as replenishment_decision, service as procurement_service
from app.models.entities import Listing, SKU, Store, Supplier, Warehouse

TargetStage = Literal["supplier_delivery", "domestic_arrival", "overseas_sellable"]
AnalysisMode = Literal["auto", "quick", "rules"]

FORBIDDEN_EXTRA_KEYS = frozenset({
    "sku_code",
    "store_id",
    "warehouse_id",
    "receiving_warehouse_id",
    "recommendation_id",
    "user",
    "user_id",
    "role",
    "allowed_store_ids",
    "allowed_warehouse_ids",
})


class SupplierEvalInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=False)

    supplier_id: str | None = Field(default=None, min_length=1, max_length=40)
    sku_code: str | None = Field(default=None, min_length=1, max_length=64)
    store_id: str | None = Field(default=None, min_length=1, max_length=40)
    warehouse_id: str | None = Field(default=None, min_length=1, max_length=40)
    receiving_warehouse_id: str | None = Field(default=None, min_length=1, max_length=40)
    recommendation_id: str | None = Field(default=None, min_length=1, max_length=40)
    from_replenishment: bool = False
    required_qty: int | None = Field(default=None, gt=0, le=10_000_000)
    required_delivery_date: date | None = None
    required_days: int | None = Field(default=None, ge=1, le=365)
    target_stage: TargetStage = "overseas_sellable"
    transit_days: int | None = Field(default=None, ge=0, le=90)
    sales_window_days: int = 7
    target_cover_days: int = Field(default=30, ge=1, le=180)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    budget: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    freight_per_unit: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    period_days: int | None = Field(default=None, ge=7, le=730)
    as_of: date | None = None
    analysis_mode: AnalysisMode = "auto"
    question: str | None = Field(default=None, max_length=400)

    @model_validator(mode="after")
    def validate_combinations(self) -> "SupplierEvalInput":
        if self.sku_code:
            self.sku_code = self.sku_code.strip().upper()
        if self.sales_window_days not in {7, 14, 30}:
            raise ValueError("销量窗口仅支持 7、14、30 天")
        if self.required_delivery_date is not None and self.required_days is not None:
            anchor = self.as_of or procurement_service.decision_day()
            expected_days = (self.required_delivery_date - anchor).days
            if expected_days != self.required_days:
                raise ValueError("需要到货日与目标天数不一致，请只填写其中一项或保持一致")
        return self


class SupplierPlannerDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["investigate", "finish"]
    checks: list[str] = Field(default_factory=list, max_length=2)
    focus_supplier_id: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    recommended_scheme_code: str | None = None
    recommendation_reason: str = Field(default="", max_length=240)
    counter_example_note: str = Field(default="", max_length=200)
    inquiry_focus: str = Field(default="", max_length=200)


class SupplierPlannerFinish(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["finish"] = "finish"
    evidence_ids: list[str] = Field(min_length=1)
    recommended_scheme_code: str | None = None
    recommendation_reason: str = Field(default="", max_length=240)
    counter_example_note: str = Field(default="", max_length=200)
    inquiry_focus: str = Field(default="", max_length=200)


class HandoffCheckInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku_code: str = Field(min_length=1, max_length=64)
    supplier_id: str = Field(min_length=1, max_length=40)
    quote_id: str | None = Field(default=None, min_length=1, max_length=40)
    quote_version: int | None = Field(default=None, ge=1)
    qty: int = Field(gt=0, le=10_000_000)
    unit_cost: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    scheme_code: str = Field(default="lowest_cost", min_length=1, max_length=40)
    store_id: str | None = Field(default=None, min_length=1, max_length=40)
    warehouse_id: str | None = Field(default=None, min_length=1, max_length=40)
    receiving_warehouse_id: str | None = Field(default=None, min_length=1, max_length=40)
    recommendation_id: str | None = Field(default=None, min_length=1, max_length=40)
    transit_days: int = Field(default=15, ge=0, le=90)
    sales_window_days: int = 7
    target_cover_days: int = Field(default=30, ge=1, le=180)
    budget: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    plan_hash: str | None = Field(default=None, max_length=64)
    choice_id: str | None = Field(default=None, max_length=64)


def parse_supplier_request(raw: dict[str, Any]) -> SupplierEvalInput:
    """Parse top-level + bounded extra params while forbidding scope overrides inside extra."""
    data = dict(raw or {})
    extra = data.pop("extra", None)
    if extra is not None:
        if not isinstance(extra, dict):
            raise ValueError("extra 必须为对象")
        forbidden = FORBIDDEN_EXTRA_KEYS & set(extra.keys())
        if forbidden:
            raise PermissionError_or_ValueError(forbidden)
        for key, val in extra.items():
            if key in data and data[key] is not None and val is not None and data[key] != val:
                raise ValueError(f"参数 {key} 与 extra 冲突")
            if key not in data or data[key] is None:
                data[key] = val
    # Map legacy/gateway defaults cleanly: only keep fields belonging to SupplierEvalInput.
    allowed_fields = set(SupplierEvalInput.model_fields.keys())
    unknown = set(data.keys()) - allowed_fields - {"mode"}
    if unknown:
        raise ValueError(f"不支持的参数: {', '.join(sorted(unknown))}")
    data.pop("mode", None)
    return SupplierEvalInput.model_validate(data)


def PermissionError_or_ValueError(forbidden: set[str]) -> ValueError:
    return ValueError(f"不可通过 extra 覆盖或注入权限与范围字段: {', '.join(sorted(forbidden))}")


def require_supplier_eval_access(user: UserContext) -> None:
    """Enforce role, module, cost, and money visibility for Agent 02."""
    user.require_roles(["admin", "buyer", "approver"])
    if not (
        user.can_access_module("procurement")
        or (user.role == "approver" and user.can_access_module("ai_workbench"))
    ):
        raise PermissionError("当前岗位无权访问采购供应商评估")
    if not user.can_view_cost or not user.can_view_money:
        raise PermissionError("当前岗位无成本或金额查看权，禁止访问供应商比价与采购金额")


def validate_supplier_scope(
    db: Session,
    user: UserContext,
    req: SupplierEvalInput,
) -> dict[str, Any]:
    """Validate user scope, warehouses, stores, SKU, supplier, and optional Agent 12 context."""
    require_supplier_eval_access(user)

    anchor = req.as_of or procurement_service.decision_day()
    if req.store_id:
        user.require_store_access(req.store_id)
        if not db.get(Store, req.store_id):
            raise ValueError(f"店铺不存在: {req.store_id}")
    if req.warehouse_id:
        user.require_warehouse_access(req.warehouse_id)
        if not db.get(Warehouse, req.warehouse_id):
            raise ValueError(f"仓库不存在: {req.warehouse_id}")
    if req.receiving_warehouse_id:
        user.require_warehouse_access(req.receiving_warehouse_id)
        if not db.get(Warehouse, req.receiving_warehouse_id):
            raise ValueError(f"收货仓不存在: {req.receiving_warehouse_id}")

    all_warehouses = db.scalars(select(Warehouse).where(Warehouse.status == "active").order_by(Warehouse.id)).all()
    authorized_warehouses = [w for w in all_warehouses if user.can_access_warehouse(w.id)]
    if not authorized_warehouses:
        raise PermissionError("当前账号没有可访问的活跃仓库")

    all_stores = db.scalars(select(Store).where(Store.status == "active").order_by(Store.id)).all()
    authorized_stores = [s for s in all_stores if user.can_access_store(s.id)]

    supplier: Supplier | None = None
    if req.supplier_id:
        supplier = db.get(Supplier, req.supplier_id)
        if not supplier:
            raise ValueError(f"供应商不存在: {req.supplier_id}")

    repl_plan: dict[str, Any] | None = None
    sku: SKU | None = None
    rec = None

    if req.recommendation_id or (req.from_replenishment and req.sku_code):
        # Reuse Agent 12 read-only input & demand calculation without creating drafts or modifying DB.
        r_params: dict[str, Any] = {
            "sales_window_days": req.sales_window_days,
            "target_cover_days": req.target_cover_days,
            "transit_days": req.transit_days if req.transit_days is not None else 15,
        }
        if req.recommendation_id:
            r_params["recommendation_id"] = req.recommendation_id
        if req.sku_code:
            r_params["sku_code"] = req.sku_code
        if req.store_id:
            r_params["store_id"] = req.store_id
        if req.warehouse_id:
            r_params["warehouse_id"] = req.warehouse_id
        sku, rec, inputs, scope = replenishment_decision.resolve_inputs(db, user, r_params)
        repl_plan = replenishment_decision.prepare(db, user, inputs, scope)
    elif req.from_replenishment and not req.sku_code:
        raise ValueError("从补货建议带入需求时，请指定 SKU 或补货建议单 ID")

    if req.sku_code and sku is None:
        sku = db.scalar(select(SKU).where(SKU.sku_code == req.sku_code))
        if not sku:
            raise ValueError(f"未找到 SKU: {req.sku_code}")
        visible_store_ids = [s.id for s in authorized_stores if not req.store_id or s.id == req.store_id]
        if not visible_store_ids or not db.scalar(
            select(Listing.id).where(Listing.sku_id == sku.id, Listing.store_id.in_(visible_store_ids)).limit(1)
        ):
            raise PermissionError(f"SKU {sku.sku_code} 不在当前授权店铺范围内")

    effective_store_id = req.store_id or (repl_plan["inputs"]["store_id"] if repl_plan else None)
    effective_warehouse_id = req.warehouse_id or (repl_plan["inputs"]["warehouse_id"] if repl_plan else None)
    effective_receiving_id = req.receiving_warehouse_id or (
        effective_warehouse_id
        if effective_warehouse_id and any(w.id == effective_warehouse_id and w.warehouse_type == "local_cn" for w in authorized_warehouses)
        else (repl_plan["receiving_ids"][0] if repl_plan and repl_plan.get("receiving_ids") and any(w.id == repl_plan["receiving_ids"][0] and w.warehouse_type == "local_cn" for w in authorized_warehouses) else None)
    )
    if effective_receiving_id and not any(w.id == effective_receiving_id for w in authorized_warehouses):
        raise PermissionError("所选收货仓不在授权范围")

    effective_qty = req.required_qty
    qty_source = "user_input" if req.required_qty is not None else None
    if effective_qty is None and repl_plan is not None:
        effective_qty = int(repl_plan["recommended_qty"])
        qty_source = "agent12_recommendation" if req.recommendation_id else "agent12_plan"

    required_days: int | None = req.required_days
    if required_days is None and req.required_delivery_date is not None:
        required_days = (req.required_delivery_date - anchor).days

    if req.transit_days is not None:
        effective_transit_days = req.transit_days
        transit_source = "user_input"
    elif repl_plan is not None:
        effective_transit_days = int(repl_plan["transit_days"])
        transit_source = "agent12_plan"
    elif req.target_stage == "overseas_sellable":
        effective_transit_days = 15
        transit_source = "default_estimate"
    else:
        effective_transit_days = 0
        transit_source = "stage_zero"

    effective_currency = req.currency or (sku.currency if sku else None)

    missing_items: list[str] = []
    if sku is None:
        entry_mode = "overview"
        if req.required_qty is not None or req.required_days is not None or req.required_delivery_date is not None:
            missing_items.append("内部 SKU 编码（请指定 SKU 后再进入采购比价与多方案测算）")
    elif effective_qty is not None and effective_qty > 0:
        entry_mode = "comparison"
        if required_days is None and req.required_delivery_date is None:
            missing_items.append("需要到货日或期望天数（当前未限交期截止日）")
        if effective_receiving_id is None:
            missing_items.append("目标收货仓（未指定收货仓，暂未校验该仓月度采购预算上限）")
    else:
        entry_mode = "sku_partial"
        if effective_qty is None or effective_qty <= 0:
            missing_items.append("采购需求数量（或从 Agent 12 补货建议带入正数建议量）")
        if required_days is None and req.required_delivery_date is None:
            missing_items.append("需要到货日或期望可用天数")
        if effective_receiving_id is None and effective_warehouse_id is None:
            missing_items.append("目标仓 / 收货仓")

    # In overview mode, an explicit warehouse_id filters PO history to that warehouse.
    # In comparison mode, an overseas warehouse_id targets destination/ETA while PO history covers authorized warehouses.
    if effective_warehouse_id and (
        sku is None or any(w.id == effective_warehouse_id and w.warehouse_type == "local_cn" for w in authorized_warehouses)
    ):
        scoped_wh_ids = [effective_warehouse_id]
    else:
        scoped_wh_ids = [w.id for w in authorized_warehouses]

    all_wh_count = len(all_warehouses)
    excluded_warehouse_restricted = len(authorized_warehouses) < all_wh_count

    return {
        "req": req,
        "entry_mode": entry_mode,
        "anchor_date": anchor,
        "sku": sku,
        "supplier": supplier,
        "rec": rec,
        "repl_plan": repl_plan,
        "effective_store_id": effective_store_id,
        "effective_warehouse_id": effective_warehouse_id,
        "effective_receiving_id": effective_receiving_id,
        "effective_qty": effective_qty,
        "qty_source": qty_source,
        "required_days": required_days,
        "effective_transit_days": effective_transit_days,
        "transit_source": transit_source,
        "effective_currency": effective_currency,
        "authorized_warehouses": authorized_warehouses,
        "authorized_stores": authorized_stores,
        "scoped_warehouse_ids": scoped_wh_ids,
        "excluded_warehouse_restricted": excluded_warehouse_restricted,
        "missing_items": missing_items,
        "scoped_user": replace(
            user,
            allowed_warehouse_ids=tuple(w.id for w in authorized_warehouses),
            allowed_store_ids=tuple(s.id for s in authorized_stores),
        ),
    }
