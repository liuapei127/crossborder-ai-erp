from datetime import timedelta
from math import ceil

from app.domains.inventory.operations import DEFAULT_WAREHOUSE, FBA_SETTLEMENT_STORES


def matches(r, params):
    site = r['warehouse_type'][4:].upper() if r['stock_pool'] == 'B_FBA' else 'CN'
    if params.get('site') and params['site'] != site:
        return False
    risks = {'缺货风险': r['legacy_low'], '高库龄': (r['avg_age_days'] or 0) >= 90,
             '待检': r['inspection_hold'] > 0, '次品隔离': r['damaged'] > 0}
    risks['正常'] = r['on_hand'] > 0 and not any(risks.values())
    risks['暂无现存'] = not r['on_hand']
    return not params.get('risk') or risks[params['risk']]


def simulate(free, safety, gap, days, deadline):
    qty = min(max(0, free - safety), max(0, gap)) if days is not None else 0
    late = days is not None and deadline is not None and days > deadline
    return dict(qty=qty, late=late, residual=gap-qty, before_arrival=gap if late else gap-qty)


def compare(rows, today):
    free = {}
    for r in rows:
        qty, target = r['available'], r['target']
        local = r['stock_pool'] == 'A_LOCAL'
        reserve = target[1] if target else r['safety']
        if not r['issues'] and (target or local):
            free[r['warehouse_id']] = max(0, qty - reserve)
        if target:
            r['gap'] = max(0, reserve - qty - r['incoming'])
        slow = bool(target and qty > reserve and (r['daily'] == 0 or r['cover'] >= 120))
        low = r['cover'] is not None and r['cover'] < 14
        r['priority'] = 'P0' if low or qty <= 0 else 'P1' if (
            slow or r['issues'] or r['inspection_hold'] or r['aged'] or r['damaged']) else 'P2'
        r['reason'] = ('余额异常' if qty < 0 else '无可售' if not qty else '低覆盖' if low else
                       '零动销' if slow and not r['daily'] else '周转缓慢' if slow else
                       '待检占用' if r['inspection_hold'] else '次品隔离' if r['damaged'] else
                       '库龄偏高，未证实滞销' if r['aged'] else '待核验' if r['issues'] else
                       '国内中转' if local else '常规复查')
        r['review'] = str(today + timedelta(days={'P0': 1, 'P1': 3, 'P2': 7}[r['priority']]))
        r['slow'] = slow
    for r in sorted(rows, key=lambda x: (x['priority'], x['cover'] if x['cover'] is not None else float('inf'))):
        gap = r['gap']
        residual = gap
        if gap and not r['issues'] and r['warehouse_id'] in FBA_SETTLEMENT_STORES:
            for src in sorted(rows, key=lambda s: s['stock_pool']):
                key = src['warehouse_id']
                if not free.get(key) or src is r or not residual:
                    continue
                days = 15 if key == DEFAULT_WAREHOUSE else 7 if key in FBA_SETTLEMENT_STORES else None
                deadline = r['available'] * r['window'] / r['demand_qty'] if r['demand_qty'] else None
                move = simulate(free[key], 0, residual, days, deadline)
                if not move['qty']:
                    continue
                residual = move['residual']
                free[key] -= move['qty']
                move.update(source=key, code=src['warehouse_code'], days=days, eta=str(today + timedelta(days=days)),
                            bridge=max(0, ceil(days * r['demand_qty'] / r['window']) - r['available'] - sum(
                                e['qty'] for e in r['events'] if e['reason'] == '抵扣' and e['eta'] <= str(today + timedelta(days=days)))))
                r['moves'].append(move)
        clear = min(r['aged'], free.get(r['warehouse_id'], 0)) if r['slow'] else 0
        r['options'] = [
            ['维持', 0, gap, '现货按当前速度消耗'],
            ['优先复检', r['inspection_hold'], max(0, gap-r['inspection_hold']) if gap is not None else None, '仅假设全部合格，次品仍隔离'],
            ['调拨', gap-residual if gap is not None else 0, residual, '须人工确认路线与审批' if r['moves'] else '无可核实路线、余量或缺口'],
            ['暂停补货', 0, gap, '建议暂停新增，交 12 复核' if r['slow'] else '不建议因库龄单独停补'],
            ['清仓评估', clear, gap, '运营核批次锁定及毛利，仅为候选上限' if clear else '不建议直接降价'],
        ]
