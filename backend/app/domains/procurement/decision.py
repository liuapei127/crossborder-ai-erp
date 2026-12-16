"""Versioned Agent 12 plans. The model has no authority over quantities or purchase actions."""
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
import json

from sqlalchemy import select

from app.core.audit import write_audit_log
from app.models.entities import (
    AIActionDraft, AuditLog, FbaShipmentPlan, FbaShipmentPlanItem, InventoryBalance, Listing, PurchaseOrder, PurchaseOrderItem,
    SalesOrder, SalesOrderItem, Shipment, SKU, Store, Supplier, Warehouse,
)
from .guards import PlanConflict, check_manual_commitments, lock_skus, pending_ai
from .service import compute_replenishment_plan, require_purchasable_sku, require_recommendation_access

VERSION = "coverage-v3-fba"
DEFAULTS = {"sales_window_days": 7, "target_cover_days": 30, "transit_days": 15}


def digest(data):
    return sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def resolve_inputs(db, user, params):
    user.require_roles(["admin", "buyer", "approver"])
    if not user.can_view_cost or not user.can_view_money:
        raise PermissionError("无补货成本查看权")
    rec_id = params.get("recommendation_id")
    rec = require_recommendation_access(db, user, rec_id) if rec_id else None
    code = params.get("sku_code") or (db.get(SKU, rec.sku_id).sku_code if rec else None)
    if not code:
        raise ValueError("请先选择 SKU 或补货建议单")
    sku = db.scalar(select(SKU).where(SKU.sku_code == code))
    if not sku or (rec and rec.sku_id != sku.id):
        raise ValueError("商品不存在或与建议单不匹配")
    wh = params.get("warehouse_id") or (rec.target_warehouse_id if rec else None)
    if rec and wh != rec.target_warehouse_id:
        raise PlanConflict("试算范围与建议单不同，请单独重新诊断")
    saved_store = json.loads(rec.snapshot_json).get("store_id") if rec else None
    store_id = params.get("store_id") or saved_store
    if rec and saved_store != store_id:
        raise PlanConflict("店铺范围与建议单不同，请重新诊断")
    if store_id:
        user.require_store_access(store_id)
    if wh:
        user.require_warehouse_access(wh)
    warehouses = sorted(w for w in db.scalars(select(Warehouse.id))
                        if user.can_access_warehouse(w) and (not wh or w == wh))
    stores = sorted(s for s in db.scalars(select(Store.id))
                    if user.can_access_store(s) and (not store_id or s == store_id))
    if not warehouses or not stores:
        raise PermissionError("没有可用于补货的授权仓库或店铺")
    if not db.scalar(select(Listing.id).where(Listing.store_id.in_(stores), Listing.sku_id == sku.id)):
        raise PermissionError("该 SKU 不在所选授权店铺范围")
    options = {k: params.get(k, getattr(rec, k) if rec else v) for k, v in DEFAULTS.items()}
    inputs = dict(sku_code=sku.sku_code, warehouse_id=wh, store_id=store_id, **options)
    if params.get("historical"):
        if params.get("mode") == "create_draft":
            raise PlanConflict("历史推演仅供查看，请按今天重新诊断")
        inputs["historical"] = True
    scope = dict(stores=stores, warehouses=warehouses)
    return sku, rec, inputs, scope


def accessible(user, scope):
    return (all(user.can_access_warehouse(w) for w in scope["warehouses"])
            and all(user.can_access_store(s) for s in scope["stores"]))


def prepare(db, user, inputs, scope):
    if not accessible(user, scope):
        raise PermissionError("当前授权已不能覆盖原补货范围")
    if not db.scalar(select(Listing.id).join(SKU, SKU.id == Listing.sku_id).where(
            Listing.store_id.in_(scope["stores"]), SKU.sku_code == inputs["sku_code"])):
        raise PermissionError("原补货范围已无有效商品映射")
    # Never broaden the original query when the approver is a global administrator.
    scoped = replace(user, role="buyer", allowed_store_ids=tuple(scope["stores"]),
                     allowed_warehouse_ids=tuple(scope["warehouses"]))
    plan = compute_replenishment_plan(db, user=scoped, **inputs)
    supplier = db.get(Supplier, plan["supplier_id"]) if plan["supplier_id"] else None
    blocks = []
    if not plan["demand_scope"]["resolved"]:
        blocks.extend(plan["data_limitations"][:1])
    if not supplier or supplier.status != "active":
        blocks.append("默认供应商缺失或已停用")
    if not plan["actual_sample_days"] or not plan["sales_window_qty"]:
        blocks.append("缺少有效销量，请人工评估备货")
    if not plan["warehouse_breakdown"] and not any("库存记录" in note for note in blocks):
        blocks.append("缺少库存记录")
    if plan["unit_cost"] <= 0 or not plan["currency"]:
        blocks.append("缺少有效成本或币种")
    for note in plan["data_limitations"]:
        if any(key in note for key in ("销量日期缺失", "数据已过期", "缺少店铺销售日期", "不符", "缺少 ETA", "待审批")):
            blocks.append(note)
    if plan["packing"]["capacity"] and plan["recommended_qty"] > plan["packing"]["capacity"]:
        blocks.append("超出单批产能，请选择其他方案或人工分批")
    if plan["demand_scope"]["resolved"] and not plan["recommended_qty"]:
        blocks.append("当前无需新增采购")
    plan["blocks"] = blocks
    plan["scope"] = scope
    plan["inputs"] = inputs
    plan["formula_version"] = VERSION
    keys = ("formula_version", "demand_scope", "sales_windows", "scope", "inputs", "data_as_of", "decision_date", "sku_id", "sales_window_qty",
            "actual_sample_days", "pending_review_qty", "warehouse_breakdown", "supply_events",
            "supplier_id", "lead_time_days", "unit_cost", "currency", "safety_stock", "moq",
            "recommended_qty", "packing", "receiving_ids", "selling_store_ids", "freshness", "blocks")
    plan["plan_hash"] = digest({key: plan[key] for key in keys})
    return plan


