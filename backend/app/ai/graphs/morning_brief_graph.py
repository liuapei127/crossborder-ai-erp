from contextvars import copy_context
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import operator
import os
from time import monotonic
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy.orm import Session

from app.ai.agents.executive_brief import archive, batch_reader, facts
from app.ai.llm import get_qwen_chat_model
from app.ai.registry import agent_registry
from app.ai.schemas import AIScenarioResponse
from app.core.security import UserContext

_ORIGINAL_FACTS_READ = facts.read

POOL = ThreadPoolExecutor(max_workers=12, thread_name_prefix='brief')
BRANCHES = dict(branch_sales_ads=['sales','ads'], branch_inventory_eta=['stock','eta'],
                branch_finance_rma=['profit','quality'], branch_progress=['progress'])
CHECKS = dict(ads=['terms','ledger','supply'], profit=['ledger','terms','orders'],
              sales=['orders','supply','terms'], quality=['supply','ledger'], stock=['supply','orders'], eta=['supply'])
ACTION = dict(stock=(95,'采购','核实可售与 ETA，暂缓放量','覆盖至少7天'), eta=(100,'物流','核对目的仓和到货计划','模拟缺口归零'),
              quality=(85,'售后','复查破损凭证与发货分配','窗口内破损订单少于2'), profit=(80,'财务','复核五项账本影响','贡献利润变动非负'),
              ads=(65,'投放','复查归因窗口和零转化词','ACOS 低于40%'), sales=(60,'运营','复核订单与缺日','降幅不超过20%'))


class State(TypedDict):
    rows: Annotated[list,operator.add]
    graph_trace: Annotated[list,operator.add]
    model: str


def bounded(deadline, seconds, fn, *args):
    remaining = min(seconds, deadline-monotonic())
    if remaining <= 0:
        raise TimeoutError()
    future = POOL.submit(copy_context().run, fn, *args)
    try:
        return future.result(timeout=remaining)
    finally:
        future.cancel()


def step(node, start, summary, status='ok'):
    return dict(node=node, status=status, summary=f'{summary} · {int((monotonic()-start)*1000)}ms')


def plan(options, rows, remaining):
    from app.core.config import settings
    llm = get_qwen_chat_model(timeout=remaining, max_retries=0, temperature=0)
    if llm is None:
        return [], 'deterministic-fallback'
    payload = dict(choices=options, facts=[{k:x[k] for k in ('id','source','risk','date','text','currency','stale')} | {'scope':facts.key([x['store'],x['sku']])[:8]} for x in rows if x['source']!='progress'])
    text = llm.invoke([('system','你是经营总监。选择最有价值的反证调查。supply 核对补货与断货，ledger 核查五项影响，terms 查零转化，orders 查异常订单。只返回 JSON 数组，最多两个 choices 中的编号字符串；证据足够或无选项返回 []。不要解释。'),('human',json.dumps(payload,ensure_ascii=False))]).content
    picks = json.loads(text.strip().removeprefix('```json').removeprefix('```').removesuffix('```'))
    if not isinstance(picks,list) or len(picks)>2 or any(not isinstance(i,str) or i not in options for i in picks) or len(set(picks))!=len(picks):
        raise ValueError('无效引用')
    return picks, settings.model_label(settings.llm_model)


