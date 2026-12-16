"""Permission-aware Break-Even ACOS (reusing Agent 08 profit口径) and Inventory/ETA linkage."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import UserContext
from app.domains.finance_rma import profit as profit_mod
from app.domains.inventory import demand
from app.domains.procurement import service as procurement
from app.domains.sales_ads import service as svc
from app.models.entities import InventoryBalance, SKU, SalesOrder, SalesOrderItem, Shipment

DEMO_TODAY = date(2026, 12, 11)
BREAK_EVEN_FORMULA = (
    "盈亏平衡 ACOS = 广告前贡献利润 / 销售净收入 × 100% "
    "= (销售净收入 - COGS - 平台费 - 退款) / 销售净收入 × 100% "
    "= (已扣广告贡献利润 + 账本广告费) / 销售净收入 × 100%"
)


def can_view_profit_detail(user: UserContext) -> bool:
    """Ads specialists and operators must NEVER see cost or profit details."""
    return (
        user.can_view_cost
        and user.can_view_money
        and (user.can_access_module("finance") or user.role in {"admin", "approver", "pm"})
    )


def can_view_inventory_detail(user: UserContext, warehouse_id: str | None = None) -> bool:
    if user.role != "admin" and not user.allowed_warehouse_ids:
        return False
    if warehouse_id and not user.can_access_warehouse(warehouse_id):
        return False
    return True


def compute_break_even_map(
    db: Session,
    user: UserContext,
    campaigns: list[dict[str, Any]],
    *,
    days: int = 7,
    as_of: date | None = None,
) -> tuple[str, dict[tuple[str, str, str], dict[str, Any]]]:
    """
    Compute break-even ACOS per (store_id, sku_code, currency) using Agent 08's
    compute_profit_breakdown. Strictly strips all profit/cost numbers if user lacks access.
    """
    keys = sorted({(c["store_id"], c["sku_code"], c["currency"]) for c in campaigns})
    if not can_view_profit_detail(user):
        restricted: dict[tuple[str, str, str], dict[str, Any]] = {}
        for sid, code, curr in keys:
            restricted[(sid, code, curr)] = {
                "sku_code": code,
                "store_id": sid,
                "currency": curr,
                "visibility": "restricted",
                "status": "restricted",
                "revenue": None,
                "cogs": None,
                "platform_fee": None,
                "refund": None,
                "booked_ad_spend": None,
                "booked_contribution_profit": None,
                "pre_ad_contribution_profit": None,
                "break_even_acos_pct": None,
                "actual_acos_pct": None,
                "acos_headroom_pct": None,
                "profitable_under_pre_ad": None,
                "formula": BREAK_EVEN_FORMULA,
                "assumptions": [],
                "excluded_costs": list(profit_mod.EXCLUDED),
                "scope_note": "当前岗位无成本与贡献利润明细权限，已隐藏盈亏平衡 ACOS 估算，仅基于广告效率和库存约束分析。",
                "gaps": ["成本与利润明细受岗位权限限制，未参与本次计算"],
            }
        return "restricted", restricted

    # Query profit breakdown grouped by unique (store_id, currency)
    profit_by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    store_curr_pairs = sorted({(sid, curr) for sid, _, curr in keys})
    for sid, curr in store_curr_pairs:
        try:
            pb = profit_mod.compute_profit_breakdown(
                db, user=user, days=days, store_id=sid, currency=curr, as_of=as_of
            )
        except (PermissionError, ValueError):
            continue
        for item in pb.get("items", []):
            profit_by_key[(item["store_id"], item["sku_code"], item["currency"])] = item

    # Map campaign ad date range & aggregate ad spend by (store, sku, currency)
    camp_range_by_key: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    camp_acos_by_key: dict[tuple[str, str, str], list[float]] = defaultdict(list)
    for c in campaigns:
        k = (c["store_id"], c["sku_code"], c["currency"])
        if c.get("date_range"):
            camp_range_by_key[k].add(c["date_range"])
        if c.get("acos_pct") is not None:
            camp_acos_by_key[k].append(c["acos_pct"])

    result: dict[tuple[str, str, str], dict[str, Any]] = {}
    for sid, code, curr in keys:
        item = profit_by_key.get((sid, code, curr))
        if not item:
            result[(sid, code, curr)] = {
                "sku_code": code,
                "store_id": sid,
                "currency": curr,
                "visibility": "visible",
                "status": "unavailable",
                "revenue": None,
                "cogs": None,
                "platform_fee": None,
                "refund": None,
                "booked_ad_spend": None,
                "booked_contribution_profit": None,
                "pre_ad_contribution_profit": None,
                "break_even_acos_pct": None,
                "actual_acos_pct": None,
                "acos_headroom_pct": None,
                "profitable_under_pre_ad": None,
                "formula": BREAK_EVEN_FORMULA,
                "assumptions": [],
                "excluded_costs": list(profit_mod.EXCLUDED),
                "scope_note": f"未查到 {code} 在 {sid}（{curr}）近 {days} 天的财务入账流水，无法估算盈亏平衡 ACOS。",
                "gaps": ["缺少同店铺、同币种、同周期财务流水，未做盈亏平衡估算"],
            }
            continue

        cur_period = item["periods"]["current"]
        revenue = Decimal(cur_period["revenue"])
        cogs = Decimal(cur_period["cogs"])
        platform_fee = Decimal(cur_period["platform_fee"])
        booked_ad_spend = Decimal(cur_period["ad_spend"])
        refund = Decimal(cur_period["refund"])
        booked_contrib = Decimal(str(item["contribution_profit"]))
        # Pre-ad contribution profit MUST add back booked ad spend rather than using post-ad profit!
        pre_ad_profit = revenue - cogs - platform_fee - refund

        gaps: list[str] = []
        issues = list(item.get("issues") or [])
        missing_cost_or_fee = any("本期缺少" in i or "本期无收入" in i or "本期无入账" in i for i in issues)
        if missing_cost_or_fee:
            gaps.extend(i for i in issues if "本期" in i)
        if revenue <= 0:
            gaps.append("本期销售净收入为 0，分母为零无法计算盈亏平衡 ACOS")

        # Check date alignment between profit period and ad fact period
        ad_ranges = camp_range_by_key.get((sid, code, curr), set())
        profit_range = item.get("recent_range")
        if ad_ranges and profit_range and profit_range not in ad_ranges:
            gaps.append(
                f"财务周期（{profit_range}）与广告周期（{' / '.join(sorted(ad_ranges))}）不一致，口径不可直接比对"
            )

        # If critical gaps prevent comparability, refuse to emit a misleading estimate
        blocking = missing_cost_or_fee or revenue <= 0 or (
            ad_ranges and profit_range and profit_range not in ad_ranges
        )
        if blocking:
            result[(sid, code, curr)] = {
                "sku_code": code,
                "store_id": sid,
                "currency": curr,
                "visibility": "visible",
                "status": "unavailable",
                "revenue": float(revenue),
                "cogs": float(cogs),
                "platform_fee": float(platform_fee),
                "refund": float(refund),
                "booked_ad_spend": float(booked_ad_spend),
                "booked_contribution_profit": float(booked_contrib),
                "pre_ad_contribution_profit": None,
                "break_even_acos_pct": None,
                "actual_acos_pct": None,
                "acos_headroom_pct": None,
                "profitable_under_pre_ad": None,
                "formula": BREAK_EVEN_FORMULA,
                "assumptions": [
                    "仅在同店铺、同币种、同周期且成本/平台费完整匹配时估算盈亏平衡 ACOS。"
                ],
                "excluded_costs": list(profit_mod.EXCLUDED),
                "scope_note": f"{code}（{sid}/{curr}）财务与广告归因范围或成本存在缺口，暂不估算盈亏平衡 ACOS。",
                "gaps": gaps,
            }
            continue

        # Soft warnings (e.g., partial days or settlement delay) do not block pre-ad ratio but MUST be surfaced
        soft_gaps = [i for i in issues if "本期" in i or "两天" in i or "截止日" in i]
        if pre_ad_profit <= 0:
            be_acos = 0.0
            soft_gaps.append(
                f"广告前贡献利润为 {float(pre_ad_profit):.2f} {curr}（<= 0），当前即便零广告花费也无正向贡献空间。"
            )
        else:
            be_acos = float(round(pre_ad_profit * Decimal("100") / revenue, 2))

        result[(sid, code, curr)] = {
            "sku_code": code,
            "store_id": sid,
            "currency": curr,
            "visibility": "visible",
            "status": "estimated",
            "revenue": float(revenue),
            "cogs": float(cogs),
            "platform_fee": float(platform_fee),
            "refund": float(refund),
            "booked_ad_spend": float(booked_ad_spend),
            "booked_contribution_profit": float(booked_contrib),
            "pre_ad_contribution_profit": float(pre_ad_profit),
            "break_even_acos_pct": be_acos,
            "actual_acos_pct": None,  # populated per-campaign when attached
            "acos_headroom_pct": None,
            "profitable_under_pre_ad": None,
            "formula": BREAK_EVEN_FORMULA,
            "assumptions": [
                "广告前贡献利润按已扣广告贡献利润加回账本广告费计算（不直接拿已扣广告利润当广告前空间）",
                "假设广告归因订单与该 SKU 全店订单的毛利结构及退款率近似",
                "单活动 ACOS 仅衡量广告归因销售，SKU 账本销售包含自然与广告合计，跨活动并行时须结合 TACOS 复核",
            ],
            "excluded_costs": list(profit_mod.EXCLUDED),
            "scope_note": (
                f"适用范围：{sid} · {code} · {curr} · {profit_range}（{days} 天）；"
                f"广告前贡献利润 {float(pre_ad_profit):.2f} / 销售净收入 {float(revenue):.2f} = 盈亏平衡 ACOS {be_acos:.2f}%。"
            ),
            "gaps": soft_gaps,
        }

    return "visible", result


def attach_campaign_break_even(base_be: dict[str, Any], actual_acos_pct: float | None) -> dict[str, Any]:
    """Attach campaign-specific actual ACOS & headroom to a copy of the SKU break-even estimate."""
    out = dict(base_be)
    if out["status"] != "estimated":
        return out
    be = out["break_even_acos_pct"]
    out["actual_acos_pct"] = actual_acos_pct
    if actual_acos_pct is not None and be is not None:
        headroom = round(be - actual_acos_pct, 2)
        out["acos_headroom_pct"] = headroom
        out["profitable_under_pre_ad"] = (out["pre_ad_contribution_profit"] or 0) > 0 and actual_acos_pct <= be
    return out


def _is_inventory_stale(updated_at: datetime | None, ref_today: date) -> tuple[bool, str | None]:
    if updated_at is None:
        return True, "库存余额缺少更新时间，视为过期数据，请先核对仓内实存。"
    ts = updated_at if updated_at.tzinfo is not None else updated_at.replace(tzinfo=timezone.utc)
    now_utc = datetime.now(timezone.utc)
    if settings.demo_mode:
        # Demo data seeded on DEMO_TODAY or freshly initialized today is fresh; older dates are stale.
        days_before_demo = (ref_today - ts.date()).days
        days_before_now = (now_utc - ts).total_seconds() / 86400.0
        if days_before_demo > 2:
            return True, f"库存快照更新时间 {ts.date()} 距演示基准日 {ref_today} 已超过 {days_before_demo} 天，库存数据已过期。"
        if ts.date() not in (ref_today, svc.DEMO_END) and days_before_now > 3.0:
            return True, f"库存快照更新时间 {ts.date()} 已超过 3 天未刷新，库存数据可能过期。"
        return False, None
    days_old = (now_utc - ts).total_seconds() / 86400.0
    if days_old > 2.0:
        return True, f"库存快照更新时间 {ts.date()} 已超过 2 天未刷新，存在数据过期风险。"
    return False, None


def compute_inventory_map(
    db: Session,
    user: UserContext,
    campaigns: list[dict[str, Any]],
    *,
    end_date: date,
) -> tuple[str, dict[tuple[str, str], dict[str, Any]]]:
    """
    Compute permission-scoped FBA stock, inbound ETA, stale detection, and
    current stock risk vs historical stockout separation per (store_id, sku_id).
    """
    ref_today = DEMO_TODAY if settings.demo_mode else date.today()
    decision = procurement.decision_day()
    window = campaigns[0].get("sales_window_days", 7) if campaigns else 7
    targets = {
        (c["store_id"], c["sku_id"]): (c["sku_code"], c["marketplace"])
        for c in campaigns
    }
    if not targets:
        return ("visible" if can_view_inventory_detail(user) else "restricted"), {}

    sku_ids = sorted({sku_id for _, sku_id in targets})
    store_ids = sorted({sid for sid, _ in targets})

    # Query 14-day daily sales per (store_id, sku_id, order_date) to compute 7d avg & detect historical zero-sales gaps
    sales_start = end_date - timedelta(days=13)
    sales_rows = db.execute(
        select(
            SalesOrder.store_id,
            SalesOrderItem.sku_id,
            SalesOrder.order_date,
            func.sum(SalesOrderItem.ordered_qty),
        )
        .join(SalesOrderItem, SalesOrderItem.order_id == SalesOrder.id)
        .where(
            SalesOrder.store_id.in_(store_ids),
            SalesOrderItem.sku_id.in_(sku_ids),
            SalesOrder.order_date.between(sales_start, end_date),
            SalesOrder.id.in_(demand.fba_orders().with_only_columns(SalesOrder.id)),
            *demand.positive_lines(),
        )
        .group_by(SalesOrder.store_id, SalesOrderItem.sku_id, SalesOrder.order_date)
    ).all()

    daily_qty: dict[tuple[str, str], dict[date, int]] = defaultdict(dict)
    latest_sale_date: dict[tuple[str, str], date] = {}
    for sid, skuid, odate, qty in sales_rows:
        q_int = int(qty or 0)
        daily_qty[(sid, skuid)][odate] = q_int
        prev_d = latest_sale_date.get((sid, skuid))
        if prev_d is None or odate > prev_d:
            latest_sale_date[(sid, skuid)] = odate

    # Load authorized balances & open FBA inbound shipments
    balances = {
        (b.warehouse_id, b.sku_id): b
        for b in db.scalars(select(InventoryBalance).where(InventoryBalance.sku_id.in_(sku_ids)))
        if user.can_access_warehouse(b.warehouse_id)
    }
    open_shipments: dict[tuple[str, str], list[Shipment]] = defaultdict(list)
    for sh in db.scalars(
        select(Shipment).where(
            Shipment.sku_id.in_(sku_ids),
            Shipment.shipment_type == "fba_inbound",
            Shipment.status != "delivered",
        )
    ):
        if user.can_access_warehouse(sh.warehouse_id):
            open_shipments[(sh.warehouse_id, sh.sku_id)].append(sh)

    any_visible = False
    result: dict[tuple[str, str], dict[str, Any]] = {}
    for (sid, sku_id), (code, market) in sorted(targets.items()):
        wh_id, fact = demand.ad_destination(db, user, sid, sku_id, decision, window)
        if not wh_id or not can_view_inventory_detail(user, wh_id):
            result[(sid, sku_id)] = {
                "sku_code": code,
                "store_id": sid,
                "warehouse_id": wh_id,
                "visibility": "restricted",
                "available": None,
                "on_hand": None,
                "reserved": None,
                "damaged": None,
                "inspection_hold": None,
                "avg_daily_sales": None,
                "fba_cover_days": None,
                "inbound": None,
                "inbound_eta": None,
                "timely_inbound": None,
                "projected_cover_days": None,
                "stockout_gap_days": None,
                "delayed_shipments": [],
                "domestic_available": None,
                "is_stale": False,
                "stale_reason": None,
                "updated_at": None,
                "current_stock_risk": "unknown",
                "historical_stockout_detected": False,
                "historical_stockout_note": None,
                "allow_scale_up": False,
                "summary_note": f"当前账号无目标 FBA 仓（{wh_id}）查看权限，无法校验库存覆盖，禁止盲目加投。",
            }
            continue

        any_visible = True
        rate = fact["rate"] if fact["observed"] == window else None
        avg_daily = round(float(rate), 2) if rate is not None else None
        bal = balances.get((wh_id, sku_id))
        cn_bal = balances.get(("wh-sz-cn", sku_id))
        domestic_avail = cn_bal.available if cn_bal is not None else None

        # Check historical zero-sale gaps (prior days before the last 2 days)
        day_map = daily_qty.get((sid, sku_id), {})
        total_14d = sum(day_map.values())
        hist_zero_streak = 0
        max_hist_streak = 0
        for offset in range(13, 1, -1):
            d_check = end_date - timedelta(days=offset)
            if day_map.get(d_check, 0) == 0:
                hist_zero_streak += 1
                max_hist_streak = max(max_hist_streak, hist_zero_streak)
            else:
                hist_zero_streak = 0
        hist_stockout = total_14d > 0 and max_hist_streak >= 2
        hist_note = (
            f"近 14 天历史期间曾出现连续 {max_hist_streak} 天零销量（疑似历史断货或停售波动），"
            "已与当前现货覆盖严格区分，不将历史断货误判为当前库存状态。"
            if hist_stockout
            else "近 14 天未检测到连续多日历史断货空档。"
        )

        if bal is None:
            result[(sid, sku_id)] = {
                "sku_code": code,
                "store_id": sid,
                "warehouse_id": wh_id,
                "visibility": "missing",
                "available": None,
                "on_hand": None,
                "reserved": None,
                "damaged": None,
                "inspection_hold": None,
                "avg_daily_sales": avg_daily,
                "fba_cover_days": None,
                "inbound": None,
                "inbound_eta": None,
                "timely_inbound": None,
                "projected_cover_days": None,
                "stockout_gap_days": None,
                "delayed_shipments": [],
                "domestic_available": domestic_avail,
                "is_stale": True,
                "stale_reason": f"未找到 {wh_id} 仓 {code} 的库存余额记录，无法确认可售天数。",
                "updated_at": None,
                "current_stock_risk": "unknown",
                "historical_stockout_detected": hist_stockout,
                "historical_stockout_note": hist_note,
                "allow_scale_up": False,
                "summary_note": f"缺少 {wh_id} 仓库存记录（不按 0 处理），放量已拦截。",
            }
            continue

        available = bal.available
        cover_days = svc.ratio(available * window, fact["qty"]) if rate else None

        stale, stale_reason = _is_inventory_stale(bal.updated_at, ref_today)
        last_sale = latest_sale_date.get((sid, sku_id))
        if last_sale and (end_date - last_sale).days > 2 and not stale:
            stale = True
            stale_reason = f"该 SKU 最近订单日期为 {last_sale}（滞后当前周期截止日 {(end_date - last_sale).days} 天），日均销量与覆盖天数可能失真。"

        # Evaluate inbound & ETA
        ship_list = open_shipments.get((wh_id, sku_id), [])
        delayed_nos = [s.shipment_no for s in ship_list if s.status == "delayed"]
        eta_date = bal.inbound_eta
        if eta_date is None and ship_list:
            etas = [s.estimated_eta for s in ship_list if s.estimated_eta is not None]
            eta_date = min(etas) if etas else None

        timing = demand.arrival(decision, eta_date, available, rate)
        stockout_gap = timing["stockout_gap_days"] if bal.inbound > 0 else None
        timely_inbound = bal.inbound if stockout_gap == 0 and timing["eta_days"] * rate < available else 0
        projected_cover = svc.ratio((available + timely_inbound) * window, fact["qty"]) if rate else None

        if available == 0 or (cover_days is not None and cover_days < 7):
            risk = "critical"
        elif cover_days is not None and cover_days < 14:
            risk = "low"
        elif bal.avg_age_days >= 90 or (cover_days is not None and cover_days >= 120):
            risk = "slow_moving"
        elif cover_days is not None:
            risk = "healthy"
        else:
            risk = "unknown"

        allow_scale = (
            not stale
            and risk in ("healthy", "slow_moving")
            and projected_cover is not None
            and projected_cover >= 14
        )

        parts = [
            f"FBA 仓 {wh_id} 当前可售 {available} 件（on_hand={bal.on_hand} - reserved={bal.reserved} - damaged={bal.damaged} - hold={bal.inspection_hold}）",
            f"销量截至 {fact['through'] or '待核'}，决策 {decision}，到仓当日可售假设",
            f"近 {window} 天 FBA 日均销量 {avg_daily} 件，当前可售覆盖 {cover_days} 天" if cover_days is not None else
            "覆盖待核：" + ("、".join(fact["issues"]) or "无完整有效销量"),
        ]
        if bal.inbound > 0:
            eta_str = str(eta_date) if eta_date else "ETA 待定"
            parts.append(f"在途 {bal.inbound} 件（预计到仓 {eta_str}，售罄前预计可入库 {timely_inbound} 件）")
        if stockout_gap and stockout_gap > 0:
            parts.append(f"预计到仓前存在约 {stockout_gap} 天断货缺口")
        if delayed_nos:
            parts.append(f"含延误货件 {'、'.join(delayed_nos)}")
        if domestic_avail is not None:
            parts.append(f"国内中转仓另有可售 {domestic_avail} 件（不计入 FBA 现货覆盖）")
        if stale and stale_reason:
            parts.append(f"【过期提醒】{stale_reason}")

        result[(sid, sku_id)] = {
            "sku_code": code,
            "store_id": sid,
            "warehouse_id": wh_id,
            "visibility": "visible",
            **timing,
            "sales_through": fact["through"],
            "sales_window_days": window,
            "available": available,
            "on_hand": bal.on_hand,
            "reserved": bal.reserved,
            "damaged": bal.damaged,
            "inspection_hold": bal.inspection_hold,
            "avg_daily_sales": avg_daily,
            "fba_cover_days": cover_days,
            "inbound": bal.inbound,
            "inbound_eta": str(eta_date) if eta_date else None,
            "timely_inbound": timely_inbound,
            "projected_cover_days": projected_cover,
            "stockout_gap_days": stockout_gap,
            "delayed_shipments": delayed_nos,
            "domestic_available": domestic_avail,
            "is_stale": stale,
            "stale_reason": stale_reason,
            "updated_at": bal.updated_at.isoformat() if bal.updated_at else None,
            "current_stock_risk": risk,
            "historical_stockout_detected": hist_stockout,
            "historical_stockout_note": hist_note,
            "allow_scale_up": allow_scale,
            "summary_note": "；".join(parts) + "。",
        }

    overall_vis = "visible" if any_visible else "restricted"
    return overall_vis, result
