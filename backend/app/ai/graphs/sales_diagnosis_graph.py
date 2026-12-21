import json
import re
from datetime import date
from time import monotonic
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from app.ai.agents.sales_ads.sales_diagnosis.evidence import MODULES, allowed, investigate
from app.ai.agents.sales_ads.sales_diagnosis.metrics import Report
from app.ai.llm import get_qwen_chat_model
from app.ai.schemas import AIScenarioResponse, EvidenceItem, FindingItem, GraphStepTrace, RecommendationItem
from app.core.config import settings
from app.domains.catalog.service import CatalogScope
from app.models.entities import SKU


class Decision(BaseModel):
    model_config = ConfigDict(extra='forbid')
    tool: str
    evidence_id: str


class State(TypedDict):
    remaining: list[str]
    checks: dict
    next_tool: str
    failure: str


def decide(payload, timeout):
    model = get_qwen_chat_model(temperature=0, timeout=timeout, max_retries=0)
    if model is None:
        raise RuntimeError('unavailable')
    output = model.with_structured_output(Decision, method='function_calling').invoke([
        ('system', '你是销售调查员。结合两期销量和新证据，从 available 中选择一个最能验证或反驳候选原因的工具。'
         'stock盘点、ads广告、reviews低星评价、returns退货、price成交价、competitor竞品、dispatch履约。'
         '若没有异常，只从 monitor(观察趋势)、pending(核实待办)中选择可用动作。'
         'evidence_id 必须原样复制 latest_id。只返回工具选择和引用，不输出分析过程。'),
        ('human', json.dumps(payload, ensure_ascii=False)),
    ])
    return Decision.model_validate(output)


def run_checks(db, user, report, row, ref, response):
    options = allowed(db, user, report)
    restricted = sorted(set(MODULES) - set(options))
    if restricted:
        response.limitations.append('权限受限：' + '、'.join(restricted))
    deadline = monotonic() + 25

    def plan(state):
        choices, checks = state['remaining'], state['checks']
        latest = list(checks)[-1] if checks else ref
        failure = state['failure']
        if not failure:
            try:
                budget = deadline - monotonic()
                if budget < 0.5:
                    raise TimeoutError
                payload = dict(available=choices, latest_id=latest, evidence={
                    ref: row.model_dump(mode='json', exclude={'sku_code'}), **checks})
                decision = decide(payload, min(10, budget))
                if monotonic() > deadline:
                    raise TimeoutError
                if decision.tool not in choices or decision.evidence_id != latest:
                    raise ValueError('invalid decision')
                response.model_used = settings.model_label(settings.llm_model)
                response.graph_trace.append(GraphStepTrace(node='qwen_plan', summary=f'{latest} → {decision.tool}'))
                return {'next_tool': decision.tool}
            except Exception as exc:
                failure = ('超时' if 'timeout' in type(exc).__name__.lower() else
                           '工具或引用无效' if isinstance(exc, ValueError) else '模型调用失败')
                response.graph_trace.append(GraphStepTrace(node='qwen_plan', status='fallback', summary=failure))
        return {'next_tool': choices[0], 'failure': failure}

    def execute(state):
        tool = state['next_tool']
        key = f'E{len(state["checks"]) + 1}'
        try:
            check = investigate(db, user, report, row, tool)
        except (ValueError, PermissionError):
            response.graph_trace.append(GraphStepTrace(node=tool, status='failed', summary='证据不可用'))
            return {'failure': '取证失败', 'next_tool': ''}
        value = check.model_dump()
        response.graph_trace.append(GraphStepTrace(node=tool, summary=f'{key} {check.verdict}'))
        response.evidence.append(EvidenceItem(evidence_id=key, source_type='domain_tool', source_id=tool,
            metric=check.hypothesis, value=value, scope=f'{report.store_id} · {row.sku_code}',
            time_range=f'{report.first} ~ {report.end}'))
        response.findings.append(FindingItem(title=f'{check.hypothesis} · {check.verdict}', sku_code=row.sku_code,
            detail='；'.join([check.observation, check.counter, check.timing, check.gap]), evidence_ids=[ref, key]))
        response.recommendations.append(RecommendationItem(action=check.action, evidence_ids=[key],
            priority='P1' if check.verdict == '待验证' else 'P2', rationale=check.gap))
        return {'checks': {**state['checks'], key: value},
                'remaining': [t for t in state['remaining'] if t != tool]}

    def route(state):
        return 'plan' if state['next_tool'] and state['remaining'] and len(state['checks']) < 3 else END

    graph = StateGraph(State)
    graph.add_node('plan', plan)
    graph.add_node('execute', execute)
    graph.add_edge(START, 'plan')
    graph.add_edge('plan', 'execute')
    graph.add_conditional_edges('execute', route)
    result = graph.compile().invoke(dict(remaining=options, checks={}, next_tool='',
        failure='' if settings.qwen_enabled else settings.channel_status), {'recursion_limit': 9})
    if result['failure']:
        response.limitations.append('降级：' + result['failure'] + '，仅使用已核验事实与规则')
        response.answer_status = 'partial'
    response.missing_items = result['remaining']
    if result['remaining']:
        response.limitations.append('三步内未查：' + '、'.join(result['remaining']))