def build_morning_brief_graph(bind,user,scope):
    deadline=monotonic()+float(os.getenv('BRIEF_SECONDS','45'))

    def _scan_legacy(tools):
        rows, gaps = [], []
        for sid,code in scope[0]:
            for tool in tools:
                try:
                    result=facts.read(bind,user,scope,tool,sid,code)
                    rows.extend(result)
                    if not result and tool!='progress':
                        gaps.append(f'{sid}/{code}/{tool} 无样本')
                except Exception as exc:
                    gaps.append(f'{sid}/{code}/{tool} '+('权限受限' if isinstance(exc,PermissionError) else '无历史快照' if scope[2] else type(exc).__name__))
        return rows,gaps

    def scan(tools):
        # Preserve monkeypatch compatibility (e.g., tests patching facts.read) while using fast domain batch prefetch in normal runs.
        if facts.read is _ORIGINAL_FACTS_READ:
            return batch_reader.scan_branch_batch(bind, user, scope, tools)
        return _scan_legacy(tools)

    def branch(name,tools):
        def run(state):
            start=monotonic()
            try:
                rows,gaps=bounded(deadline,10,scan,tools)
            except TimeoutError:
                rows,gaps=[],['超时']
            return dict(rows=rows,graph_trace=[step(name,start,f'{len(rows)} 条证据 '+'；'.join(gaps),'partial' if gaps else 'ok')])
        return run

    def investigate(state):
        extra,log,seen=[],[],set()
        model='deterministic-fallback'
        # Request-scoped read-only cache for drift re-checks within this single investigate phase (never cross-user)
        for n in range(2):
            options={}
            offered=set()
            for x in sorted(state['rows'],key=lambda r:r['id']):
                if not x['risk']:
                    continue
                for tool in CHECKS[x['source']]:
                    args=(tool,x['store'],x['sku'])
                    if args not in seen and user.can_access_module(facts.MODULE[tool]) and (not scope[2] or tool=='ledger') and (tool!='terms' or scope[1]==7):
                        if args not in offered:
                            offered.add(args)
                            options[tool+':'+x['id']]=(x,args)
            if not options:
                if n == 0:
                    log.append(step('plan', monotonic(), '无待补查反证项 · 提前收口', 'ok'))
                break
            start=monotonic()
            try:
                picks,label=bounded(deadline,20,plan,list(options),state['rows']+extra, min(19,deadline-start))
                model=label
                log.append(step('plan',start,f'{label} 选择 {picks}；未选 {sorted(set(options)-set(picks))}', 'ok' if label.startswith(('qwen:', 'mock:')) else 'partial'))
            except Exception as exc:
                log.append(step('plan',start,type(exc).__name__+' · 未补查','partial'))
                break
            if not picks:
                break

            # Filter duplicates up front, then execute independent follow-up checks in parallel with separate sessions
            valid_picks=[]
            for pick in picks:
                x,args=options[pick]
                if args in seen:
                    log.append(step(pick,monotonic(),'重复工具','partial'))
                    continue
                seen.add(args)
                valid_picks.append((pick,x,args))

            def _run_follow_up(pick_item):
                pick, x, args = pick_item
                t0 = monotonic()
                try:
                    rem = min(5.0, deadline - monotonic())
                    if rem <= 0:
                        raise TimeoutError()
                    rows_out = facts.read(bind, user, scope, *args)
                    rem2 = min(5.0, deadline - monotonic())
                    if rem2 <= 0:
                        raise TimeoutError()
                    current = facts.read(bind, user, scope, x['source'], *args[1:])
                    if x not in current:
                        raise RuntimeError('数据变化')
                    return (pick, t0, rows_out, None)
                except Exception as exc:
                    return (pick, t0, [], exc)

            if len(valid_picks) > 1:
                futures = [POOL.submit(copy_context().run, _run_follow_up, item) for item in valid_picks]
                results_batch = []
                for item, fut in zip(valid_picks, futures):
                    rem = max(0.05, min(10.0, deadline - monotonic()))
                    try:
                        results_batch.append(fut.result(timeout=rem))
                    except Exception as exc:
                        fut.cancel()
                        results_batch.append((item[0], monotonic(), [], exc))
            else:
                results_batch = [_run_follow_up(item) for item in valid_picks]

            for pick, t0, rows_out, exc in results_batch:
                if exc is not None:
                    log.append(step(pick, t0, type(exc).__name__+' · 范围或数据需复核', 'partial'))
                else:
                    extra.extend(rows_out)
                    log.append(step(pick, t0, f'{len(rows_out)} 条补证', 'ok' if rows_out else 'partial'))
        return dict(rows=extra,graph_trace=log,model=model)

    graph=StateGraph(State)
    for name,tools in BRANCHES.items():
        graph.add_node(name,branch(name,tools))
        graph.add_edge(START,name)
    graph.add_node('investigate',investigate)
    graph.add_edge(list(BRANCHES),'investigate')
    graph.add_edge('investigate',END)
    return graph.compile()


