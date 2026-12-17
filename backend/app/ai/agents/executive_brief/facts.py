"""Scoped projections only. Raw records never leave a reader session."""
from datetime import date, datetime
from hashlib import sha256
import json
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.registry import tool_registry
from app.domains.procurement.markets import serves
from app.models.entities import Store, Listing, SKU, Warehouse, CoordinationCase

ZONE = ZoneInfo('Asia/Shanghai')


def key(value):
    return sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def scopes(db, user, params):
    if not user.can_view_cost or not user.can_view_money:
        raise PermissionError('需要金额与成本权限')
    days = params.get('sales_window_days', 7)
    end = params.get('as_of')
    from app.core.config import settings
    from app.domains.procurement import service as procurement
    today = procurement.decision_day() if settings.local_demo else datetime.now(ZONE).date()
    if days not in (7, 14, 30) or (end is not None and (not isinstance(end, str) or len(end) != 10 or not date(2001,1,1) <= date.fromisoformat(end) <= today)):
        raise ValueError('支持 7/14/30 天及非未来日期 YYYY-MM-DD')
    query = select(Store.id, SKU.sku_code).select_from(Listing).join(Store, Listing.store_id == Store.id).join(SKU, Listing.sku_id == SKU.id).where(Listing.listing_status == 'active', Store.status == 'active')
    for field, col in [('store_id', Store.id), ('sku_code', SKU.sku_code)]:
        if field in params:
            query = query.where(col == params[field])
    pairs = sorted((s,c) for s,c in db.execute(query.distinct()) if user.can_access_store(s))
    if not pairs and ('store_id' in params or 'sku_code' in params):
        raise ValueError('该店铺与内部 SKU 无有效刊登')
    return pairs, days, end, str(today)


def batch(result):
    proof = result.get('batch_evidence') or {}
    return '有发货分配凭证，责任待核' if proof.get('allocation_id') and proof.get('verified') is True else '批次待核实'


def quality_proof(db, user, rows):
    # Never expose serials, order numbers or supplier details in a cross-domain brief.
    from app.ai.agents.finance_rma.return_intelligence import trace
    returns = [r for r in rows if r.source == 'return' and r.order]
    if not returns or trace.TRACE not in trace.allowed(user):
        return '批次待核实'
    chains = [c for c in trace.trace_rows(db, user, returns) if c.status == '已确认' and c.batch_no]
    if not chains:
        return '批次待核实'
    verified = sum(u.quantity for c in chains for u in c.returned or [] if u.status == '已确认')
    return f'已核实发货批次 {len({c.batch_no for c in chains})} 个，逐件核实退件 {verified} 件，责任待核'


MODULE = dict(sales='sales', ads='ads', stock='inventory', eta='logistics', profit='finance', quality='rma', supply='procurement', terms='ads', ledger='finance', orders='sales', progress='dashboard')


def apply_risk_basis(issues):
    """Bind ranked advice to the measured quantity before archiving it or generating actions."""
    for issue in issues:
        if issue.get("risk_basis"):
            issue["reason"] = issue["risk_basis"] + ("；来源过期，先刷新" if issue["stale"] else "")
            issue["review"] = issue["review_basis"]