def monitor(reports, response):
    if not settings.qwen_enabled:
        response.limitations.append(settings.channel_status+'，按规则监测')
        return
    actions = {'monitor': '持续观察下一个同长度窗口'}
    if any(e.evidence_id == 'O1' for e in response.evidence):
        actions['pending'] = '先核实当前异常订单'
    try:
        choice = decide(dict(available=list(actions), latest_id='S1', evidence={
            f'S{i+1}': r.total.signal for i, r in enumerate(reports)}), 10)
        if choice.evidence_id != 'S1' or choice.tool not in actions:
            raise ValueError
        response.graph_trace.append(GraphStepTrace(node='qwen_monitor', summary=actions[choice.tool]))
        response.model_used = settings.model_label(settings.llm_model)
        response.summary += actions[choice.tool] + '。'
    except Exception as exc:
        reason = '超时' if 'timeout' in type(exc).__name__.lower() else '模型或输出不可用'
        response.graph_trace.append(GraphStepTrace(node='qwen_monitor', status='fallback', summary=reason))
        response.limitations.append(f'监测建议降级：{reason}')


def describe(row):
    pct = f'{row.pct:+g}%' if row.pct is not None else '比例不可算'
    delta = f'{row.delta:+d}' if row.delta is not None else '待核'
    a, b = (v if v is not None else '缺日' for v in (row.previous, row.current))
    return f'{a}→{b} 件（{delta}，{pct}）{row.signal}' + (
        f'，首个同向偏离日 {row.onset}' if row.onset and row.signal != '平稳' else '')


def review_status(row):
    """Use the same comparable population for the monitor and investigation."""
    if row.previous is None or row.current is None or row.previous < 10:
        return 'insufficient'
    if row.signal in ('明显下降', '记录归零', '明显增长'):
        return 'alert'
    return 'normal'


