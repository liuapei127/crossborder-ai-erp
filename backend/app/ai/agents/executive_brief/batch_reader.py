"""Batch the authorized scope, reusing the same risk and date rules as the single reader."""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.ai.agents.executive_brief import facts
from app.ai.agents.inventory import tools as inventory_tools
from app.ai.agents.sales_ads.sales_diagnosis import metrics as sales_metrics
from app.core.security import UserContext
from app.domains.finance_rma import profit as finance_profit
from app.domains.finance_rma.service import visible as finance_visible
from app.domains.inventory import operations as inv_ops
from app.domains.procurement.markets import serves
from app.models.entities import (
    AdCampaign,
    CoordinationCase,
    CustomerTicket,
    FinancialTransaction,
    InventoryBalance,
    Listing,
    ProductReview,
    ReturnOrder,
    SKU,
    Store,
    Warehouse,
)


def _emit_row(
    *,
    sid: str,
    code: str,
    days: int,
    end: str | None,
    today: str,
    tool: str,
    obj: str,
    day: Any,
    text: str,
    risk: str | None = None,
    severity: Any = None,
    currency: str = "",
    unit: str = "",
    **data: Any,
) -> dict[str, Any]:
    identity = facts.key([sid, code, days, tool, obj, currency])[:20]
    stale = not day or (date.fromisoformat(end or today) - date.fromisoformat(str(day))).days > 7
    return dict(
        id=identity,
        store=sid,
        sku=code,
        source=tool,
        object=obj,
        date=str(day) if day else None,
        text=text,
        risk=risk,
        severity=float(severity) if severity is not None else None,
        currency=currency,
        unit=unit,
        stale=stale,
        **data,
    )


def _gap_label(exc: Exception, end: str | None) -> str:
    if isinstance(exc, PermissionError):
        return "权限受限"
    if end:
        return "无历史快照"
    return type(exc).__name__


def _check_tool_access(user: UserContext, tool: str, end: str | None) -> str | None:
    """Return error gap label if user/scope cannot execute `tool`, else None."""
    try:
        user.require_module_access(facts.MODULE[tool])
        if tool in ("eta", "supply"):
            user.require_module_access("inventory")
        if tool == "supply":
            user.require_module_access("sales")
        if tool == "progress" and user.role not in ("pm", "admin", "approver"):
            raise PermissionError()
        if end and tool not in ("profit", "ledger", "sales"):
            raise ValueError("无历史快照")
    except Exception as exc:
        return _gap_label(exc, end)
    return None


