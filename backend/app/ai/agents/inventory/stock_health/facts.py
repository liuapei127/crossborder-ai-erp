"""Read-only inventory facts. Physical stock and selling demand have separate scopes."""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from math import ceil

from sqlalchemy import func, select

from app.domains.inventory import operations as ops, resale
from app.domains.procurement import allocation, markets, projection, service
from app.models.entities import (
    InventoryBalance, InventoryBatch, PurchaseOrder, SalesOrder, SalesOrderItem, SKU, Warehouse,
    FbaShipmentPlan, FbaShipmentPlanItem, ReturnOrder,
)


def lots(db, user, row, today):
    sid, wid = row['sku_id'], row['warehouse_id']
    user.require_warehouse_access(wid)
    batches = db.scalars(select(InventoryBatch).where(
        InventoryBatch.sku_id == sid, InventoryBatch.warehouse_id == wid,
        InventoryBatch.qty_remaining != 0).order_by(InventoryBatch.id)).all()
    good = row['on_hand'] - row['damaged'] - row['inspection_hold']
    row.update(batches=[], aged=0, unknown=max(good, 0), loose=None, resale=None)
    try:
        returned, protected = resale.available(db, user, sid, wid)
    except (PermissionError, ValueError):
        row['issues'].append('09 退件凭证受限或冲突，暂停分层')
        return
    loose = good - sum(b.qty_remaining for b in batches) - protected
    if loose < 0 or min(row[k] for k in ('available','reserved','inspection_hold','damaged','inbound')) < 0 or any(not 0 < b.qty_remaining <= b.qty_received for b in batches):
        row['issues'].append('批次与余额冲突，需复盘')
        return
    row.update(loose=loose, resale=sum(map(len, returned.values())))
    if protected != row['resale']:
        row['issues'].append('部分复售链受限或不完整，已隔离')
    amounts = defaultdict(Decimal)
    priced = 0
    money = user.can_view_cost and user.can_view_money and user.can_access_module('procurement')
    for b in batches:
        age = (today - b.received_date).days if b.received_date else -1
        qty = b.qty_remaining
        if age >= 0:
            row['unknown'] -= qty
            row['aged'] += qty if age > 90 else 0
        else:
            row['issues'].append('批次日期异常')
        row['batches'].append(dict(no=b.batch_no, received=str(b.received_date), qty=qty,
                                   band=ops.age_bucket(age if age >= 0 else None)))
        if money and b.po_id and b.effective_unit_cost and b.effective_unit_cost > 0:
            po = db.get(PurchaseOrder, b.po_id)
            if po and po.currency and po.warehouse_id == wid:
                owner = markets.owner(db, po)
                if not owner or user.can_access_store(owner):
                    amounts[po.currency] += qty * b.effective_unit_cost
                    priced += qty
    if money:
        row.update(capital={k: format(v, '.2f') for k, v in amounts.items()},
                   priced=priced, unpriced=row['on_hand'] - priced)