def lock_evidence(db, sku_id, scope):
    """Lock existing evidence after the SKU lock, before reading the authoritative plan."""
    sku = db.get(SKU, sku_id)
    if sku.default_supplier_id:
        db.get(Supplier, sku.default_supplier_id, with_for_update={"read": True}, populate_existing=True)
    transfers = select(FbaShipmentPlanItem.plan_id).where(FbaShipmentPlanItem.sku_id == sku_id)
    orders = select(PurchaseOrderItem.po_id).where(PurchaseOrderItem.sku_id == sku_id)
    sales = select(SalesOrderItem.order_id).where(SalesOrderItem.sku_id == sku_id)
    for model, clause in (
        (Store, Store.id.in_(scope["stores"])),
        (PurchaseOrder, PurchaseOrder.id.in_(orders) & PurchaseOrder.warehouse_id.in_(scope["warehouses"])),
        (SalesOrder, SalesOrder.id.in_(sales) & SalesOrder.store_id.in_(scope["stores"])),
        (FbaShipmentPlan, FbaShipmentPlan.id.in_(transfers) &
            FbaShipmentPlan.to_warehouse_id.in_(scope["warehouses"]) & FbaShipmentPlan.store_id.in_(scope["stores"])),
        (Shipment, (Shipment.sku_id == sku_id) & Shipment.warehouse_id.in_(scope["warehouses"])),
        (InventoryBalance, (InventoryBalance.sku_id == sku_id) & InventoryBalance.warehouse_id.in_(scope["warehouses"])),
    ):
        db.scalars(select(model).where(clause).order_by(model.id)
                   .with_for_update(read=True).execution_options(populate_existing=True)).all()


def request_identity(user, params):
    key = (params.get("request_key") or "").strip()
    if not key or not params.get("plan_hash") or not params.get("receiving_warehouse_id"):
        raise ValueError("请先诊断，确认收货仓并提交计划版本与请求键")
    request_id = "r12-" + digest([user.user_id, key])[:32]
    return request_id, digest({k: v for k, v in params.items() if k != "request_key"})


def replay(db, user, request_id, fingerprint):
    # Also remember retries which originally reused another request's pending draft.
    binding = db.get(AuditLog, request_id)
    if not binding:
        return None
    if binding.user_id != user.user_id or binding.detail != fingerprint:
        raise PlanConflict("请求键已绑定其他参数，请重新诊断")
    draft = db.get(AIActionDraft, binding.resource_id, populate_existing=True)
    payload = json.loads(draft.payload_json)
    if not accessible(user, payload["scope"]) or not user.can_access_warehouse(payload["warehouse_id"]):
        raise PermissionError("无权读取原补货草稿")
    return draft


def bind_request(db, user, request_id, fingerprint, draft):
    log = write_audit_log(db, user_id=user.user_id, action="procurement.draft_request",
                          resource_type="ai_action_draft", resource_id=draft.id, detail=fingerprint)
    log.id = request_id