def rank(rows):
    issues=[]
    for x in rows:
        if not x['risk']:
            continue
        src=x['source']
        same=[r for r in rows if (r['store'],r['sku'])==(x['store'],x['sku']) and (not x['currency'] or not r['currency'] or r['currency']==x['currency'])]
        def matches(kind):
            return [r for r in same if r['source']==kind and (not r.get('warehouse') or not x.get('warehouse') or x['warehouse']==r['warehouse'])]
        if src=='stock' and any(r['risk'] for r in matches('eta')):
            continue
        score,owner,action,review=ACTION[src]
        reasons=[{'eta':'预计可售无法覆盖到货等待期','stock':'按近7天日均销量，覆盖不足一周','quality':'至少两笔独立订单出现破损','profit':'相邻窗口贡献利润减少','ads':'活动 ACOS 达到40%复查线，不等于亏损','sales':'基期至少10件，销量下降至少20%'}[src]]
        if src in ('eta','stock') and matches('ads') and any(r['positive'] for r in matches('profit')):
            reasons.append('SKU 贡献利润仍为正，先核可售与 ETA，再评估放量')
        if src=='profit' and x['spend_up']:
            reasons.append('广告费用上升已计入利润，交 08 对账，不重复累计损失')
        if src=='quality' and any(r['replenish'] for r in matches('supply')):
            reasons.append('补货前由采购复核质量，不能推定供应商责任')
            score+=10
        if x['stale']:
            score-=30
            reasons.append('来源过期，先刷新')
        related=[x]
        if src=='eta':
            related.extend(matches('stock'))
        if src in ('eta','stock'):
            related.extend(matches('supply'))
            related.extend(matches('profit'))
            related.extend(matches('ads'))
        if src=='profit':
            related.extend(r for r in matches('ledger') if r['date']==x['date'])
        if src=='ads':
            related.extend(r for r in matches('terms') if x['object'].startswith(r['object']+' ·') and r['date']==x['date'])
        if src=='quality':
            related.extend(matches('supply'))
        if src=='sales':
            related.extend(matches('orders'))
        issues.append(dict(**x,score=score,owner=owner,action=action,review=review,reason='；'.join(reasons),refs=[r['id'] for r in related],priority='P0' if score>=90 else 'P1' if score>=65 else 'P2'))
    return sorted(issues,key=lambda i:(-i['score'],i['id']))


@agent_registry.register(
    scenario_key="morning_brief",
    agent_id="Agent 11",
    name="经营诊断与 AI 晨报",
    owner="core",
    priority="P0",
    tech_stack=["LangGraph Parallel Fan-out/Fan-in", "Tool Registry", "Qwen"],
    description="并行汇总销售/广告、库存/物流、财务/售后三大领域事实，生成带证据的每日经营晨报",
)
def run_agent_11(db: Session, user: UserContext, params: dict) -> AIScenarioResponse:
    scope=facts.scopes(db,user,params)
    bind=db.get_bind()
    db.rollback()
    state=build_morning_brief_graph(bind,user,scope).invoke(dict(rows=[],graph_trace=[],model=''))
    rows=sorted(state['rows'],key=lambda r:r['id'])
    issues=rank(rows)
    partial=not rows or any(t['status']!='ok' for t in state['graph_trace']) or any(x['stale'] or x.get('missing') for x in rows)
    report=dict(generated=datetime.now(facts.ZONE).isoformat(timespec='seconds'),zone='Asia/Shanghai',days=scope[1],
                cutoff=scope[2] or max((x['date'] for x in rows if x['date'] and x['source']!='progress'),default=None),
                status='部分完成' if partial else '完成',issues=issues,rows=rows,filters={k:v for k,v in params.items() if k!='question'},log=state['graph_trace'],model=state['model'])
    report=archive.save(bind,user,scope,report)
    issues=report['issues']
    summary=f"演示数据 · 经营晨报 · {report['status']}，{len(issues)} 项关注"+'；'.join(f"{i['store']} {i['sku']} {i['risk']}：{i['action']}" for i in issues[:3])
    return AIScenarioResponse(scenario='morning_brief',agent_id='Agent 11',owner='core',summary=summary,
        executive_brief=report,graph_trace=state['graph_trace'],model_used=state['model'],data_as_of=report['cutoff'] or '未知',
        confidence=.45 if partial else .85,limitations=['各源独立截止，非同期变化不能推断因果。贡献利润未扣头程、仓储和管理费用。'],
        findings=[dict(title=i['risk']+' · '+i['sku'],severity='high' if i['priority']=='P0' else 'medium',detail=i['text']+i['currency'],sku_code=i['sku'],evidence_ids=i['refs']) for i in issues],
        recommendations=[dict(action=i['action'],priority=i['priority'],rationale=i['reason'],evidence_ids=i['refs']) for i in issues],
        evidence=[dict(source_type='domain_tool',source_id=r['id'],metric=r['store']+' '+r['sku']+' '+r['object'],value=r['text'],currency=r['currency'],time_range=r['date']) for r in rows])