def demand(db, user, sku, rows, stores, today, window):
    network = {r['warehouse_id']: r for r in rows}
    for store in stores:
        user.require_store_access(store.id)
        candidates = [r for r in rows if r['stock_pool'] == 'B_FBA'
                      and r['warehouse_type'] == 'fba_' + store.marketplace.lower()
                      and ops.FBA_SETTLEMENT_STORES.get(r['warehouse_id'], store.id) == store.id]
        if not candidates:
            continue
        orders = service.eligible_sales().where(SalesOrder.store_id == store.id,
            SalesOrder.order_date <= today).subquery()
        first, last = db.execute(select(func.min(orders.c.order_date), func.max(orders.c.order_date))).one()
        end, samples, state = markets.sales_calendar(db, orders, [store.id], today, first, last, window, sku.id)
        weights = allocation._routes(db, sku.id, store, network, end)
        history = db.scalar(select(SalesOrderItem.id).join(orders, orders.c.id == SalesOrderItem.order_id)
            .where(SalesOrderItem.sku_id == sku.id, orders.c.fulfillment_channel == 'fba',
                   SalesOrderItem.ordered_qty > 0, SalesOrderItem.unit_price > 0).limit(1))
        for r in candidates:
            if not history and len(state['confirmed_zero_days'].get(store.id, [])) < window:
                r['issues'].append('商品无销售历史，未证实零动销')
            r['samples'].append(dict(store=store.id, through=state['through'], status=state['status'],
                                     missing=state['gaps'].get(store.id, [])))
            if r['warehouse_id'] not in weights:
                r['issues'].append('缺分仓发货依据')
            if len({s['through'] for s in r['samples']}) > 1:
                r['issues'].append('多店销量截止日不一致')
            if state['status'] in ('missing', 'expired') or state['gaps'] or state['sync_alerts'] or len(samples[window]) < window:
                r['issues'].append('销量过期、同步异常或样本不足')
        if not weights:
            continue
        for n, dates in samples.items():
            qty = int(db.scalar(select(func.sum(SalesOrderItem.ordered_qty)).join(
                orders, orders.c.id == SalesOrderItem.order_id).where(
                orders.c.fulfillment_channel == 'fba', orders.c.order_date.in_(dates),
                SalesOrderItem.sku_id == sku.id, SalesOrderItem.ordered_qty > 0,
                SalesOrderItem.unit_price > 0)) or 0)
            for wid, part in allocation.split(qty, weights).items():
                r = network[wid]
                r['sales'][str(n)] += part
                r['days'][str(n)] = min(len(dates), r['days'].get(str(n), n))
    totals = {r['warehouse_id']: r['sales'][str(window)] for r in rows if r['samples'] and not r['issues']}
    safety = allocation.split(sku.safety_stock, totals) if sum(totals.values()) else {}
    for r in rows:
        wid = r['warehouse_id']
        r['safety'] = safety.get(wid, sku.safety_stock)
        if r['stock_pool'] != 'B_FBA':
            continue
        if not r['samples']:
            r['issues'].append('无有效站点样本或销售受限')
        if wid not in totals:
            continue
        daily = Decimal(totals[wid]) / window
        r['demand_qty'], r['window'] = totals[wid], window
        r['daily'] = float(round(daily, 3))
        if daily:
            cover = Decimal(max(0, r['available']) * window) / totals[wid]
            r['cover'] = float(round(cover, 1))
            if cover < 365:
                r['risk_date'] = str(today + timedelta(days=int(cover)))
        r['target'] = [ceil(totals[wid] * n / window) + r['safety'] for n in (14, 30)]


def supply(db, user, r, balance, today, store):
    wid, sid = r['warehouse_id'], r['sku_id']
    if not user.can_access_module('logistics'):
        r['issues'].append('物流取证受限')
        return
    events = projection.inbound_batches(db, sid, [balance])[wid]
    if not events and balance.inbound:
        events = [('余额汇总', balance.inbound, balance.inbound_eta)]
    matched = sum(q for _, q, _ in events) == balance.inbound
    if not matched:
        r['issues'].append('在途与货件冲突')
    pending = db.scalar(select(FbaShipmentPlan.id).join(FbaShipmentPlanItem).where(
        FbaShipmentPlanItem.sku_id == sid, FbaShipmentPlan.status.in_(('draft', 'submitted')),
        (FbaShipmentPlan.from_warehouse_id == wid) | (FbaShipmentPlan.to_warehouse_id == wid)))
    if pending:
        r['issues'].append('存在未决调拨，先核对计划')
    for plan, qty in projection.locked_batches(db, sid, [wid], user, store):
        if not user.can_access_warehouse(plan.from_warehouse_id):
            r['issues'].append('调拨来源受限')
            continue
        events.append(('已锁待发', qty, plan.planned_eta))
    for ref, qty, eta in events:
        days = (eta - today).days if eta else None
        reason = ('不一致' if not matched else '缺 ETA' if days is None else '逾期' if days < 0
                  else '超期到达' if days > 30 else '抵扣')
        if reason in ('逾期', '缺 ETA'):
            r['issues'].append(reason + '，交 07 复核')
        if reason == '抵扣':
            r['incoming'] += qty
        r['events'].append(dict(ref=ref, qty=qty, eta=str(eta) if eta else None, reason=reason))


