"""Select an existing offer and create linked, unreserved FBA documents in the PO draft transaction."""
from datetime import date, timedelta
from uuid import uuid4

from app.core.audit import write_audit_log
from app.domains.inventory.operations import transfer_conflict
from app.models.entities import FbaShipmentPlan, FbaShipmentPlanItem, SKU, Warehouse
from .guards import PlanConflict
from .offers import Adoption
from .projection import compare_supply
from .strategy import strategy


def select_offer(db, user, plan, params, *, lock=False):
    adoption = Adoption.model_validate(params["adoption"])
    wh = params["receiving_warehouse_id"]
    sku = db.get(SKU, plan["sku_id"])
    report = strategy(db, user, sku, plan, compare_supply(plan), adoption.options, lock=lock)
    pairs = [(o, c) for o in report["offers"] for c in o["cases"] if c["choice_id"] == adoption.choice_id]
    if not pairs:
        raise PlanConflict("所选方案已变化或不可用，请重新诊断并确认报价、库存与时效")
    vendor, case = pairs[0]
    if not case["cost_complete"] or case["comparison"] is None:
        missing = "、".join(c["name"] for c in report["cost_checks"] if not c["ok"])
        raise PlanConflict(f"成本未核实（{missing or '对比成本'}），请补齐后重新比较")
    if wh not in report["receiving"] or (case["transit"] and db.get(Warehouse, wh).warehouse_type != "local_cn"):
        raise PlanConflict("该方案须选用范围内可用的国内中转仓，零头程可直接选匹配的目的仓")
    if case["buffer_gap"] and not adoption.accept_gap:
        raise PlanConflict("方案未达到期末安全库存，请明确确认缺口或更换方案")
    moves = report["routes"][case["route"]]
    ready = [m for m in moves if m["ready"] == 0 and m["ref"] == "国内现货"]
    if adoption.include_transfer and (not ready or not all(m["store_id"] for m in ready)):
        raise PlanConflict("没有可直接调拨的现货或目的仓无法唯一匹配店铺")
    if not case["qty"] or case["qty"] < vendor["moq"] or case["qty"] % vendor["packing"]["multiple"]:
        raise PlanConflict("报价起订量或包装倍数已变化")
    plan.update(packing=vendor["packing"], boxes=case["boxes"], supplier_id=vendor["supplier_id"], supplier_name=vendor["name"], unit_cost=vendor["unit_cost"],
                lead_time_days=vendor["lead_time_days"], moq=vendor["moq"], recommended_qty=case["qty"],
                transit_days=case["transit"], total_lead_time_days=vendor["lead_time_days"] + case["transit"],
                estimated_amount=case["purchase_amount"], blocks=[])
    plan["formula"] = (f"{vendor['name']} 报价 V{vendor['version']} · {case['route']}头程 {case['transit']} 天，"
                       f"计划 {case['order_date']} 起算，{case['label']} {case['qty']} 件 × {plan['currency']} {vendor['unit_cost']:.2f}"
                       f" = {case['purchase_amount']:.2f}，期末安全库存缺口 {case['buffer_gap']} 件。")
    plan["forecast_week"] = sum(r["next_week"] for r in report["forecasts"])
    plan["selection"] = dict(adoption=adoption.model_dump(exclude_none=True),
        vendor={k: v for k, v in vendor.items() if k not in ("cases", "best")},
        cost_checks=report["cost_checks"], rate_source=report["rate_source"], rate_version=report["rate_version"],
        standard_rate=report["standard_rate"], unit_loss=report["unit_loss"],
        case=case, ready=ready, deferred=[m for m in moves if m not in ready],
        transfer_plans=[], receiving_warehouse_id=wh)
    return plan


def restore(db, user, current, original, *, lock=False):
    selection = original.get("selection")
    if selection:
        select_offer(db, user, current, selection, lock=lock)
        for link in selection["transfer_plans"]:
            parent = link["id"][4:].rsplit("-", 1)[0]
            if transfer_conflict(db, link["source"], original["sku_id"], parent_id=parent):
                raise PlanConflict("同仓同商品另有待审批调拨，请核对现货后重新诊断")
            fba = db.get(FbaShipmentPlan, link["id"], with_for_update=lock, populate_existing=True)
            if not fba or fba.plan_no != link["plan_no"] or fba.status != "draft" or len(fba.items) != 1 or (
                    fba.items[0].planned_qty != link["qty"] or fba.items[0].sku_id != original["sku_id"] or
                    fba.from_warehouse_id != link["source"] or fba.to_warehouse_id != link["target"] or
                    fba.store_id != link["store_id"]):
                raise PlanConflict("关联调拨草稿已变化，请驳回后重新选择方案")
    return current


def link_transfers(db, user, draft_id, plan):
    selection = plan.get("selection")
    if not selection or not selection["adoption"]["include_transfer"]:
        return
    for i, move in enumerate(selection["ready"]):
        user.require_store_access(move["store_id"])
        user.require_warehouse_access(move["source"])
        user.require_warehouse_access(move["target"])
        # SKU lock serializes repeat requests. Also account for submitted transfers before reservation.
        if transfer_conflict(db, move["source"], plan["sku_id"], parent_id=draft_id):
            raise PlanConflict("同一来源仓已有该商品的待处理调拨，请先处理原计划")
        fba = FbaShipmentPlan(id=f"a12-{draft_id}-{i}", plan_no=f"TRF-{uuid4().hex[:12].upper()}",
            from_warehouse_id=move["source"], to_warehouse_id=move["target"], store_id=move["store_id"],
            carrier="承运商待确认", channel_code="EXPRESS" if selection["case"]["route"] == "加急" else "STANDARD",
            planned_eta=date.today() + timedelta(days=plan["transit_days"]), status="draft",
            created_by=user.user_id, note=f"Agent 12 · 采购草稿 {draft_id} · 采购通过后单独提交审批",
            items=[FbaShipmentPlanItem(id=uuid4().hex, sku_id=plan["sku_id"], planned_qty=move["qty"])])
        db.add(fba)
        selection["transfer_plans"].append({**move, "id": fba.id, "plan_no": fba.plan_no})
        write_audit_log(db, user_id=user.user_id, action="procurement.transfer_draft_created",
                        resource_type="fba_plan", resource_id=fba.plan_no, detail=draft_id)


def withdraw(db, user, payload):
    for link in (payload.get("selection") or {}).get("transfer_plans", []):
        plan = db.get(FbaShipmentPlan, link["id"], with_for_update=True, populate_existing=True)
        if plan and plan.status == "draft":
            plan.status = "cancelled"
            write_audit_log(db, user_id=user.user_id, action="procurement.transfer_withdrawn",
                            resource_type="fba_plan", resource_id=plan.plan_no, detail="关联采购未通过")


def purchase_terms(original, note):
    choice = original.get("selection")
    if not choice:
        return {"note": note}
    case = choice["case"]
    # An approval records the order today. Schedule its delivery no earlier than the chosen date + lead.
    start = max(date.today(), date.fromisoformat(case["order_date"]))
    due = start + timedelta(days=choice["vendor"]["lead_time_days"])
    ref = f"Agent 12 · {case['label']} · 计划起算 {start} · {case['route']}头程 {case['transit']} 天"
    return {"note": f"{ref} {note}".strip(), "expected_date": due}