def _scan_sales_batch(
    db: Session,
    user: UserContext,
    pairs: list[tuple[str, str]],
    days: int,
    end: str | None,
    today: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    rows: list[dict[str, Any]] = []
    gaps: list[str] = []
    err = _check_tool_access(user, "sales", end)
    if err is not None:
        return rows, [f"{sid}/{code}/sales {err}" for sid, code in pairs]

    by_store: dict[str, list[str]] = defaultdict(list)
    for sid, code in pairs:
        by_store[sid].append(code)

    for sid, codes in by_store.items():
        try:
            user.require_store_access(sid)
            res = sales_metrics.metrics(db, user, sku_code=None, store_id=sid, days=days, as_of=end)
        except Exception as exc:
            lbl = _gap_label(exc, end)
            gaps.extend(f"{sid}/{code}/sales {lbl}" for code in codes)
            continue

        reports = res.get("reports") or []
        if not reports:
            gaps.extend(f"{sid}/{code}/sales 无样本" for code in codes)
            continue

        # Index ranking per report by sku_code
        rankings = [(r, {x["sku_code"]: x for x in r["ranking"]}) for r in reports]
        for code in codes:
            emitted_any = False
            for r, ranking_by_code in rankings:
                x = ranking_by_code.get(code)
                if x is not None:
                    prev, cur, signal = x["previous"], x["current"], x["signal"]
                else:
                    # Exact parity with sales_metrics.metrics(..., sku_code=code) when SKU has 0 orders in window
                    if r["missing"]:
                        prev, cur, signal = None, None, "覆盖不足"
                    else:
                        prev, cur, signal = 0, 0, "两期无成交"
                if r["missing"] or cur is None or prev is None:
                    rows.append(
                        _emit_row(
                            sid=sid,
                            code=code,
                            days=days,
                            end=end,
                            today=today,
                            tool="sales",
                            obj="sales",
                            day=r["end"],
                            text=f"缺日或新品，无法比较：{r['missing']}",
                            missing=True,
                        )
                    )
                else:
                    drop = prev >= 10 and cur <= prev * 0.8
                    rows.append(
                        _emit_row(
                            sid=sid,
                            code=code,
                            days=days,
                            end=end,
                            today=today,
                            tool="sales",
                            obj="sales",
                            day=r["end"],
                            text=f"销量 {prev} → {cur} 件 · {signal}",
                            risk="销量下降" if drop else None,
                            severity=prev - cur,
                            unit="件",
                        )
                    )
                emitted_any = True
            if not emitted_any:
                gaps.append(f"{sid}/{code}/sales 无样本")
    return rows, gaps


def _scan_ads_batch(
    db: Session,
    bind: Any,
    user: UserContext,
    scope: tuple[Any, ...],
    pairs: list[tuple[str, str]],
    days: int,
    end: str | None,
    today: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    rows: list[dict[str, Any]] = []
    gaps: list[str] = []
    err = _check_tool_access(user, "ads", end)
    if err is not None:
        return rows, [f"{sid}/{code}/ads {err}" for sid, code in pairs]

    store_ids = sorted({sid for sid, _ in pairs})
    sku_codes = sorted({code for _, code in pairs})
    if not store_ids or not sku_codes:
        return rows, gaps

    # Include campaigns with missing daily rows. Only skip pairs with no campaign at all.
    # The canonical per-SKU reader checks maturity and distinguishes zero orders from gaps.
    has_campaign = set(db.execute(
        select(AdCampaign.store_id, SKU.sku_code).join(SKU, SKU.id == AdCampaign.sku_id)
        .where(AdCampaign.store_id.in_(store_ids), SKU.sku_code.in_(sku_codes)).distinct()
    ).all())
    for sid, code in pairs:
        try:
            res = facts.read(bind, user, scope, "ads", sid, code) if (sid, code) in has_campaign else []
            rows.extend(res)
            if not res:
                gaps.append(f"{sid}/{code}/ads 无样本")
        except Exception as exc:
            gaps.append(f"{sid}/{code}/ads {_gap_label(exc, end)}")
    return rows, gaps


def _scan_inventory_eta_batch(
    db: Session,
    user: UserContext,
    pairs: list[tuple[str, str]],
    tools: list[str],
    days: int,
    end: str | None,
    today: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    rows: list[dict[str, Any]] = []
    gaps: list[str] = []

    want_stock = "stock" in tools
    want_eta = "eta" in tools
    stock_err = _check_tool_access(user, "stock", end) if want_stock else None
    eta_err = _check_tool_access(user, "eta", end) if want_eta else None

    if want_stock and stock_err is not None:
        gaps.extend(f"{sid}/{code}/stock {stock_err}" for sid, code in pairs)
        want_stock = False
    if want_eta and eta_err is not None:
        gaps.extend(f"{sid}/{code}/eta {eta_err}" for sid, code in pairs)
        want_eta = False

    if not want_stock and not want_eta:
        return rows, gaps

    # Reuse the same demand window, store and decision date as individual verification.
    # Do not distribute one global quantity or a pre-rendered legacy label across stores.
    scope = pairs, days, end, today
    cutoff = date.fromisoformat(today)
    warehouses = {w.id: w for w in db.scalars(select(Warehouse)) if user.can_access_warehouse(w.id)}
    by_store = defaultdict(list)
    for sid, code in pairs:
        user.require_store_access(sid)
        by_store[sid].append(code)
    shipments = inv_ops.shipments(db, user) if want_eta else []
    limited = user.role != "admin" and "*" not in user.allowed_warehouse_ids
    existing = set(db.scalars(select(SKU.sku_code).join(InventoryBalance).distinct())) if limited else set()
    for sid, codes in by_store.items():
        store = db.get(Store, sid)
        try:
            inv = inventory_tools.get_sku_inventory(
                db, user, store_id=sid, sales_window_days=days, decision_date=cutoff,
                sku_code=codes[0] if len(codes)==1 else None)
        except Exception as exc:
            for code in codes:
                for tool, enabled in (("stock", want_stock), ("eta", want_eta)):
                    if enabled:
                        gaps.append(f"{sid}/{code}/{tool} {_gap_label(exc, end)}")
            continue
        buckets = defaultdict(list)
        for item in inv["items"]:
            buckets["stock",item["sku_code"]].append(item)
        if want_eta:
            for item in inv_ops.eta_chart(shipments, inv["items"], cutoff):
                if not serves(warehouses[item["warehouse_id"]], [store]):
                    continue
                gap = item["stockout_gap_days"]
                item.update(potential_stockout_gap_days=gap, is_stockout_before_eta=gap is not None and gap>0)
                buckets["eta",item["sku_code"]].append(item)
        for code in codes:
            for tool, enabled in (("stock", want_stock), ("eta", want_eta)):
                if not enabled:
                    continue
                try:
                    if code in existing and not buckets["stock",code]:
                        # Preserve authorization semantics when all balances are outside this site.
                        res = facts.read(db.get_bind(), user, scope, tool, sid, code)
                    else:
                        res = facts.read(db.get_bind(), user, scope, tool, sid, code,
                                         inventory_rows=(store, warehouses, buckets[tool,code]))
                    rows.extend(res)
                    if not res:
                        gaps.append(f"{sid}/{code}/{tool} 无样本")
                except Exception as exc:
                    gaps.append(f"{sid}/{code}/{tool} {_gap_label(exc, end)}")
    return rows, gaps


def _scan_profit_batch(
    db: Session,
    bind: Any,
    user: UserContext,
    scope: tuple[Any, ...],
    pairs: list[tuple[str, str]],
    days: int,
    end: str | None,
    today: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    rows: list[dict[str, Any]] = []
    gaps: list[str] = []
    err = _check_tool_access(user, "profit", end)
    if err is not None:
        return rows, [f"{sid}/{code}/profit {err}" for sid, code in pairs]

    store_ids = sorted({sid for sid, _ in pairs})
    sku_codes = sorted({code for _, code in pairs})
    if not store_ids or not sku_codes:
        return rows, gaps

    sku_id_by_code = {
        code: sid_id
        for sid_id, code in db.execute(select(SKU.id, SKU.sku_code).where(SKU.sku_code.in_(sku_codes)))
    }
    sku_ids = list(sku_id_by_code.values())
    if not sku_ids:
        return rows, [f"{sid}/{code}/profit 无样本" for sid, code in pairs]

    # Batch query 1: find which (store_id, sku_id, currency) have ANY FinancialTransaction + max txn_date
    tx_rows = db.execute(
        finance_visible(
            select(
                FinancialTransaction.store_id,
                FinancialTransaction.sku_id,
                FinancialTransaction.currency,
                func.max(FinancialTransaction.txn_date),
            ),
            FinancialTransaction,
            user,
        )
        .where(
            FinancialTransaction.store_id.in_(store_ids),
            FinancialTransaction.sku_id.in_(sku_ids),
        )
        .group_by(FinancialTransaction.store_id, FinancialTransaction.sku_id, FinancialTransaction.currency)
    ).all()

    pair_cur_max: dict[tuple[str, str], dict[str, date]] = defaultdict(dict)
    for sid, sku_id, cur, mdate in tx_rows:
        if mdate is not None:
            pair_cur_max[sid, sku_id][cur] = mdate

    if not pair_cur_max:
        return rows, [f"{sid}/{code}/profit 无样本" for sid, code in pairs]

    # Batch query 2: store-wide max txn_date per (store_id, currency)
    store_cur_max: dict[tuple[str, str], date] = {}
    if end is None:
        s_rows = db.execute(
            finance_visible(
                select(
                    FinancialTransaction.store_id,
                    FinancialTransaction.currency,
                    func.max(FinancialTransaction.txn_date),
                ),
                FinancialTransaction,
                user,
            )
            .where(FinancialTransaction.store_id.in_(store_ids))
            .group_by(FinancialTransaction.store_id, FinancialTransaction.currency)
        ).all()
        store_cur_max = {(sid, cur): mdate for sid, cur, mdate in s_rows if mdate is not None}

    as_of_date = date.fromisoformat(end) if end else None

    # Determine which (sid, cur) can be served by ONE store-level compute_profit_breakdown call
    batch_store_curs: set[tuple[str, str]] = set()
    fallback_pairs: set[tuple[str, str]] = set()
    for sid, code in pairs:
        sku_id = sku_id_by_code.get(code)
        cur_map = pair_cur_max.get((sid, sku_id), {}) if sku_id else {}
        if not cur_map:
            continue
        if as_of_date is not None:
            for cur in cur_map:
                batch_store_curs.add((sid, cur))
        else:
            all_match = all(store_cur_max.get((sid, cur)) == mdate for cur, mdate in cur_map.items())
            if all_match:
                for cur in cur_map:
                    batch_store_curs.add((sid, cur))
            else:
                fallback_pairs.add((sid, code))

    batch_items: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for sid, cur in sorted(batch_store_curs):
        res = finance_profit.compute_profit_breakdown(
            db, user=user, days=days, sku_code=None, store_id=sid, currency=cur, as_of=as_of_date
        )
        for item in res["items"]:
            batch_items[sid, item["sku_code"]].append(item)

    for sid, code in pairs:
        sku_id = sku_id_by_code.get(code)
        if not sku_id or (sid, sku_id) not in pair_cur_max:
            gaps.append(f"{sid}/{code}/profit 无样本")
            continue

        if (sid, code) in fallback_pairs:
            try:
                res = facts.read(bind, user, scope, "profit", sid, code)
                rows.extend(res)
                if not res:
                    gaps.append(f"{sid}/{code}/profit 无样本")
            except Exception as exc:
                gaps.append(f"{sid}/{code}/profit {_gap_label(exc, end)}")
            continue

        items = batch_items.get((sid, code), [])
        if not items:
            gaps.append(f"{sid}/{code}/profit 无样本")
            continue
        for x in items:
            valid = x["comparable"]
            diff = x["profit_delta"] if valid else None
            text = (
                f"贡献利润 {x['prev_contribution_profit']} → {x['contribution_profit']}，变化 {diff}"
                if valid
                else "账本凭证不足，利润待核"
            )
            rows.append(
                _emit_row(
                    sid=sid,
                    code=code,
                    days=days,
                    end=end,
                    today=today,
                    tool="profit",
                    obj="ledger",
                    day=x["as_of"],
                    text=text,
                    risk="利润下降" if valid and diff is not None and diff < 0 else None,
                    severity=-diff if valid and diff is not None else None,
                    currency=x["currency"],
                    unit=x["currency"],
                    positive=valid and x["contribution_profit"] > 0,
                    spend_up=valid and x["ad_spend_delta"] > 0,
                    missing=not valid,
                )
            )
    return rows, gaps


def _scan_quality_batch(
    db: Session,
    bind: Any,
    user: UserContext,
    scope: tuple[Any, ...],
    pairs: list[tuple[str, str]],
    days: int,
    end: str | None,
    today: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    rows: list[dict[str, Any]] = []
    gaps: list[str] = []
    err = _check_tool_access(user, "quality", end)
    if err is not None:
        return rows, [f"{sid}/{code}/quality {err}" for sid, code in pairs]

    store_ids = sorted({sid for sid, _ in pairs})
    sku_codes = sorted({code for _, code in pairs})
    if not store_ids or not sku_codes:
        return rows, gaps

    # 3 lightweight batch pre-checks matching feedback.py scope & warehouse visibility
    active_pairs: set[tuple[str, str]] = set()

    ret_stmt = (
        finance_visible(select(ReturnOrder.store_id, SKU.sku_code), ReturnOrder, user)
        .join(SKU, SKU.id == ReturnOrder.sku_id)
        .where(ReturnOrder.store_id.in_(store_ids), SKU.sku_code.in_(sku_codes))
        .distinct()
    )
    if user.role != "admin" and "*" not in user.allowed_warehouse_ids:
        ret_stmt = ret_stmt.where(ReturnOrder.warehouse_id.in_(user.allowed_warehouse_ids))
    active_pairs.update(db.execute(ret_stmt).all())

    rev_stmt = (
        finance_visible(select(ProductReview.store_id, SKU.sku_code), ProductReview, user)
        .join(SKU, SKU.id == ProductReview.sku_id)
        .where(ProductReview.store_id.in_(store_ids), SKU.sku_code.in_(sku_codes))
        .distinct()
    )
    active_pairs.update(db.execute(rev_stmt).all())

    tkt_stmt = (
        finance_visible(select(CustomerTicket.store_id, CustomerTicket.sku_code), CustomerTicket, user)
        .where(CustomerTicket.store_id.in_(store_ids), CustomerTicket.sku_code.in_(sku_codes))
        .distinct()
    )
    active_pairs.update((s, c) for s, c in db.execute(tkt_stmt).all() if c)

    # Delegate pairs that actually have feedback directly to facts.read
    # (preserves exact 36-row limit / ValueError AND automatically inherits Window A Issue 07 fixes!)
    for sid, code in pairs:
        if (sid, code) not in active_pairs:
            gaps.append(f"{sid}/{code}/quality 无样本")
            continue
        try:
            res = facts.read(bind, user, scope, "quality", sid, code)
            rows.extend(res)
            if not res:
                gaps.append(f"{sid}/{code}/quality 无样本")
        except Exception as exc:
            gaps.append(f"{sid}/{code}/quality {_gap_label(exc, end)}")
    return rows, gaps


def _scan_progress_batch(
    db: Session,
    user: UserContext,
    pairs: list[tuple[str, str]],
    days: int,
    end: str | None,
    today: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    rows: list[dict[str, Any]] = []
    gaps: list[str] = []
    err = _check_tool_access(user, "progress", end)
    if err is not None:
        return rows, [f"{sid}/{code}/progress {err}" for sid, code in pairs]

    sku_codes = sorted({code for _, code in pairs})
    if not sku_codes:
        return rows, gaps

    from app.domains.system.coordination import _has_receipt

    # Single batch query with eager-loaded tasks (eliminates N+1 CoordinationCase & tasks queries)
    cases = db.scalars(
        select(CoordinationCase)
        .options(selectinload(CoordinationCase.tasks))
        .where(
            CoordinationCase.sku_code.in_(sku_codes),
            CoordinationCase.source_agent.like("Agent11:%"),
        )
    ).all()

    by_sku: dict[str, list[CoordinationCase]] = defaultdict(list)
    for c in cases:
        if c.sku_code:
            by_sku[c.sku_code].append(c)

    store_prefixes = {sid: "Agent11:" + facts.key(sid)[:10] + ":" for sid, _ in pairs}
    for sid, code in pairs:
        prefix = store_prefixes[sid]
        for c in by_sku.get(code, []):
            if c.source_agent and c.source_agent.startswith(prefix):
                rows.append(
                    _emit_row(
                        sid=sid,
                        code=code,
                        days=days,
                        end=end,
                        today=today,
                        tool="progress",
                        obj=c.case_no,
                        day=today,
                        text=f"{c.status} · 回执 {sum(map(_has_receipt, c.tasks))}/{len(c.tasks)}，不等于指标恢复",
                        link=c.source_agent,
                    )
                )
    return rows, gaps


def scan_branch_batch(
    bind: Any,
    user: UserContext,
    scope: tuple[Any, ...],
    tools: list[str],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Execute one Morning Brief branch with domain-level batch queries in a dedicated read-only Session."""
    pairs, days, end, today = scope
    if not pairs:
        return [], []

    rows: list[dict[str, Any]] = []
    gaps: list[str] = []

    with Session(bind, autoflush=False) as db:
        tool_set = set(tools)
        if tool_set <= {"sales", "ads"}:
            if "sales" in tool_set:
                r, g = _scan_sales_batch(db, user, pairs, days, end, today)
                rows.extend(r)
                gaps.extend(g)
            if "ads" in tool_set:
                r, g = _scan_ads_batch(db, bind, user, scope, pairs, days, end, today)
                rows.extend(r)
                gaps.extend(g)
        elif tool_set <= {"stock", "eta"}:
            r, g = _scan_inventory_eta_batch(db, user, pairs, tools, days, end, today)
            rows.extend(r)
            gaps.extend(g)
        elif tool_set <= {"profit", "quality"}:
            if "profit" in tool_set:
                r, g = _scan_profit_batch(db, bind, user, scope, pairs, days, end, today)
                rows.extend(r)
                gaps.extend(g)
            if "quality" in tool_set:
                r, g = _scan_quality_batch(db, bind, user, scope, pairs, days, end, today)
                rows.extend(r)
                gaps.extend(g)
        elif tool_set == {"progress"}:
            r, g = _scan_progress_batch(db, user, pairs, days, end, today)
            rows.extend(r)
            gaps.extend(g)
        else:
            # Generic fallback for any unrecognized tool set
            for sid, code in pairs:
                for tool in tools:
                    try:
                        res = facts.read(bind, user, scope, tool, sid, code)
                        rows.extend(res)
                        if not res and tool != "progress":
                            gaps.append(f"{sid}/{code}/{tool} 无样本")
                    except Exception as exc:
                        gaps.append(f"{sid}/{code}/{tool} {_gap_label(exc, end)}")

        if db.new or db.dirty or db.deleted:
            raise RuntimeError("非只读结果")

    return rows, gaps