def snapshot(db, user, params):
    user.require_module_access('inventory')
    if user.role != 'admin' and not user.allowed_warehouse_ids:
        raise PermissionError('无授权仓库')
    code, wid, store = (params.get(k) for k in ('sku_code', 'warehouse_id', 'store_id'))
    window = params.get('sales_window_days', 7)
    today = service.decision_day()
    if wid:
        user.require_warehouse_access(wid)
    if store:
        user.require_store_access(store)
    if window not in (7, 14, 30):
        raise ValueError('窗口仅支持 7、14、30 天')
    from app.ai.graphs.copilot_graph import sku_in_scope
    from .plans import compare, matches
    _, base = ops.balances(db, user, code)
    groups = defaultdict(list)
    for r in sorted(base, key=lambda x: (x['sku_code'], x['warehouse_id'])):
        groups[r['sku_id']].append(r)
    result = []
    for sid, group in groups.items():
        sku = db.get(SKU, sid)
        if not sku_in_scope(db, user, sku.sku_code):
            continue
        active = markets.active_stores(db, sid)
        stores = [s for s in active if user.can_access_store(s.id) and (not store or store == s.id)]
        if store and not stores:
            if code:
                raise PermissionError('商品不在所选店铺范围')
            continue
        rows = []
        for r in group:
            wh = db.get(Warehouse, r['warehouse_id'])
            bound = ops.FBA_SETTLEMENT_STORES.get(wh.id)
            if bound and not user.can_access_store(bound) or store and not markets.serves(wh, stores):
                if wid == wh.id and code:
                    raise PermissionError('仓库不在所选店铺范围')
                continue
            r.update(samples=[], issues=[], sales=defaultdict(int), days={}, events=[], incoming=0,
                     target=None, cover=None, daily=None, risk_date=None, gap=None, moves=[])
            legacy_cover = r.pop('cover_days')
            r['legacy_low'] = r['stock_pool'] == 'B_FBA' and legacy_cover is not None and legacy_cover < 7
            r.pop('recent_daily_sales')
            if wh.status != 'active':
                r['issues'].append('仓库停用')
            if any(s not in stores and markets.serves(wh, [s]) for s in active):
                r['issues'].append('共享仓仅展示实物余额，部分店铺需求不在范围')
            rows.append(r)
        if user.can_access_module('sales'):
            demand(db, user, sku, rows, stores, today, window)
        else:
            for r in rows:
                r['safety'] = sku.safety_stock
                r['issues'].append('销售取证受限')
        for r in rows:
            lots(db, user, r, today)
            supply(db, user, r, db.get(InventoryBalance, r['id']), today, store)
        compare(rows, today)
        result.extend(r for r in rows if (not wid or wid == r['warehouse_id']) and matches(r, params))
    if code and not groups and not wid:
        if db.scalar(select(InventoryBalance.id).join(SKU).where(SKU.sku_code == code)):
            raise PermissionError('该商品库存不在所选范围')
    keys = {(r['sku_id'], r['warehouse_id']) for r in result}
    returns = [ret for ret in ops.pending_returns(db, user, code, wid)
               if (ret['sku_id'], ret['warehouse_id']) in keys
               and (not store or db.get(ReturnOrder, ret['id']).store_id == store)]
    return dict(rows=sorted(result, key=lambda r: (r['priority'], r['sku_code'], r['warehouse_code'])),
                returns=returns, date=str(today), window=window)