def diagnose(db, user, params, metrics):
    if params.get('warehouse_id'):
        user.require_warehouse_access(params['warehouse_id'])
        raise ValueError('销售订单无仓库维度，请按店铺查询')
    reports = [Report.model_validate(r) for r in metrics['reports']]
    # Only enrich rows already in the authorized sales report. Neither titles
    # nor display metadata are passed to the model or shared metrics reader.
    codes = {row.sku_code for report in reports for row in report.ranking if row.sku_code}
    titles = {}
    if codes and user.can_access_module('catalog'):
        catalog = CatalogScope(db, user)
        titles = dict(db.execute(select(SKU.sku_code, SKU.title).where(
            SKU.sku_code.in_(codes), catalog.sku_filter())).all())
    first = reports[0]
    response = AIScenarioResponse(scenario='sales_anomaly', agent_id='Agent 04', owner='sales_ads',
        summary='【演示数据】', data_as_of=metrics['date_range'], model_used='deterministic',
        answer_status='answered', confidence=0.6,
        graph_trace=[GraphStepTrace(node='get_sku_sales_metrics', summary=f'核对 {len(reports)} 家店铺')],
        limitations=[f'截止 {first.end}（按自然日；演示默认 2026-12-10），对比紧邻前 {first.days} 天。'
                     '计已付款、部分发货、已发货、已送达；当前待办不限日期。',
                     '无同步完成凭证。无店铺订单日按缺失处理；有订单日的零仅代表未见有效成交。',
                     '起点为本期与前期对应日首次同向偏离，非因果起点。SKU 贡献为本期减上期件数，因素可能重叠，不分摊因果比例。',
                     '无完整流量，不能断言转化率变化。'])
    if (date.today() - first.end).days > 1:
        response.limitations.append('历史窗口已过期，不代表实时销量或库存。')
    if params.get('sku_code'):
        response.limitations.append('未配对订单不归入 SKU，请清空 SKU 后查看。')
    claim = re.search(r'(?:下降|下滑|跌了?)\s*(\d+(?:\.\d+)?)\s*[%％]', params.get('question') or '')
    candidates = [(report, row, f'S{i}') for i, report in enumerate(reports, 1) for row in report.ranking
                  if review_status(row) == 'alert']
    focus = None
    if candidates and not (claim and len(reports) > 1):
        focus = min(candidates, key=lambda c: (c[1].delta >= 0, -abs(c[1].delta)))
    for i, report in enumerate(reports):
        ref = f'S{i+1}'
        total = report.total
        text = report.store_id + ' ' + describe(total)
        if claim:
            if total.pct is None:
                text += '，无法验证所述降幅'
            elif total.pct != -float(claim[1]):
                text += f'，与所述下降 {claim[1]}% 不符'
        response.summary += text + '。'
        display = report.model_dump(mode='json')
        for item, row in zip(display['ranking'], report.ranking, strict=True):
            item.update(sku_title=titles.get(row.sku_code), review_status=review_status(row),
                        priority_review=bool(focus and report is focus[0] and row is focus[1]))
        response.evidence.append(EvidenceItem(source_type='domain_tool', source_id='get_sku_sales_metrics',
            evidence_id=ref, scope=report.store_id, metric='销量调查', value=display,
            time_range=f'{report.first} ~ {report.end}'))
        if report.missing:
            response.answer_status = 'partial'
            response.recommendations.append(RecommendationItem(action=f'{report.store_id} 先核实订单同步批次',
                priority='P0', rationale=f'缺 {len(report.missing)} 天，暂停归因', evidence_ids=[ref]))
        for row in report.ranking:
            if row.delta:
                response.findings.append(FindingItem(title=f'{report.store_id} · {row.sku_code}',
                    detail=describe(row), sku_code=row.sku_code, evidence_ids=[ref]))
    for i, item in enumerate(metrics['anomalies']):
        label = ('MSKU 未配对' if item['status'] == 'mapping_exception' else
                 '订单冻结' if item['review_status'] == 'frozen' else '待核实订单')
        key = f'O{i+1}'
        response.evidence.append(EvidenceItem(source_type='erp_table', source_id=item['order_no'],
            evidence_id=key, metric=label, value=item))
        response.findings.append(FindingItem(title=label, severity='high', detail=item['order_no'], evidence_ids=[key]))
    if metrics['anomalies']:
        response.summary += f'当前待处理 {len(metrics["anomalies"])} 单。'
        response.recommendations.append(RecommendationItem(action='复核冻结、审核状态与 MSKU 映射',
            rationale='待处理不等于期内损失', evidence_ids=['O1']))
    if claim and len(reports) > 1:
        response.answer_status = 'clarify'
        response.summary += '请指定要核对降幅的店铺。'
    elif focus:
        report, row, ref = focus
        response.summary += f'优先核查 {report.store_id} · {row.sku_code}（{row.delta:+d} 件）；其余 SKU 未深入取证。'
        run_checks(db, user, report, row, ref, response)
    else:
        response.summary += '未发现满足条件的可比 SKU 异常，不做原因推断。'
        if response.answer_status == 'answered':
            monitor(reports, response)
    return response