def prepare_creation(db, user, params, sku, rec, inputs, scope):
    user.require_roles(["admin", "buyer"])
    user.require_action("purchase")
    request_id, fingerprint = request_identity(user, params)
    wh = params["receiving_warehouse_id"]
    user.require_warehouse_access(wh)
    if wh not in scope["warehouses"]:
        raise PlanConflict("收货仓不在本次试算范围，请重新选择试算仓库")
    if not db.get(Warehouse, wh):
        raise ValueError("收货仓不存在")
    lock_skus(db, [sku.id])
    require_purchasable_sku(db, sku.id, sku.currency)
    prior = replay(db, user, request_id, fingerprint)
    if prior:
        return prior
    if rec:
        rec = require_recommendation_access(db, user, rec.id, for_update=True)
    selected = None
    if params.get("adoption"):
        from .offers import Adoption
        selected = Adoption.model_validate(params["adoption"]).model_dump(exclude_none=True)
    for draft, payload in pending_ai(db, {sku.id}):
        other = payload.get("inputs", {}).get("store_id")
        current = inputs.get("store_id")
        if other and current and other != current:
            # Only disjoint markets may coexist. Global or same-market decisions still conflict.
            left, right = db.get(Store, other), db.get(Store, current)
            if left and right and left.marketplace != right.marketplace:
                continue
        if (draft.created_by == user.user_id and payload.get("plan_hash") == params["plan_hash"]
                and (payload.get("selection") or {}).get("adoption") == selected
                and payload.get("warehouse_id") == wh and payload.get("scope") == scope
                and payload.get("source_recommendation_id") == (rec.id if rec else None)):
            bind_request(db, user, request_id, fingerprint, draft)
            return draft
        raise PlanConflict("该商品已有待审批草稿，请先在草稿与审批中复核")
    if rec and (rec.status != "open" or rec.linked_draft_id or rec.linked_po_id):
        raise ValueError("补货建议已被处理，请刷新后重新选择")
    lock_evidence(db, sku.id, scope)
    check_manual_commitments(db, sku.id)
    plan = prepare(db, user, inputs, scope)
    if wh not in plan["receiving_ids"]:
        raise PlanConflict("收货仓与所选站点不匹配")
    if plan["plan_hash"] != params["plan_hash"]:
        raise PlanConflict(f"计划已变化，当前建议 {plan['recommended_qty']} 件，请重新诊断")
    if plan["overdue_qty"] and not params.get("accept_overdue"):
        raise PlanConflict("存在逾期未收供给，请确认不抵扣及重复采购风险后再拟单")
    if selected:
        from .adoption import select_offer
        select_offer(db, user, plan, params, lock=True)
    if plan["blocks"]:
        raise PlanConflict("；".join(plan["blocks"]))
    return plan


def revalidate(db, user, original, adjusted, note):
    if not original.get("plan_hash") or original.get("formula_version") != VERSION:
        raise PlanConflict("历史草稿缺少当前计划版本，请驳回后重新诊断")
    sku_id = original["sku_id"]
    require_purchasable_sku(db, sku_id, original["currency"])
    scope = original["scope"]
    if not accessible(user, scope):
        raise PermissionError("无权复核原始补货范围")
    lock_evidence(db, sku_id, scope)
    check_manual_commitments(db, sku_id)
    current = prepare(db, user, original["inputs"], scope)
    if adjusted["warehouse_id"] != original["warehouse_id"] and adjusted["warehouse_id"] not in current["receiving_ids"]:
        raise ValueError("调整后的收货仓不在站点范围")
    if adjusted["warehouse_id"] not in current["receiving_ids"]:
        raise PlanConflict("收货仓与当前站点不匹配，请重新诊断")
    if current["decision_date"] != original.get("decision_date"):
        raise PlanConflict("决策日期已变化，请驳回旧草稿并按今天重新诊断")
    if current["overdue_qty"] and not original.get("accept_overdue"):
        raise PlanConflict("出现未经确认的逾期供给，请重新诊断")
    if original.get("selection"):
        from .adoption import restore
        restore(db, user, current, original, lock=True)
        if (any(adjusted[k] != original[k] for k in ("ordered_qty", "supplier_id", "warehouse_id"))
                or Decimal(str(adjusted["unit_cost"])) != Decimal(str(original["unit_cost"]))):
            raise PlanConflict("已确认的供应方案不可直接调整，请驳回后重新选方案")
    if (current["plan_hash"] != original["plan_hash"] or current["blocks"]
            or current["sku_id"] != sku_id or current["supplier_id"] != original["supplier_id"]
            or current["recommended_qty"] != original["ordered_qty"]
            or current["unit_cost"] != original["unit_cost"]):
        raise PlanConflict(f"供需或主数据已变化：原建议 {original['ordered_qty']} 件，"
                           f"当前 {current['recommended_qty']} 件。请驳回旧草稿并重新诊断")
    if adjusted["supplier_id"] != original["supplier_id"]:
        raise ValueError("更换供应商需重新核价与确认交期，请驳回后改用人工采购")
    changed_wh = adjusted["warehouse_id"] != original["warehouse_id"]
    if changed_wh and (current["transit_days"] or adjusted["warehouse_id"] not in scope["warehouses"]
                       or not db.get(Warehouse, adjusted["warehouse_id"])):
        raise ValueError("收货仓变化需要重新确认头程，请驳回后重新拟单")
    qty = adjusted["ordered_qty"]
    from .packing import validate_quantity
    validate_quantity(qty, current["moq"], current["packing"])
    if (changed_wh or qty != current["recommended_qty"]
            or Decimal(str(adjusted["unit_cost"])) != Decimal(str(current["unit_cost"]))) and not note.strip():
        raise ValueError("调整采购参数时须填写审批备注")
