"""Versioned supplier offers on a common demand path, currency and time horizon."""
from datetime import date, timedelta
from decimal import Decimal
from math import isfinite

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.domains.inventory.operations import FBA_SETTLEMENT_STORES
from app.models.entities import SKU, Supplier, SupplierQuote, Warehouse
from .packing import describe
from .decision import digest
from .strategy import StrategyOptions, _compare, _money


class Adoption(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    choice_id: str = Field(pattern="^[a-f0-9]{64}$")
    options: StrategyOptions
    include_transfer: bool = False
    accept_gap: bool = False


def latest_quotes(db, plan, *, lock=False):
    stmt = (select(SupplierQuote, Supplier).join(Supplier, Supplier.id == SupplierQuote.supplier_id)
            .where(SupplierQuote.sku_id == plan["sku_id"])
            .order_by(Supplier.id, SupplierQuote.version_no.desc()).execution_options(populate_existing=True))
    if lock:
        stmt = stmt.with_for_update(read=True)
    sku = db.get(SKU, plan["sku_id"])
    seen = set()
    for q, supplier in db.execute(stmt):
        if supplier.id in seen:
            continue
        seen.add(supplier.id)
        # A superseded quote must never reappear when its replacement is unusable.
        if (supplier.status != "active" or q.currency != plan["currency"] or q.unit_cost <= 0
                or q.moq < 1 or q.lead_time_days < 1):
            continue
        yield dict(packing=describe(sku, supplier.id), supplier_id=supplier.id, name=supplier.name, quote_id=q.id, version=q.version_no,
                   unit_cost=float(q.unit_cost), moq=q.moq, lead_time_days=q.lead_time_days,
                   on_time_pct=float(supplier.on_time_rate * 100), qc_pct=float(supplier.qc_pass_rate * 100))


def compare_offers(db, report, plan, projection, destinations, domestic, routes, loss, options, vendors):
    """Only identifiers of server-computed choices cross the confirmation boundary."""
    end = date.fromisoformat(plan["decision_date"])
    warehouses = db.scalars(select(Warehouse).where(Warehouse.id.in_(plan["receiving_ids"]),
                            Warehouse.status == "active").order_by(Warehouse.id)).all()
    report["receiving"] = [w.id for w in warehouses if w.warehouse_type == "local_cn" or
                            (not plan["transit_days"] and w.id in destinations)]
    for moves in report["routes"].values():
        for move in moves:
            stores = destinations[move["target"]]["stores"]
            bound = FBA_SETTLEMENT_STORES.get(move["target"])
            move["store_id"] = stores[0] if len(stores) == 1 and bound in (None, stores[0]) else None
    offers = []
    for vendor in vendors:
        vendor["base_match"] = all(plan[k] == vendor[k] for k in ("supplier_id", "unit_cost", "lead_time_days", "moq", "packing"))
        simulated = {**plan, **{k: vendor[k] for k in ("moq", "lead_time_days", "unit_cost", "packing")}}
        rows = []
        for name, transit, price in routes:
            if vendor["lead_time_days"] + transit > report["horizon"]:
                continue
            cases, _ = _compare(simulated, projection, destinations, domestic, transit, price, loss, options, name)
            for row in cases:
                if not row["qty"] or row["qty"] < vendor["moq"] or row["qty"] % vendor["packing"]["multiple"]:
                    continue
                if options.budget is not None and row["purchase_amount"] > options.budget:
                    continue
                if vendor["packing"]["capacity"] is not None and row["qty"] > vendor["packing"]["capacity"]:
                    continue
                # Price savings apply only to unmet demand and the safety buffer. Otherwise an
                # arbitrarily large MOQ could win simply by buying unneeded units at a discount.
                discountable = max(0, cases[0]["lost"] + cases[0]["buffer_gap"] - row["lost"] - row["buffer_gap"])
                premium = Decimal(str(vendor["unit_cost"])) - Decimal(str(plan["unit_cost"]))
                delta = premium * (row["qty"] if premium >= 0 else min(row["qty"], discountable))
                row["price_delta"] = _money(delta)
                row["comparison"] = _money(Decimal(str(row["total"])) + delta) if row["total"] is not None else None
                row["order_date"] = (end + timedelta(days=row["delay"])).isoformat()
                row["cost_complete"] = report["cost_complete"] and all(
                    row[k] is not None and isfinite(row[k])
                    for k in ("purchase_amount", "freight", "holding", "loss_cost", "total", "comparison"))
                row["choice_id"] = digest([plan["plan_hash"], vendor, report["rate_version"], report["options"], report["forecasts"],
                    report["destinations"], report["routes"][name], report["rate_source"], report["unit_loss"], row])
                rows.append(row)
        feasible = [i for i, r in enumerate(rows) if r["cost_complete"] and not r["buffer_gap"]
                    and any(c["route"] == r["route"] and not c["qty"] and c["buffer_gap"]
                            for c in report["cases"])]
        best = min(feasible, key=lambda i: (rows[i]["comparison"], rows[i]["lost"], rows[i]["qty"]), default=None)
        offers.append({**vendor, "cases": rows, "best": best, "score": None})
    eligible = [o for o in offers if o["best"] is not None and not report["issues"]]
    if eligible:
        def cost(o):
            return o["cases"][o["best"]]["comparison"]

        floor = min(map(cost, eligible))
        scale = max(1, abs(floor))
        for offer in eligible:
            # Relative cost plus observed supplier performance, not a delivery guarantee.
            price_score = scale / (scale + cost(offer) - floor)
            offer["score"] = round(70 * price_score + .2 * offer["on_time_pct"] + .1 * offer["qc_pct"], 2)
        eligible.sort(key=lambda o: (-o["score"], cost(o), o["supplier_id"]))
    report["offers"] = eligible + [o for o in offers if o["score"] is None]