def read(bind, user, scope, tool, sid, code, *, inventory_rows=None):
    _, days, end, today = scope
    user.require_store_access(sid)
    user.require_module_access(MODULE[tool])
    if tool in ('eta','supply'):
        user.require_module_access('inventory')
    if tool == 'supply':
        user.require_module_access('sales')
    if end and tool not in ('profit','ledger','sales'):
        raise ValueError('无历史快照')
    out = []
    def emit(obj, day, text, risk=None, severity=None, currency='', unit='', **data):
        identity = key([sid,code,days,tool,obj,currency])[:20]
        stale = not day or (date.fromisoformat(end or today)-date.fromisoformat(str(day))).days > 7
        out.append(dict(id=identity, store=sid, sku=code, source=tool, object=obj, date=str(day) if day else None,
                        text=text, risk=risk, severity=float(severity) if severity is not None else None, currency=currency, unit=unit, stale=stale, **data))
    with Session(bind, autoflush=False) as db:
        def get(name, **kw):
            return tool_registry.invoke('get_'+name, db=db, user=user, sku_code=code, **kw)
        if tool in ('sales','orders'):
            a = get('sku_sales_metrics', store_id=sid, days=days, as_of=end)
            for r in a['reports']:
                if tool == 'orders':
                    if a['anomalies']:
                        emit('orders',r['end'],f"待核异常订单 {len(a['anomalies'])} 单",unit='单')
                    continue
                for x in r['ranking']:
                    if x['sku_code'] != code:
                        continue
                    prev, cur = x['previous'], x['current']
                    if r['missing'] or cur is None or prev is None:
                        emit('sales',r['end'],f"缺日或新品，无法比较：{r['missing']}", missing=True)
                    else:
                        drop = prev >= 10 and cur <= prev * .8
                        emit('sales',r['end'],f"销量 {prev} → {cur} 件 · {x['signal']}", '销量下降' if drop else None, prev-cur,unit='件')
        elif tool == 'ads':
            a = get('ad_metrics', store_id=sid, metrics_only=True, days=days, include_coverage=True)
            for x in a['items']:
                ratio = x['acos_pct']
                obj = f"{x['campaign_id']} · {x['attribution_window']}"
                if x['active_days'] < days:
                    emit(obj, a['as_of'], f"广告日报缺失，已覆盖 {x['active_days']}/{days} 天，转化及预算待核",
                         currency=x['currency'], missing=True, attribution_status="missing")
                    continue
                utilization = x['budget_utilization_pct']
                text = (f"花费 {x['spend']:.2f} / 归因销售 {x['attributed_sales']:.2f} · 归因订单 {x['orders']} · "
                        f"ACOS {str(ratio)+'%' if ratio is not None else '不可算'} · "
                        f"按当前日预算利用率 {str(utilization)+'%' if utilization is not None else '待核'}")
                risk = '广告效率待核' if ratio is not None and ratio >= 40 else None
                state = 'mature' if x['attribution_mature'] else 'pending'
                if x['spend'] > 0 and x['attributed_sales'] == 0:
                    if x['orders']:
                        risk = '有订单无归因金额，核对日报'
                    elif state == 'mature':
                        risk = '有花费且归因成熟仍零单'
                    else:
                        risk = '有花费暂零单，归因待核'
                    text += f" · {risk}，人工复核预算、否词及归因，不自动停投"
                elif not x['spend']:
                    state = 'no_spend'
                basis = {}
                if risk and ratio is None:
                    basis = dict(risk_basis=f"{risk}，ACOS 分母为零，先核日报、归因窗口、预算及否词",
                                 review_basis="归因窗口结束后复核订单及归因金额")
                emit(obj, a['as_of'], text, risk, ratio if ratio is not None else x['spend'],
                     x['currency'], '%' if ratio is not None else x['currency'], missing=False,
                     acos_pct=ratio, attribution_status=state, orders=x['orders'], spend=x['spend'], **basis)
        elif tool == 'terms':
            if days != 7:
                raise ValueError('仅有七天词报')
            a = get('ad_metrics',store_id=sid)
            for x in a['zero_conversion']:
                if sum(r['campaign_id']==x['campaign_id'] and r['currency']==x['currency'] for r in a['items'])!=1:
                    continue
                emit(x['campaign_id'],a['date_range'][-10:],f"零转化搜索词 {len(x['terms'])} 条，花费 {x['spend']}，非已节省金额",currency=x['currency'])
        elif tool in ('stock','eta'):
            if inventory_rows is None:
                store = db.get(Store,sid)
                a = get('sku_inventory' if tool=='stock' else 'shipment_eta_risks',
                        store_id=sid, sales_window_days=days, decision_date=date.fromisoformat(today))
            else:
                # Batch reader supplies already authorized rows for exactly one SKU and store.
                store, warehouses, items = inventory_rows
                a = {'items': items}
            if tool == 'stock' and not any(x['stock_pool'] == 'B_FBA' for x in a['items']):
                emit('stock', None, '未查到授权目的仓余额，现货覆盖待核', missing=True, unit='天')
            for x in a['items']:
                wh = (db.get(Warehouse,x['warehouse_id']) if inventory_rows is None
                      else warehouses[x['warehouse_id']])
                if not user.can_access_warehouse(wh.id) or wh.warehouse_type=='local_cn' or not serves(wh,[store]):
                    continue
                if tool=='stock':
                    n=x['cover_days']
                    emit(wh.id,x['sales_through'],f"可售 {x['available']} 件，在途 {x['inbound']} 件，按近{days}天覆盖 {n if n is not None else '未知'} 天"
                         + f" · 销量截至 {x['sales_through'] or '待核'} · 决策 {today}"
                         + (" · " + "，".join(x['demand_issues']) if x['demand_issues'] else ""),
                         '低库存' if n is not None and n<7 else None, -n if n is not None else None,unit='天',missing=n is None, warehouse=wh.id,
                         risk_basis=f"按近{days}天 FBA 日均销量，覆盖不足一周", review_basis="覆盖至少7天")
                else:
                    gap=x['potential_stockout_gap_days']
                    emit(x['shipment_no'],x['sales_through'],f"{wh.id} ETA {x['estimated_eta'] or '待核'} · 延误 {x['delay_days']} 天 · 连续覆盖缺口 {gap if gap is not None else '待核'} 天"
                         f" · 决策 {today} · 近{days}天销量截至 {x['sales_through'] or '待核'} · 假设 {x['sellable_date'] or '待核'} 可售"
                         + (" · 目的仓余额缺失" if x['available'] is None else ""),
                         '到货前缺口' if x['is_stockout_before_eta'] else None,gap,unit='天',warehouse=wh.id,missing=gap is None)
        elif tool in ('profit','ledger'):
            a=get('profit_breakdown',store_id=sid,days=days,as_of=date.fromisoformat(end) if end else None)
            for x in a['items']:
                valid=x['comparable']
                diff=x['profit_delta'] if valid else None
                text=f"贡献利润 {x['prev_contribution_profit']} → {x['contribution_profit']}，变化 {diff}" if valid else '账本凭证不足，利润待核'
                if tool=='ledger' and valid:
                    text='收入 / 成本 / 平台费 / 广告 / 退款影响：'+' / '.join(str(x['effects'][k]) for k in ('revenue','cogs','platform_fee','ad_spend','refund'))
                emit('ledger',x['as_of'],text,'利润下降' if tool=='profit' and valid and diff<0 else None,
                     -diff if valid else None,x['currency'],x['currency'],positive=valid and x['contribution_profit']>0,
                     spend_up=valid and x['ad_spend_delta']>0,missing=not valid)
        elif tool=='quality':
            a=get('return_insights',store_id=sid,days=days)
            rows=[r for r in a['rows'] if a['start']<=r.day<=a['end'] and r.store==sid and r.sku==code]
            if rows:
                full = a['totals'].get(True)
                total = full['total'] if full else len(rows)
                returns = full['return'] if full else sum(r.source == 'return' for r in rows)
                orders = full['orders'] if full else len({r.order for r in rows if r.order})
                damage = full['damage_orders'] if full else len({r.order for r in rows if r.order and r.damaged})
                reviews = full['review'] if full else sum(r.source == 'review' for r in rows)
                low = full['negative'] if full else sum(r.rating <= 2 for r in rows if r.source == 'review')
                limit = (f" · 抽样 {len(rows)} 条，未分析 {total-len(rows)} 条，批次仅核样本"
                         if full else "")
                emit('rma', max(r.day for r in rows),
                     f'反馈 {total} 条，其中退货单 {returns}，可识别独立订单 {orders}，破损相关 {damage} 单'
                     f' · 评价 {reviews} 条，低星 {low or 0} 条{limit} · {quality_proof(db,user,rows)}',
                     '破损反馈集中' if damage >= 2 else None, damage, unit='单',
                     total=total, sampled=len(rows), unanalyzed=total-len(rows),
                     omitted=full['omitted'] if full else {}, missing=total > len(rows))
        elif tool=='supply':
            x=get('replenishment_calculation',store_id=sid,sales_window_days=days)
            blocked=bool(x['blocks']) or bool(x['freshness']['gaps'])
            qty=x['recommended_qty']
            emit('supply',x['data_as_of'],f"{x['decision_date']} 试算：有效在途 {x['effective_inbound']} 件，"+('数据待核，暂停采纳' if blocked else f'建议 {qty} 件'),unit='件',replenish=not blocked and qty>0,missing=blocked)
        elif tool=='progress':
            if user.role not in ('pm','admin','approver'):
                raise PermissionError()
            for c in db.scalars(select(CoordinationCase).where(CoordinationCase.sku_code==code,CoordinationCase.source_agent.like('Agent11:'+key(sid)[:10]+':%'))):
                from app.domains.system.coordination import _has_receipt
                emit(c.case_no,today,f'{c.status} · 回执 {sum(map(_has_receipt,c.tasks))}/{len(c.tasks)}，不等于指标恢复',link=c.source_agent)
        if db.new or db.dirty or db.deleted:
            raise RuntimeError('非只读结果')
    return out
