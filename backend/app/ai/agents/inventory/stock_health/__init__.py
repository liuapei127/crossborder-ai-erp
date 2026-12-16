from app.ai.graphs.inventory_health_graph import investigate
from app.ai.schemas import AIScenarioResponse, EvidenceItem, FindingItem, GraphStepTrace, RecommendationItem
from app.domains.inventory.operations import FORMULA
from .facts import snapshot


def report(db, user, params, alerts):
    data = snapshot(db, user, params)
    rows = data['rows']
    trace = [GraphStepTrace(node='inventory_snapshot', summary=f'授权余额 {len(rows)} 条')]
    db.rollback()
    model, note = investigate(rows, trace)
    if snapshot(db, user, params) != data:
        raise ValueError('库存、销量或供给证据发生变化，请重新查询')
    trace.append(GraphStepTrace(node='verify_snapshot', summary='二次核对一致'))
    findings, evidence = alerts(dict(holds=[r for r in rows if r['inspection_hold']], pending_returns=data.pop('returns')))
    recommendations = []
    for i, r in enumerate(rows, 1):
        key = f'E{i}'
        label = f"{r['sku_code']}@{r['warehouse_code']}"
        evidence.append(EvidenceItem(evidence_id=key, source_type='domain_tool', source_id='get_sku_inventory',
            metric=label+'_available', value=r['available'], unit='件', as_of=data['date'],
            calculation_note=f"{r['stock_pool']} · {FORMULA}，inbound {r['inbound']}，有效供给 {r['incoming']}"))
        findings.append(FindingItem(title=f"{key} {label} · {r['reason']}", evidence_ids=[key], sku_code=r['sku_code'],
            severity={'P0': 'high', 'P1': 'medium', 'P2': 'info'}[r['priority']],
            detail=f"可售 {r['available']} 件，覆盖 {r['cover'] if r['cover'] is not None else '未知/不适用'} 天。"+'；'.join(r['issues'])))
        if r['priority'] != 'P2':
            action = '核查证据' if r['issues'] else '复核调拨' if r['moves'] else '评估去化' if r['slow'] else '复核供需与质检'
            recommendations.append(RecommendationItem(action=label+' '+action, priority=r['priority'],
                rationale=r['reason']+'，复查日 '+r['review'], evidence_ids=[key], requires_approval=True))
    scope = ' · '.join(f'{label} {params[k]}' for k,label in (
        ('sku_code','SKU'),('warehouse_id','仓'),('store_id','店'),('site','站点'),('risk','台账风险'))
        if params.get(k)) or '全部授权范围'
    data['scope'] = scope
    limited = any(r['issues'] for r in rows) or not rows
    return AIScenarioResponse(scenario='inventory_health', agent_id='Agent 06', owner='inventory',
        summary=f"【演示数据】{scope} · {data['window']} 天 · {len(rows)} 条分仓记录。{note}",
        stock_health=data, data_as_of=data['date'], model_used=model, graph_trace=trace,
        confidence=0.5 if limited else 0.9, findings=findings, evidence=evidence, recommendations=recommendations,
        limitations=(['未找到匹配的授权库存余额，覆盖与缺件待核。'] if not rows else []) + ['现货覆盖=可售÷分仓日均，风险日按整天计算，不含到货。目标为14至30天需求向上取整加安全量。',
                     '风险筛选沿用台账标签。国内中转不计入海外现货；锁定已扣，不重复扣待发。',
                     '按当前余额试算，不回推历史。国内15天、海外7天仅为演示假设，须人工核运力和接收资格。',
                     '模型只复核排行前12条；试算不执行。'])
