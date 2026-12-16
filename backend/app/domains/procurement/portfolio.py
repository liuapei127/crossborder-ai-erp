"""Currency-separated purchase simulations and outcome tracking. No order mutations."""
from datetime import date, timedelta
from decimal import Decimal
import json
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.models.entities import AIActionDraft, PurchaseOrder, PurchaseOrderItem, SalesOrder, SalesOrderItem, SKU
from . import service
from .decision import accessible, VERSION
from app.domains.inventory.demand import fba_orders, period
from .offers import latest_quotes
from .packing import round_order
from .recovery import _passed


class Budget(BaseModel):
    currency: str = Field(pattern="^[A-Z]{3}$")
    amount: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    store_id: str | None = None
    warehouse_id: str | None = None
    budget_warehouse_id: str | None = Field(None, min_length=1, max_length=40)
    sales_window_days: int = 7
    target_cover_days: int = Field(30, ge=1, le=180)
    transit_days: int = Field(15, ge=0, le=90)


def allocate_budget(db, user, body):
    from .watch import require_view, visible_skus
    require_view(user)
    visible = {s.id for s in visible_skus(db, user)}
    ceiling = None
    receiving = body.budget_warehouse_id or body.warehouse_id
    if receiving:
        from .limits import summary
        ceiling = summary(db, user, receiving, body.currency, service.decision_day())["available"]
    scan = service.scan_replenishment_suggestions(db, user,
        **body.model_dump(exclude={"amount", "currency", "budget_warehouse_id"}))
    allowance = min(body.amount, ceiling) if ceiling is not None else body.amount
    left, rows = allowance, []
    for plan in scan["items"]:
        if plan["currency"] != body.currency or plan["sku_id"] not in visible or not plan["net_shortage"]:
            continue
        gap = plan["net_shortage"]
        picks, issues = [], []
        if plan["freshness"].get("gaps"):
            issues.append("销量日期缺失")
        if plan["freshness"]["status"] in ("missing", "expired"):
            issues.append("销量待更新")
        if plan["overdue_qty"]:
            issues.append("有逾期供给，拟单前须复核")
        if any("不符" in n or "缺少 ETA" in n or "待审批" in n for n in plan["data_limitations"]):
            issues.append("供给待确认")
        vendors = sorted(latest_quotes(db, plan), key=lambda v: (v["unit_cost"], v["lead_time_days"], v["supplier_id"]))
        if not vendors:
            issues.append("无有效报价")
        if not any(i != "有逾期供给，拟单前须复核" for i in issues):
            for vendor in vendors:
                if not gap:
                    break
                pack = vendor["packing"]
                cost = Decimal(str(vendor["unit_cost"]))
                step = pack["multiple"]
                target = round_order(gap, vendor["moq"], step)
                cap = min(int(left // cost), pack["capacity"] or target)
                qty = min(target, cap // step * step)
                if qty < vendor["moq"] or vendor["lead_time_days"] + plan["transit_days"] > (
                        plan["total_lead_time_days"] + plan["target_cover_days"]):
                    continue
                left -= cost * qty
                picks.append(dict(name=vendor["name"], version=vendor["version"], qty=qty,
                                  multiple=step, amount=float(cost * qty), lead_days=vendor["lead_time_days"]))
                gap = max(0, gap - qty)
        rows.append(dict(sku=plan["sku_code"], priority=plan["priority"], need=plan["net_shortage"],
                         orders=picks, unfilled=gap, issues=issues))
    return dict(demo=True, currency=body.currency, available=ceiling, remaining=float(left), spent=float(allowance-left), rows=rows)


def outcomes(db, user, visible):
    """Only compare complete seven-day windows with observed sales on all seven days."""
    today = service.decision_day()
    stmt = (select(PurchaseOrder, PurchaseOrderItem, AIActionDraft)
            .join(PurchaseOrderItem, PurchaseOrderItem.po_id == PurchaseOrder.id)
            .join(AIActionDraft, AIActionDraft.id == PurchaseOrder.source_draft_id)
            .where(PurchaseOrderItem.sku_id.in_(list(visible)),
                   PurchaseOrder.status.in_(("approved", "partially_received", "received", "closed")))
            .order_by(PurchaseOrder.created_at.desc(), PurchaseOrder.id))
    for po, line, draft in db.execute(stmt):
        if not user.can_access_warehouse(po.warehouse_id):
            continue
        payload = json.loads(draft.payload_json)
        if (not payload.get("scope") or not accessible(user, payload["scope"])
                or payload.get("forecast_week") is None or line.sku_id != payload["sku_id"]):
            continue
        start = date.fromisoformat(payload["decision_date"])
        end = start + timedelta(days=7)
        stores = payload.get("selling_store_ids") or payload["scope"]["stores"]
        channel = service.eligible_sales()
        if payload.get("formula_version") == VERSION:
            channel = fba_orders()
        elif payload.get("selection"):
            channel = channel.where(SalesOrder.fulfillment_channel == "fba")
        orders = channel.subquery()
        actual, deviation = None, None
        forecast = payload["forecast_week"]
        scope = payload.get("demand_scope", {})
        if today > end and scope.get("channel") == "fba":
            from .markets import active_stores
            selling = [s for s in active_stores(db, line.sku_id) if s.id in stores]
            through, samples, state, routes, _, units = period(db, line.sku_id, selling, end, 7)
            selected = set(scope["destinations"])
            if (len(selling) == len(stores) and through == end and len(samples[7]) == 7
                    and not state["sync_alerts"]
                    and (scope["staging_only"] or all(selected.intersection(w) for w in routes.values()))):
                actual = units(7, selected or None)
                deviation = actual - forecast
        elif today > end:
            from .markets import covered_dates
            days = covered_dates(db, stores, start + timedelta(days=1), end)
            for sid, day in db.execute(select(orders.c.store_id, orders.c.order_date).distinct().where(
                    orders.c.store_id.in_(stores), orders.c.order_date > start, orders.c.order_date <= end)):
                days[sid].add(day)
            if stores and all(len(days[s]) == 7 for s in stores):
                actual = int(db.scalar(select(func.sum(SalesOrderItem.ordered_qty))
                    .join(orders, orders.c.id == SalesOrderItem.order_id)
                    .where(orders.c.store_id.in_(stores), orders.c.order_date > start, orders.c.order_date <= end,
                           SalesOrderItem.sku_id == line.sku_id, SalesOrderItem.unit_price > 0, SalesOrderItem.ordered_qty > 0)) or 0)
                deviation = actual - forecast
        passed = _passed(db, line.id)
        late = po.status in ("approved", "partially_received") and po.expected_date and po.expected_date < today
        follow = "交期已过" if late else "观察中"
        if not late and today > end:
            follow = ("销量待补齐" if actual is None else
                      "销量偏差较大" if abs(deviation) >= max(1, forecast * .3) else "已复盘")
        yield dict(sku=db.get(SKU, line.sku_id).sku_code, id=po.id, po_no=po.po_no, end=end.isoformat(),
                   forecast=forecast, actual=actual, deviation=deviation, ordered=line.ordered_qty, passed=passed,
                   amount=float(line.ordered_qty * line.unit_cost), currency=po.currency, follow=follow)
