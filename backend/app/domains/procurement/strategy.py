"""Read-only simulation. Confirmation always recomputes the selected supplier offer."""
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from app.models.entities import FreightBill, Shipment
from .allocation import allocate, network, split
from .decision import accessible, digest
from . import freight
from .freight import CartonRate
from .packing import round_order, boxes
from .projection import post_arrival_shortage, simulate


class StrategyOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    promo_pct: int = Field(0, ge=-90, le=300)
    promo_days: int = Field(7, ge=1, le=180)
    promo_start: int = Field(1, ge=1, le=365)
    seasonal_pct: int = Field(0, ge=-80, le=200)
    lost_pct: int = Field(0, ge=0, le=100)
    adaptive: bool = False
    lead_deviation: float = Field(0.0, ge=0, le=60)
    budget: float | None = Field(None, ge=0, le=1000000000)
    annual_pct: float = Field(20.0, ge=0, le=100)
    currency: str | None = Field(None, max_length=8)
    unit_loss: float | None = Field(None, ge=0, le=1_000_000)
    rate_id: str | None = Field(None, min_length=1, max_length=40)
    standard_rate: float | None = Field(None, ge=0, le=1_000_000)
    fast_rate: float | None = Field(None, ge=0, le=1_000_000)
    fast_days: int | None = Field(None, ge=0, le=90)

    @model_validator(mode="after")
    def check_pairs(self):
        if self.rate_id and self.standard_rate is not None:
            raise ValueError("实时和人工运价不能同时使用")
        if (self.fast_days is None) != (self.fast_rate is None):
            raise ValueError("请同时填写加急时效与单件运费")
        if not self.currency and any(n is not None for n in (self.standard_rate, self.fast_rate, self.unit_loss, self.budget)):
            raise ValueError("成本参数须指定币种")
        return self


def _price(db, plan, forecasts, destinations, options, *, lock):
    if options.rate_id:
        if len(forecasts) != 1 or len(destinations) != 1:
            raise ValueError("实时报价仅适用于单店单仓")
        return freight.read_rate(db, options.rate_id, plan, forecasts[0]["store_id"], next(iter(destinations)))
    if options.standard_rate is not None:
        return Decimal(str(options.standard_rate)), "人工填报 · 非实时运价", digest(options.model_dump())
    # Do not extrapolate one site's rate across several sites or pool unrelated currencies.
    if len(forecasts) != 1 or len(destinations) != 1:
        return None, "多站点或多仓，请填写适用于本次范围的统一单件运费", None
    store = forecasts[0]
    stmt = (select(FreightBill).join(Shipment, Shipment.shipment_no == FreightBill.shipment_ref)
        .where(FreightBill.store_id == store["store_id"], FreightBill.marketplace == store["market"],
               FreightBill.sku_code == plan["sku_code"], FreightBill.currency == plan["currency"],
               FreightBill.qty > 0, FreightBill.quote_amount > 0,
               FreightBill.status.in_(("booked", "approved_pending_book", "pending_approval")),
               Shipment.warehouse_id.in_(list(destinations)), Shipment.sku_id == plan["sku_id"],
               Shipment.shipment_type == "fba_inbound")
        .order_by(FreightBill.created_at.desc(), FreightBill.id).limit(1))
    bill = db.scalar(stmt.with_for_update(read=True) if lock else stmt)
    if not bill:
        return None, "没有匹配的同币种历史报价，请填写单件运费", None
    version = digest([bill.id, bill.shipment_ref, bill.status, bill.currency, str(bill.quote_amount),
                      bill.qty, bill.channel_code, bill.created_at.isoformat()])
    return bill.quote_amount / bill.qty, f"历史报价 {bill.bill_no} · {bill.channel_code} · 非实时运价", version


