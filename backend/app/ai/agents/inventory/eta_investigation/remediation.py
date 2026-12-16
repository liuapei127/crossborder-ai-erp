"""Deterministic remediation options, same-currency freight comparison, carrier drafts, and post-arrival review."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import UserContext
from app.domains.inventory import operations as ops
from app.models.entities import FreightBill, SKU
from .timeline import simulate_joint_timeline

STANDARD_TRANSFER_DAYS = 15
EXPEDITE_AIR_DAYS = 5
CARRIER_EXPEDITE_GAIN_DAYS = 3
MONEY_Q = Decimal("0.01")


def _q2(val: Decimal) -> float:
    return float(val.quantize(MONEY_Q, rounding=ROUND_HALF_UP))


def _load_freight_quotes(
    db: Session,
    user: UserContext,
    *,
    sku_code: str,
    store_id: str | None,
    currency: str | None,
) -> dict[str, Any]:
    """Load real same-currency historical FreightBill quotes. Strictly hidden when !can_view_money."""
    if not user.can_view_money:
        return {
            "cost_visible": False,
            "reason": "当前岗位（如仓库）无金额查看权限，已隐藏运价与增量费用",
            "currency": None,
            "quotes": [],
            "standard_unit_rate": None,
            "air_unit_rate": None,
            "comparable": False,
        }

    stmt = select(FreightBill).where(FreightBill.sku_code == sku_code).order_by(FreightBill.created_at.desc())
    if store_id:
        stmt = stmt.where(FreightBill.store_id == store_id)
    bills = [b for b in db.scalars(stmt) if user.can_access_store(b.store_id)]
    if currency:
        bills = [b for b in bills if b.currency == currency]

    currencies = sorted({b.currency for b in bills})
    if len(currencies) > 1:
        return {
            "cost_visible": True,
            "reason": f"历史运单包含多币种（{'/'.join(currencies)}），严禁跨币种直接相加或混算",
            "currency": None,
            "quotes": [],
            "standard_unit_rate": None,
            "air_unit_rate": None,
            "comparable": False,
        }

    eff_currency = currencies[0] if currencies else currency
    quotes: list[dict[str, Any]] = []
    sea_rates: list[Decimal] = []
    air_rates: list[Decimal] = []

    for b in bills:
        if b.qty <= 0 or b.quote_amount <= 0:
            continue
        unit_rate = (Decimal(str(b.quote_amount)) / Decimal(b.qty)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        ch = (b.channel_code or "").upper()
        is_air = "AIR" in ch or "EXPRESS" in ch or "DHL" in (b.carrier or "").upper()
        if is_air:
            air_rates.append(unit_rate)
        else:
            sea_rates.append(unit_rate)
        quotes.append({
            "bill_no": b.bill_no,
            "shipment_ref": b.shipment_ref,
            "carrier": b.carrier,
            "channel_code": b.channel_code,
            "mode": "air_express" if is_air else "sea_standard",
            "qty": int(b.qty),
            "quote_amount": _q2(Decimal(str(b.quote_amount))),
            "total_amount": _q2(Decimal(str(b.total_amount))),
            "unit_quote_rate": float(unit_rate),
            "currency": b.currency,
        })

    standard_rate = sea_rates[0] if sea_rates else None
    air_rate = air_rates[0] if air_rates else None
    comparable = standard_rate is not None and air_rate is not None
    reason = (
        f"已匹配 {eff_currency} 同币种海运与空运历史账单报价，可计算真实增量运费"
        if comparable
        else (
            f"仅存在单一渠道 {eff_currency} 历史报价（{'空运' if air_rate else '海运'}），缺少对照渠道实时报价，增量费用留空"
            if (standard_rate or air_rate)
            else "缺少该 SKU 同币种历史运价，增量费用留空（可使用人工显式假设试算）"
        )
    )
    return {
        "cost_visible": True,
        "reason": reason,
        "currency": eff_currency,
        "quotes": quotes,
        "standard_unit_rate": float(standard_rate) if standard_rate is not None else None,
        "air_unit_rate": float(air_rate) if air_rate is not None else None,
        "comparable": comparable,
    }


def evaluate_remediation_options(
    db: Session,
    user: UserContext,
    facts: dict[str, Any],
    scope_ctx: dict[str, Any],
) -> dict[str, Any]:
    """Compare Wait / Carrier Inquiry / Partial Expedite / Switch Channel / Transfer per affected pair."""
    as_of: date = facts["as_of_date"]
    req = scope_ctx["req"]
    by_pair_shipments: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for shp in facts["active_shipments"]:
        by_pair_shipments.setdefault((shp["sku_id"], shp["warehouse_id"]), []).append(shp)

    plans_by_target: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for p in facts["pending_plans"]:
        for item in p["items"]:
            plans_by_target.setdefault((item["sku_id"], p["to_warehouse_id"]), []).append(p)

    comparisons: list[dict[str, Any]] = []
    freight_summary: list[dict[str, Any]] = []

    for tl in facts["timelines"]:
        if tl["initial_available"] is None:
            continue
        pair = (tl["sku_id"], tl["warehouse_id"])
        shp_list = by_pair_shipments.get(pair, [])
        sim = tl["simulation"]
        from .fact_collector import simulation_demand
        demand_val = simulation_demand(tl["demand"], scope_ctx["horizon_days"])
        store_ids = tl["demand"]["store_ids"]
        store_id = store_ids[0] if len(store_ids) == 1 else None
        site_currency = tl["demand"].get("currency")

        quotes = _load_freight_quotes(
            db,
            user,
            sku_code=tl["sku_code"],
            store_id=store_id,
            currency=site_currency,
        )
        freight_summary.append({
            "sku_code": tl["sku_code"],
            "warehouse_id": tl["warehouse_id"],
            "warehouse_code": tl["warehouse_code"],
            **quotes,
        })

        # Candidate transfer sources (other authorized warehouses with free available stock)
        sources = [
            s for s in facts["source_stock_by_sku"].get(tl["sku_id"], [])
            if s["warehouse_id"] != tl["warehouse_id"] and s["free_for_transfer"] > 0
        ]
        total_free_transfer = sum(s["free_for_transfer"] for s in sources)
        source_labels = [f"{s['warehouse_code']} 可调 {s['free_for_transfer']} 件" for s in sources]
        unshipped_plans = plans_by_target.get(pair, [])
        open_pos = facts["open_pos_by_sku"].get(tl["sku_id"], [])

        base_shortage = sim["total_shortage_qty"]
        base_delay_shortage = sim["delay_added_shortage_qty"]
        first_gap_day = sim["first_stockout_day"]
        first_gap_date = sim["first_stockout_date"]
        target_remedy_qty = (
            max(0, int(base_delay_shortage or 0))
            if (base_delay_shortage or 0) > 0
            else max(0, int(base_shortage or 0))
        )
        if req.manual_expedite_qty is not None:
            manual_qty = int(req.manual_expedite_qty)
        else:
            manual_qty = min(total_free_transfer, target_remedy_qty) if target_remedy_qty > 0 else total_free_transfer

        options: list[dict[str, Any]] = []

        # 1. Wait as-is
        options.append({
            "option_code": "wait_as_is",
            "option_name": "按现状等待",
            "feasible": True,
            "is_manual_assumption": False,
            "latest_action_date": None,
            "remedy_qty": 0,
            "expected_shortage_reduction": 0 if sim["calculable"] else None,
            "remaining_gap_qty": base_shortage,
            "new_recovery_date": sim["recovery_date"],
            "incremental_cost": 0.0 if quotes["cost_visible"] else None,
            "currency": quotes["currency"] if quotes["cost_visible"] else None,
            "cost_status": "zero_incremental" if quotes["cost_visible"] else "hidden_by_role",
            "cost_note": "不产生新增运输费用" if quotes["cost_visible"] else quotes["reason"],
            "preconditions": ["持续关注承运轨迹更新；若延误继续扩大需重新诊断"],
            "rationale": (
                "当前库存可覆盖在途延误，按现状等待无新增断货"
                if sim["calculable"] and (base_shortage or 0) == 0
                else (
                    f"按现状等待预计累计缺货 {base_shortage} 件（其中延误新增 {base_delay_shortage} 件）"
                    if sim["calculable"]
                    else "销量或 ETA 缺失，需先补齐事实再决定是否等待"
                )
            ),
        })

        # 2. Carrier inquiry / customs & appointment expedite
        delayed_or_blocked = [
            s for s in shp_list
            if (s["delay_days"] or 0) > 0 or s["eta_pending"] or s["arrived_not_shelved"] or "carrier_exception" in s["anomaly_codes"]
        ]
        if delayed_or_blocked:
            # Deterministic conditional sensitivity: what if carrier clears 3 days faster (never earlier than planned_eta or as_of+1)?
            overrides: dict[str, date | None] = {}
            for s in delayed_or_blocked:
                if s["estimated_eta"]:
                    cur_eta = date.fromisoformat(s["estimated_eta"])
                    p_eta = date.fromisoformat(s["planned_eta"]) if s["planned_eta"] else (as_of + timedelta(days=1))
                    candidate_eta = max(p_eta, as_of + timedelta(days=1), cur_eta - timedelta(days=CARRIER_EXPEDITE_GAIN_DAYS))
                    if candidate_eta < cur_eta:
                        overrides[s["shipment_no"]] = candidate_eta
            sim_inquire = (
                simulate_joint_timeline(
                    as_of=as_of,
                    initial_available=tl["initial_available"],
                    daily_demand=demand_val,
                    shipments=shp_list,
                    horizon_days=scope_ctx["horizon_days"],
                    arrival_buffer_days=scope_ctx["arrival_buffer_days"],
                    eta_overrides=overrides,
                )
                if sim["calculable"] and overrides
                else None
            )
            reduction = (
                max(0, int(base_shortage or 0) - int(sim_inquire["total_shortage_qty"] or 0))
                if sim_inquire is not None
                else None
            )
            options.append({
                "option_code": "carrier_expedite",
                "option_name": "催查承运商 / 催办清关与上架",
                "feasible": True,
                "is_manual_assumption": bool(overrides),
                "latest_action_date": as_of.isoformat(),
                "remedy_qty": sum(s["remaining_qty"] for s in delayed_or_blocked),
                "expected_shortage_reduction": reduction,
                "remaining_gap_qty": sim_inquire["total_shortage_qty"] if sim_inquire else base_shortage,
                "new_recovery_date": sim_inquire["recovery_date"] if sim_inquire else sim["recovery_date"],
                "incremental_cost": 0.0 if quotes["cost_visible"] else None,
                "currency": quotes["currency"] if quotes["cost_visible"] else None,
                "cost_status": "no_direct_freight_quote" if quotes["cost_visible"] else "hidden_by_role",
                "cost_note": "催查本身无直接运费；如涉加急查验/改约费用须以承运商正式账单为准" if quotes["cost_visible"] else quotes["reason"],
                "preconditions": [
                    "人工复核并复制催查草案发送承运商（AI 不自动联系承运商）",
                    "如已到目的仓，优先核实仓库签收与上架进度，不自动修改 ETA 或过账",
                ],
                "rationale": (
                    f"条件试算（若催办提前最多 {CARRIER_EXPEDITE_GAIN_DAYS} 天放行）：预计减少缺货 {reduction} 件，"
                    "具体时效须以承运商书面回执为准，非承诺概率。"
                    if sim_inquire is not None
                    else "针对 ETA 缺失、异常滞留或已到仓未上架货件，优先取证核实最新放行与预约时间。"
                ),
            })
        else:
            options.append({
                "option_code": "carrier_expedite",
                "option_name": "催查承运商 / 催办清关与上架",
                "feasible": False,
                "is_manual_assumption": False,
                "latest_action_date": None,
                "remedy_qty": 0,
                "expected_shortage_reduction": 0 if sim["calculable"] else None,
                "remaining_gap_qty": base_shortage,
                "new_recovery_date": sim["recovery_date"],
                "incremental_cost": None,
                "currency": quotes["currency"] if quotes["cost_visible"] else None,
                "cost_status": "not_applicable" if quotes["cost_visible"] else "hidden_by_role",
                "cost_note": "当前在途货件未见延误或异常阻滞" if quotes["cost_visible"] else quotes["reason"],
                "preconditions": ["无须额外催查"],
                "rationale": "在途货件按计划推进，暂无须发起催查。",
            })

        # 3. Partial air/express expedite from available source stock
        exp_days = int(req.manual_expedite_days) if req.manual_expedite_days is not None else EXPEDITE_AIR_DAYS
        exp_qty = min(total_free_transfer, manual_qty) if manual_qty > 0 else 0
        # Expedite only helps if there is source stock and it arrives before stockout recovery or within horizon
        exp_sim = (
            simulate_joint_timeline(
                as_of=as_of,
                initial_available=tl["initial_available"],
                daily_demand=demand_val,
                shipments=shp_list,
                horizon_days=scope_ctx["horizon_days"],
                arrival_buffer_days=scope_ctx["arrival_buffer_days"],
                extra_arrivals_by_day={exp_days: exp_qty},
            )
            if sim["calculable"] and exp_qty > 0
            else None
        )
        exp_reduction = (
            max(0, int(base_shortage or 0) - int(exp_sim["total_shortage_qty"] or 0))
            if exp_sim is not None
            else 0
        )
        exp_feasible = exp_qty > 0 and (not sim["calculable"] or (base_shortage or 0) == 0 or exp_reduction > 0)
        latest_exp_date = (
            (date.fromisoformat(first_gap_date) - timedelta(days=exp_days)).isoformat()
            if first_gap_date
            else as_of.isoformat()
        )
        exp_inc_cost: float | None = None
        exp_currency: str | None = quotes["currency"] if quotes["cost_visible"] else None
        exp_cost_status = "hidden_by_role"
        exp_cost_note = quotes["reason"]
        is_manual_cost = False
        if quotes["cost_visible"]:
            if req.manual_expedite_rate is not None and exp_qty > 0:
                is_manual_cost = True
                exp_currency = req.manual_expedite_currency
                base_ref = (
                    Decimal(str(quotes["standard_unit_rate"]))
                    if quotes["standard_unit_rate"] is not None and quotes["currency"] == exp_currency
                    else None
                )
                if base_ref is not None:
                    delta_unit = max(Decimal("0"), req.manual_expedite_rate - base_ref)
                    exp_inc_cost = _q2(delta_unit * exp_qty)
                    exp_cost_status = "manual_assumption"
                    exp_cost_note = (
                        f"【人工假设试算】加急单价 {exp_currency} {req.manual_expedite_rate}/件 - "
                        f"常规参考 {exp_currency} {base_ref}/件 × {exp_qty} 件（非真实实时运价）"
                    )
                else:
                    exp_inc_cost = _q2(req.manual_expedite_rate * exp_qty)
                    exp_cost_status = "manual_assumption"
                    exp_cost_note = (
                        f"【人工假设试算】按人工填报单价 {exp_currency} {req.manual_expedite_rate}/件 × {exp_qty} 件估算总额"
                        "（缺少同币种常规对照报价，非真实实时运价）"
                    )
            elif quotes["comparable"] and exp_qty > 0:
                delta_unit = max(
                    Decimal("0"),
                    Decimal(str(quotes["air_unit_rate"])) - Decimal(str(quotes["standard_unit_rate"])),
                )
                exp_inc_cost = _q2(delta_unit * exp_qty)
                exp_cost_status = "historical_comparable_quote"
                exp_cost_note = (
                    f"同币种历史报价差：{exp_currency} ({quotes['air_unit_rate']} - {quotes['standard_unit_rate']})/件 × {exp_qty} 件"
                )
            else:
                exp_inc_cost = None
                exp_cost_status = "quote_missing"
                exp_cost_note = quotes["reason"]

        options.append({
            "option_code": "partial_expedite",
            "option_name": f"加急补发部分货量（约 {exp_days} 天到仓）",
            "feasible": bool(exp_feasible and exp_qty > 0),
            "is_manual_assumption": is_manual_cost or req.manual_expedite_days is not None,
            "latest_action_date": latest_exp_date if exp_qty > 0 else None,
            "remedy_qty": exp_qty,
            "expected_shortage_reduction": exp_reduction if sim["calculable"] else None,
            "remaining_gap_qty": exp_sim["total_shortage_qty"] if exp_sim else base_shortage,
            "new_recovery_date": exp_sim["recovery_date"] if exp_sim else sim["recovery_date"],
            "incremental_cost": exp_inc_cost,
            "currency": exp_currency,
            "cost_status": exp_cost_status,
            "cost_note": exp_cost_note,
            "preconditions": (
                [
                    f"依赖授权源仓可用现货（{'；'.join(source_labels)}）",
                    "须由人工创建并审批 FBA 调拨计划，确认空运/快递真实报价后发运（AI 不自动安排运输）",
                ]
                if exp_qty > 0
                else [
                    "当前授权国内/其他仓无可用现货可供加急拆发",
                    (
                        f"可关注未完结采购单：{', '.join(p['po_no'] + ' 预计 ' + (p['expected_date'] or '待确认') for p in open_pos[:2])}"
                        if open_pos
                        else "建议联动 Agent 12 复核采购与补货安排"
                    ),
                ]
            ),
            "rationale": (
                f"从源仓加急补发 {exp_qty} 件（预计 {exp_days} 天达），预计减少缺货 {exp_reduction} 件，剩余缺口 {exp_sim['total_shortage_qty']} 件。"
                if exp_sim is not None and exp_reduction > 0
                else (
                    f"源仓可调 {exp_qty} 件，但按 {exp_days} 天时效预计无法赶在断货恢复前改善缺口。"
                    if exp_qty > 0 and sim["calculable"] and (base_shortage or 0) > 0
                    else (
                        "授权源仓无可调现货，无法执行部分加急补发。"
                        if exp_qty == 0
                        else "当前预计无断货，无须额外支付加急运费。"
                    )
                )
            ),
        })

        # 4. Switch channel — strictly INFEASIBLE for already-shipped in-transit shipments!
        if unshipped_plans:
            plan_refs = [f"{p['plan_no']}({p['status']})" for p in unshipped_plans]
            switch_qty = sum(
                int(i["planned_qty"])
                for p in unshipped_plans
                for i in p["items"]
                if i["sku_id"] == tl["sku_id"]
            )
            options.append({
                "option_code": "switch_channel",
                "option_name": "未发运计划换渠道发运",
                "feasible": True,
                "is_manual_assumption": False,
                "latest_action_date": as_of.isoformat(),
                "remedy_qty": switch_qty,
                "expected_shortage_reduction": None,
                "remaining_gap_qty": base_shortage,
                "new_recovery_date": sim["recovery_date"],
                "incremental_cost": None,
                "currency": quotes["currency"] if quotes["cost_visible"] else None,
                "cost_status": "quote_missing" if quotes["cost_visible"] else "hidden_by_role",
                "cost_note": "仅可对未发运草稿/待审计划更换渠道；已发干线货件不可中途换渠。真实差价以新渠道报价为准。" if quotes["cost_visible"] else quotes["reason"],
                "preconditions": [
                    f"仅适用于尚未发运的调拨计划：{'、'.join(plan_refs)}",
                    "已在途货件不可直接换渠道；修改计划须人工驳回/取消后重提并锁库",
                ],
                "rationale": f"检测到 {len(unshipped_plans)} 票未发运调拨计划（共 {switch_qty} 件），可由人工改选更快渠道；已在途货件不能假设随意换渠。",
            })
        else:
            options.append({
                "option_code": "switch_channel",
                "option_name": "换渠道发运",
                "feasible": False,
                "is_manual_assumption": False,
                "latest_action_date": None,
                "remedy_qty": 0,
                "expected_shortage_reduction": 0 if sim["calculable"] else None,
                "remaining_gap_qty": base_shortage,
                "new_recovery_date": sim["recovery_date"],
                "incremental_cost": None,
                "currency": quotes["currency"] if quotes["cost_visible"] else None,
                "cost_status": "not_applicable" if quotes["cost_visible"] else "hidden_by_role",
                "cost_note": "已发出干线货件不可直接换渠道，且当前无待发运未锁定计划" if quotes["cost_visible"] else quotes["reason"],
                "preconditions": ["货件已发出干线，不能假设可随意更换运输渠道；如需改用快线只能另行拆单调拨"],
                "rationale": "在途货件已交付承运商发运，不可中途直接换渠道，当前也无待发运计划可调整。",
            })

        # 5. Warehouse transfer (standard transit)
        trf_qty = min(total_free_transfer, target_remedy_qty) if target_remedy_qty > 0 else total_free_transfer
        trf_sim = (
            simulate_joint_timeline(
                as_of=as_of,
                initial_available=tl["initial_available"],
                daily_demand=demand_val,
                shipments=shp_list,
                horizon_days=scope_ctx["horizon_days"],
                arrival_buffer_days=scope_ctx["arrival_buffer_days"],
                extra_arrivals_by_day={STANDARD_TRANSFER_DAYS: trf_qty},
            )
            if sim["calculable"] and trf_qty > 0 and STANDARD_TRANSFER_DAYS <= scope_ctx["horizon_days"]
            else None
        )
        trf_reduction = (
            max(0, int(base_shortage or 0) - int(trf_sim["total_shortage_qty"] or 0))
            if trf_sim is not None
            else 0
        )
        trf_feasible = trf_qty > 0 and (not sim["calculable"] or trf_reduction > 0 or (base_shortage or 0) == 0)
        trf_cost: float | None = None
        trf_cost_status = "hidden_by_role"
        trf_cost_note = quotes["reason"]
        if quotes["cost_visible"]:
            if quotes["standard_unit_rate"] is not None and trf_qty > 0:
                trf_cost = _q2(Decimal(str(quotes["standard_unit_rate"])) * trf_qty)
                trf_cost_status = "historical_reference_quote"
                trf_cost_note = f"按历史常规参考价 {quotes['currency']} {quotes['standard_unit_rate']}/件 × {trf_qty} 件估算（不含查验附加费）"
            else:
                trf_cost_status = "quote_missing"
                trf_cost_note = quotes["reason"]

        options.append({
            "option_code": "warehouse_transfer",
            "option_name": f"常规头程调拨补缺（按 {STANDARD_TRANSFER_DAYS} 天计）",
            "feasible": bool(trf_feasible and trf_qty > 0),
            "is_manual_assumption": False,
            "latest_action_date": as_of.isoformat() if trf_qty > 0 else None,
            "remedy_qty": trf_qty,
            "expected_shortage_reduction": trf_reduction if sim["calculable"] else None,
            "remaining_gap_qty": trf_sim["total_shortage_qty"] if trf_sim else base_shortage,
            "new_recovery_date": trf_sim["recovery_date"] if trf_sim else sim["recovery_date"],
            "incremental_cost": trf_cost,
            "currency": quotes["currency"] if quotes["cost_visible"] else None,
            "cost_status": trf_cost_status,
            "cost_note": trf_cost_note,
            "preconditions": (
                [
                    f"源仓可用现货：{'；'.join(source_labels)}（已扣除待审/草稿计划占用）",
                    "须人工提交 FBA 调拨计划并经审批锁库后发运（AI 不自动创建或执行调拨）",
                ]
                if trf_qty > 0
                else ["授权源仓无富余可用现货，无法发起调拨补缺"]
            ),
            "rationale": (
                f"按常规 {STANDARD_TRANSFER_DAYS} 天调拨 {trf_qty} 件，预计减少缺货 {trf_reduction} 件。"
                if trf_sim is not None and trf_reduction > 0
                else (
                    f"源仓可调 {trf_qty} 件，但常规头程 {STANDARD_TRANSFER_DAYS} 天赶不及弥补当前短期断货窗口，若要抢时效需评估加急补发。"
                    if trf_qty > 0 and sim["calculable"] and (base_shortage or 0) > 0
                    else ("源仓暂无可调现货。" if trf_qty == 0 else "当前无断货缺口，按正常补货节奏排期即可。")
                )
            ),
        })

        # Deterministic recommended option fallback
        if sim["calculable"] and (base_shortage or 0) == 0 and not delayed_or_blocked:
            default_choice = "wait_as_is"
        elif any(s["arrived_not_shelved"] or s["eta_pending"] for s in shp_list):
            default_choice = "carrier_expedite"
        elif any(o["option_code"] == "partial_expedite" and o["feasible"] and (o["expected_shortage_reduction"] or 0) > 0 for o in options):
            default_choice = "partial_expedite"
        elif delayed_or_blocked:
            default_choice = "carrier_expedite"
        elif any(o["option_code"] == "warehouse_transfer" and o["feasible"] and (o["expected_shortage_reduction"] or 0) > 0 for o in options):
            default_choice = "warehouse_transfer"
        else:
            default_choice = "wait_as_is"

        comparisons.append({
            "sku_id": tl["sku_id"],
            "sku_code": tl["sku_code"],
            "warehouse_id": tl["warehouse_id"],
            "warehouse_code": tl["warehouse_code"],
            "warehouse_name": tl["warehouse_name"],
            "risk_classification": tl["risk_classification"],
            "baseline_shortage_qty": base_shortage,
            "delay_added_shortage_qty": base_delay_shortage,
            "first_stockout_date": first_gap_date,
            "source_stock": sources,
            "open_pos": open_pos,
            "default_recommended_option": default_choice,
            "options": options,
        })

    return {
        "comparisons": comparisons,
        "freight_quotes": freight_summary,
    }


def build_carrier_inquiry_drafts(facts: dict[str, Any]) -> list[dict[str, Any]]:
    """Generate copyable, strictly read-only carrier inquiry drafts grounded only in ERP facts."""
    drafts: list[dict[str, Any]] = []
    for shp in facts["active_shipments"]:
        if shp["timeline_risk_classification"] == "balance_unknown":
            continue
        needs_inquiry = (
            (shp["delay_days"] or 0) > 0
            or shp["eta_pending"]
            or shp["arrived_not_shelved"]
            or bool(shp["anomalies"])
        )
        if not needs_inquiry:
            continue
        latest = shp["latest_node"]
        node_desc = (
            f"最新节点：{latest['stage']}（{latest['at'][:10] if latest.get('at') else '时间未知'}），"
            f"说明：{latest['detail']}，异常标记：{latest['exception']}"
            if latest
            else "系统当前暂无承运轨迹节点回传"
        )
        questions: list[str] = []
        if shp["eta_pending"]:
            questions.append("1. 请提供最新预计到达目的仓日期（ETA）及当前在途位置证明。")
        elif (shp["delay_days"] or 0) > 0:
            questions.append(
                f"1. 原计划 ETA 为 {shp['planned_eta']}，现预计延误 {shp['delay_days']} 天至 {shp['estimated_eta']}，请书面说明延误原因及最新放行/派送节点。"
            )
        if shp["arrived_not_shelved"]:
            questions.append("2. 轨迹显示已到达目的仓但系统尚未签收上架，请提供 POD/送仓签收单及预约号以便仓库核实。")
        if "carrier_exception" in shp["anomaly_codes"]:
            questions.append(f"2. 请确认当前异常「{latest['exception']}」是否需补充清关/查验资料及预计解除时间。")
        if not questions:
            questions.append("1. 请核实当前货件状态、最新派送预约及预计签收日期。")

        body = (
            f"【承运商催查草案 · 仅人工复核后复制发送，系统不自动外发】\n"
            f"承运商：{shp['carrier']}｜货件号：{shp['shipment_no']}｜追踪号：{shp['tracking_no'] or '待回传'}\n"
            f"商品与目的仓：{shp['sku_code']} → {shp['warehouse_code']}（{shp['warehouse_name']}）\n"
            f"发运 / 实收 / 仍在途：{shp['shipped_qty']} / {shp['received_qty']} / {shp['remaining_qty']} 件\n"
            f"原计划 ETA：{shp['planned_eta'] or '缺失'}｜当前预计 ETA：{shp['estimated_eta'] or '待确认'}\n"
            f"{node_desc}\n"
            f"待确认事项：\n" + "\n".join(questions) + "\n"
            f"（演示数据 · 核查基准日 {facts['as_of']}）"
        )
        drafts.append({
            "shipment_id": shp["id"],
            "shipment_no": shp["shipment_no"],
            "carrier": shp["carrier"],
            "tracking_no": shp["tracking_no"],
            "sku_code": shp["sku_code"],
            "warehouse_code": shp["warehouse_code"],
            "purpose": "到仓核实" if shp["arrived_not_shelved"] else ("补齐 ETA" if shp["eta_pending"] else "延误催查"),
            "read_only": True,
            "content": body,
        })
    return drafts


def build_delivery_variance_review(facts: dict[str, Any]) -> dict[str, Any]:
    """Post-arrival planned vs actual delivery variance review with explicit sample sufficiency."""
    receipt_dates = facts["receipt_dates_by_ref"]
    samples: list[dict[str, Any]] = []

    for shp in facts["delivered_shipments"]:
        actual_date = None
        if shp["plan_no"]:
            actual_date = receipt_dates.get((shp["plan_no"], shp["sku_id"], shp["warehouse_id"]))
        if actual_date is None and shp["latest_update_date"]:
            actual_date = date.fromisoformat(shp["latest_update_date"])
        if actual_date is None and shp["estimated_eta"]:
            actual_date = date.fromisoformat(shp["estimated_eta"])
        p_eta = date.fromisoformat(shp["planned_eta"]) if shp["planned_eta"] else None
        variance_days = (actual_date - p_eta).days if actual_date and p_eta else None
        samples.append({
            "shipment_no": shp["shipment_no"],
            "sku_code": shp["sku_code"],
            "warehouse_code": shp["warehouse_code"],
            "carrier": shp["carrier"],
            "qty": shp["shipped_qty"],
            "received_qty": shp["received_qty"],
            "planned_eta": shp["planned_eta"],
            "actual_arrival_date": actual_date.isoformat() if actual_date else None,
            "variance_days": variance_days,
            "on_time": variance_days is not None and variance_days <= 0,
            "sample_type": "delivered",
        })

    # Include partially received shipments separately as in-progress receipt observations (not full delivery)
    partial_samples = [
        {
            "shipment_no": shp["shipment_no"],
            "sku_code": shp["sku_code"],
            "warehouse_code": shp["warehouse_code"],
            "carrier": shp["carrier"],
            "qty": shp["shipped_qty"],
            "received_qty": shp["received_qty"],
            "planned_eta": shp["planned_eta"],
            "estimated_eta": shp["estimated_eta"],
            "sample_type": "partially_received",
        }
        for shp in facts["active_shipments"]
        if shp["partial_receipt"]
    ]

    comparable = [s for s in samples if s["variance_days"] is not None]
    sample_count = len(comparable)
    sufficient = sample_count >= 3
    on_time_count = sum(1 for s in comparable if s["on_time"])
    avg_variance = round(sum(s["variance_days"] for s in comparable) / sample_count, 1) if sample_count else None
    on_time_rate = round(on_time_count / sample_count * 100, 1) if sample_count else None

    if sample_count == 0:
        note = "当前授权范围内尚无已完成签收且带计划 ETA 的 FBA 头程闭环样本，样本不足，不做承运商准点率排名。"
    elif not sufficient:
        note = f"当前仅 {sample_count} 票已签收可比样本（少于 3 票），样本不足，复盘偏差仅供参考、不可外推承运商稳定时效。"
    else:
        note = f"基于 {sample_count} 票已签收 FBA 头程货件核对计划与实际到货偏差，准点率 {on_time_rate}%，平均偏差 {avg_variance:+.1f} 天。"

    return {
        "completed_sample_count": sample_count,
        "partial_receipt_count": len(partial_samples),
        "sample_sufficiency": "sufficient" if sufficient else "insufficient",
        "on_time_rate_pct": on_time_rate,
        "avg_variance_days": avg_variance,
        "note": note,
        "samples": samples,
        "partial_samples": partial_samples,
    }


def reconcile_with_agent12(
    db: Session,
    user: UserContext,
    facts: dict[str, Any],
    scope_ctx: dict[str, Any],
) -> dict[str, Any]:
    """Read-only reconciliation between Agent 07 timeline metrics and Agent 12 replenishment plan."""
    if not (user.can_access_module("procurement") and user.can_view_cost and user.can_view_money):
        return {
            "status": "restricted",
            "reason": "当前岗位缺少采购或成本查看权限，已跳过 Agent 12 补货口径对账",
            "items": [],
        }

    from app.domains.procurement import service as proc_service
    from app.domains.procurement.decision import DEFAULTS

    items: list[dict[str, Any]] = []
    for tl in facts["timelines"]:
        if tl["initial_available"] is None:
            continue
        store_ids = tl["demand"]["store_ids"]
        store_id = store_ids[0] if len(store_ids) == 1 else None
        if not store_id:
            items.append({
                "sku_code": tl["sku_code"],
                "warehouse_id": tl["warehouse_id"],
                "status": "skipped",
                "differences": ["目的仓未唯一映射单站点，暂不自动对账 Agent 12 单店方案"],
            })
            continue
        try:
            plan = proc_service.compute_replenishment_plan(
                db,
                tl["sku_code"],
                sales_window_days=scope_ctx["sales_window_days"],
                warehouse_id=tl["warehouse_id"],
                user=user,
                store_id=store_id,
                as_of=facts["as_of_date"],
                transit_days=DEFAULTS["transit_days"],
                target_cover_days=DEFAULTS["target_cover_days"],
            )
        except (PermissionError, ValueError) as exc:
            items.append({
                "sku_code": tl["sku_code"],
                "warehouse_id": tl["warehouse_id"],
                "status": "unavailable",
                "differences": [str(exc)],
            })
            continue

        diffs: list[str] = []
        a07_daily = tl["demand"]["observed_daily_demand"]
        a12_daily = plan["daily_sales"]
        if a07_daily is not None and abs(float(a07_daily) - float(a12_daily)) > 0.05:
            diffs.append(f"日均销量差异：Agent 07 为 {a07_daily} 件/天，Agent 12 为 {a12_daily} 件/天")
        if not plan["demand_scope"]["resolved"]:
            items.append({"sku_code": tl["sku_code"], "warehouse_id": tl["warehouse_id"],
                          "status": "unavailable", "differences": plan["data_limitations"]})
            continue
        if int(tl["initial_available"]) != int(plan["overseas_available"]):
            diffs.append(
                f"目的仓初始可售差异：Agent 07 为 {tl['initial_available']} 件，Agent 12 为 {plan['overseas_available']} 件"
            )
        if int(tl["shipments_remaining_total"]) != int(plan["effective_inbound"]):
            diffs.append(
                f"有效在途口径差异：Agent 07 活跃剩余在途 {tl['shipments_remaining_total']} 件，"
                f"Agent 12 计入抵扣 {plan['effective_inbound']} 件（12 会排除缺 ETA、已逾期或余额不符在途）"
            )
        if facts["as_of"] != plan["decision_date"]:
            diffs.append(
                f"日期锚点差异：Agent 07 基准日 {facts['as_of']}，Agent 12 基准日 {plan['decision_date']}"
            )

        items.append({
            "sku_code": tl["sku_code"],
            "warehouse_id": tl["warehouse_id"],
            "warehouse_code": tl["warehouse_code"],
            "store_id": store_id,
            "status": "matched" if not diffs else "explained_diff",
            "agent07_available": tl["initial_available"],
            "agent12_available": plan["overseas_available"],
            "agent12_transit_days": plan["transit_days"],
            "agent12_target_cover_days": plan["target_cover_days"],
            "agent07_daily_sales": a07_daily,
            "agent12_daily_sales": a12_daily,
            "agent07_remaining_inbound": tl["shipments_remaining_total"],
            "agent12_effective_inbound": plan["effective_inbound"],
            "agent12_recommended_qty": plan["recommended_qty"],
            "agent12_decision_date": plan["decision_date"],
            "differences": diffs,
        })

    return {
        "status": "checked",
        "reason": "已按同仓同站点只读对账 Agent 12 补货口径" if items else "当前范围无可对账 FBA 在途组合",
        "items": items,
    }