def _money(amount):
    return float(amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _purchase_targets(destinations, arrivals, earliest):
    need, deadlines = {}, []
    for wid, r in destinations.items():
        base = simulate(r["available"], r["path"], len(r["path"]), arrivals[wid])
        need[wid] = post_arrival_shortage(base, earliest, r["safety"])
        deadlines.extend(row["day"] for row in base["daily"] if row["day"] >= earliest and row["lost"])
    # No avoidable shortage before this date. A later delivery could lose sales.
    horizon = len(next(iter(destinations.values()))["path"])
    return need, min(deadlines, default=horizon)


def _evaluate(plan, destinations, arrivals, moves, domestic, need, qty, delay, transit, rate, loss, options):
    horizon = plan["total_lead_time_days"] + plan["target_cover_days"]
    arrival = max(1, plan["lead_time_days"] + transit + delay)
    weights = need if sum(need.values()) else {wid: r["demand"] for wid, r in destinations.items()}
    purchases = split(qty, weights)
    details = []
    # Charge domestic stock until dispatched (or horizon), plus transfer and purchase pipeline.
    stock_days = sum((horizon - max(1, ready) + 1) * n for ready, _, _, n in domestic)
    stock_days -= sum((horizon - max(1, m["day"]) + 1) * m["qty"] for m in moves)
    stock_days += qty * max(0, arrival - 1 - delay)
    for wid, row in destinations.items():
        flow = arrivals[wid].copy()
        flow[arrival] += purchases[wid]
        case = simulate(row["available"], row["path"], horizon, flow)
        stock_days += sum(d["available"] for d in case["daily"])
        details.append(dict(warehouse_id=wid, purchase=purchases[wid], lost=case["lost_qty"],
                            first_gap=case["first_gap"], ending=case["ending"],
                            buffer_gap=max(0, row["safety"] - case["ending"])))
    lost = sum(d["lost"] for d in details)
    short = sum(d["buffer_gap"] for d in details)
    transfer = sum(m["qty"] for m in moves)
    unit = Decimal(str(plan["unit_cost"]))
    holding = unit * stock_days * Decimal(str(options.annual_pct)) / 36500
    if isinstance(rate, CartonRate):
        freight = rate.total(qty) + sum(rate.total(m["qty"]) for m in moves)
    else:
        freight = rate * (qty + transfer) if rate is not None else None
    missed = loss * lost if loss is not None else None
    total = None if freight is None or missed is None else _money(freight + missed + holding)
    return dict(qty=qty, delay=delay if qty else None, arrival=arrival if qty else None,
                transfer=transfer, lost=lost, buffer_gap=short, ending=sum(d["ending"] for d in details),
                purchase_amount=_money(unit * qty), holding=_money(holding),
                loss_cost=_money(missed) if missed is not None else None,
                freight=_money(freight) if freight is not None else None, total=total, details=details)


def _compare(plan, projection, destinations, domestic, transit, rate, loss, options, route):
    arrivals, moves = allocate(destinations, domestic, transit)
    earliest = max(1, plan["lead_time_days"] + transit)
    need, deadline = _purchase_targets(destinations, arrivals, earliest)
    gap = sum(need.values())
    multiple = plan["packing"]["multiple"]
    target = round_order(gap, plan["moq"], multiple)
    coverage = round_order(plan["net_shortage"], plan["moq"], multiple)
    daily = round_order(projection["shadow_shortage"], plan["moq"], multiple) if projection else None
    candidates = {0: ["不增购"]}
    for qty, name in ((coverage, "覆盖公式"), (daily, "按日缺口"), (target, "预测补货")):
        if qty is not None:
            candidates.setdefault(qty, []).append(name)
    cases = []
    for qty, names in candidates.items():
        delays = [0]
        if qty and deadline > earliest:
            delays.append(deadline - earliest)
        for delay in delays:
            item = _evaluate(plan, destinations, arrivals, moves, domestic, need, qty,
                             delay, transit, rate, loss, options)
            cases.append({**item, "boxes": boxes(plan["packing"], qty), "route": route, "transit": transit, "label": " / ".join(names)})
    return cases, moves


def strategy(db, user, sku, plan, projection, options, *, lock=False):
    user.require_roles(["admin", "buyer", "approver"])
    if not user.can_view_cost or not user.can_view_money or not accessible(user, plan["scope"]):
        raise PermissionError("无权试算本次补货成本")
    if options.currency and options.currency != plan["currency"]:
        raise ValueError("试算币种必须与 SKU 一致")
    if options.promo_pct and options.promo_start > plan["total_lead_time_days"] + plan["target_cover_days"]:
        raise ValueError("活动开始日超出推演范围")
    if options.fast_days is not None and options.fast_days >= plan["transit_days"]:
        raise ValueError("加急时效须短于当前头程")
    horizon = plan["total_lead_time_days"] + plan["target_cover_days"]
    end = date.fromisoformat(plan["data_as_of"])
    forecasts, destinations, domestic, issues = network(db, plan, end, horizon, options)
    # Archived samples may be explored separately, but never used to authorize a purchase.
    issues.extend(b for b in plan["blocks"] if b != "当前无需新增采购" and not b.startswith("超出单批产能")
                  and not (plan["historical"] and "数据已过期" in b))
    if any(f["currency"] != plan["currency"] for f in forecasts):
        issues.append("店铺与 SKU 币种不一致，请按币种分别试算")
    from .offers import compare_offers, latest_quotes
    vendors = list(latest_quotes(db, plan, lock=lock))
    rate, source, version = _price(db, plan, forecasts, destinations, options, lock=lock)
    loss = (Decimal(str(options.unit_loss)) if options.unit_loss is not None else
            sku.sale_price - sku.unit_cost if sku.sale_price and sku.sale_price > sku.unit_cost else None)
    checks = [
        ("采购单价", bool(vendors) and plan["unit_cost"] > 0, f"{len(vendors)} 家有效报价，需有商品基准成本"),
        ("币种", bool(plan["currency"]) and all(f["currency"] == plan["currency"] for f in forecasts), plan["currency"]),
        ("常规运费", rate is not None, source),
        ("缺货损失", loss is not None, "人工填报" if options.unit_loss is not None else "按售价减进价估算"),
        ("年持有费率", options.annual_pct is not None, f"{options.annual_pct:g}%"),
    ]
    if options.fast_days is not None:
        checks.append(("加急运费", options.fast_rate is not None, "人工填报"))
    report = dict(live_enabled=freight.enabled(), cost_checks=[dict(name=name, ok=ok, source=detail) for name, ok, detail in checks],
                  cost_complete=all(ok for _, ok, _ in checks), rate_version=version,
                  version="forecast-v1", options=options.model_dump(exclude_none=True),
                  horizon=horizon, forecasts=forecasts, issues=list(dict.fromkeys(issues)),
                  demand=sum(f.get("qty", 0) for f in forecasts) if forecasts and all("qty" in f for f in forecasts) else None,
                  destinations=[{k: v for k, v in r.items() if k not in {"path", "arrivals"}}
                                | {"confirmed": sum(r["arrivals"].values())} for r in destinations.values()],
                  domestic=sum(n for _, _, _, n in domestic), routes={}, cases=[], best=None, offers=[], receiving=[],
                  standard_rate=float(rate) if rate is not None else None, rate_source=source,
                  unit_loss=float(loss) if loss is not None else None, currency=plan["currency"])
    # Unresolved routes or incomplete demand must never yield a partial optimum.
    if issues or not destinations:
        return report
    routes = [("常规", plan["transit_days"], rate)]
    if options.fast_days is not None:
        routes.append(("加急", options.fast_days, Decimal(str(options.fast_rate))))
    for name, transit, price in routes:
        cases, moves = _compare(plan, projection, destinations, domestic, transit, price, loss, options, name)
        report["routes"][name] = moves
        report["cases"].extend(cases)
    if rate is None:
        report["issues"].append(source)
    if loss is None:
        report["issues"].append("无可用单件损失估值，请填写缺货损失")
    if not vendors:
        report["issues"].append("缺少同币种有效采购单价，请补录供应商报价")
    compare_offers(db, report, plan, projection, destinations, domestic, routes, loss, options, vendors)
    if options.budget is not None and not any(o["cases"] for o in report["offers"]):
        report["issues"].append("预算或单批产能内无整单可选，请查看分单试算")
    if report["issues"]:
        return report
    feasible = [i for i, c in enumerate(report["cases"]) if c["buffer_gap"] == 0 and
                (options.budget is None or c["purchase_amount"] <= options.budget) and
                (not plan["packing"]["capacity"] or c["qty"] <= plan["packing"]["capacity"])]
    if not feasible:
        report["issues"].append("当前方案均无法满足期末安全库存")
        return report
    best = min(feasible, key=lambda i: tuple(report["cases"][i][k] for k in ("total", "lost", "qty")))
    report["best"] = best
    choice = report["cases"][best]
    baseline = next(c for c in report["cases"] if "覆盖公式" in c["label"])
    report["saving"] = _money(Decimal(str(baseline["total"])) - Decimal(str(choice["total"])))
    report["order_date"] = (date.fromisoformat(plan["decision_date"]) + timedelta(days=choice["delay"])).isoformat() if choice["qty"] else None
    return report
