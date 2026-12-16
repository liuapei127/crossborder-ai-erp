"""Qwen selects bounded, redacted views. No model text enters the stock report."""
import json
from time import monotonic
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from app.ai.llm import get_qwen_chat_model
from app.core.config import settings
from app.ai.schemas import GraphStepTrace

VIEWS = {'需求': ('daily', 'cover', 'gap'), '库龄': ('aged', 'unknown', 'slow'),
         '冻结': ('reserved', 'damaged'), '待检': ('inspection_hold', 'resale'),
         '供给': ('inbound', 'incoming'), '仓间余量': ('gap', 'moves')}


class State(TypedDict):
    evidence: dict
    choice: dict
    result: str


def investigate(rows, trace):
    fallback = 'deterministic-fallback'
    if not rows:
        return fallback, '范围内暂无库存记录'
    started = monotonic()
    model_name = '未配置'
    # Only anonymized row ordinals are visible outside the service.
    index = {f'E{i}': r for i, r in enumerate(rows[:12], 1)}
    brief = {k: [v['reason'], v['priority'], v['issues']] for k, v in index.items()}

    def choose(state):
        nonlocal model_name
        remaining = 32 - (monotonic() - started)
        if remaining < 1:
            raise TimeoutError
        model = get_qwen_chat_model(fast=True, timeout=min(remaining, 12), max_retries=0, temperature=0)
        if model is None:
            raise RuntimeError('disabled')
        model_name = model.model_name
        seen = state['evidence']
        tools = [k for k in VIEWS if k not in seen] if len(seen) < 2 else []
        prompt = ('你是库存复核员。只返回JSON对象，不要推理过程。根据异常选择最需补证的一行和工具。'
                  '补查格式 {"id":"E1","tool":"需求"}，只选可用工具。至少查一次。'
                  '已有证据后可结束，无工具必须结束。结束时选已查的一项作为首要复核依据，'
                  '格式 {"id":"E1","focus":"需求"}，id须与该证据一致。')
        if not tools:
            prompt = ('你是库存复核员。只输出单个JSON对象，格式为 {"focus":"类别名"}。'
                      '选择最重要的一项证据，类别名只能是：' + '或'.join(seen))
        t = monotonic()
        response = model.bind(response_format={'type': 'json_object'}, max_tokens=120).invoke([
            ('system', prompt), ('human', json.dumps(dict(rows=brief, tools=tools, evidence=seen), ensure_ascii=False))])
        trace.append(GraphStepTrace(node='qwen_select', summary=f'{model_name} · {int((monotonic()-t)*1000)} ms'))
        if monotonic()-started > 32:
            raise TimeoutError
        c = json.loads(response.content)
        if not tools and isinstance(c, dict) and set(c) == {'focus'}:
            c['id'] = seen[c['focus']]['id']
        key = c['id']
        if key not in index:
            raise ValueError
        if set(c) == {'id', 'tool'} and c['tool'] in tools:
            return {'choice': c}
        if set(c) != {'id', 'focus'} or seen[c['focus']]['id'] != key:
            raise ValueError
        r = index[key]
        reason = {'需求':'销售样本决定覆盖是否可信', '库龄':'批次余量才能证实积压',
                  '冻结':'已锁和次品不可重复分配', '待检':'复检放行前不能作供给',
                  '供给':'到货时点可能晚于耗尽日', '仓间余量':'源仓需保留安全量'}[c['focus']]
        return {'result': f"模型建议优先核对 {key} 的{c['focus']}：{reason}。该仓标记为{r['reason']}。"}

    def inspect(state):
        key, tool = state['choice']['id'], state['choice']['tool']
        row = index[key]
        facts = {k: row[k] for k in VIEWS[tool] if k != 'moves'}
        if tool == '仓间余量':
            facts['candidate'] = sum(m['qty'] for m in row['moves'])
        trace.append(GraphStepTrace(node='inspect_' + tool, summary=key + ' · ' + tool))
        return {'evidence': {**state['evidence'], tool: dict(id=key, facts=facts)}}

    graph = StateGraph(State)
    graph.add_node('choose', choose)
    graph.add_node('inspect', inspect)
    graph.add_edge(START, 'choose')
    graph.add_conditional_edges('choose', lambda s: END if s['result'] else 'inspect')
    graph.add_edge('inspect', 'choose')
    try:
        result = graph.compile().invoke(dict(evidence={}, choice={}, result=''), {'recursion_limit': 7})
        return settings.model_label(model_name), result['result']
    except Exception as exc:
        trace.append(GraphStepTrace(node='fallback', status='fallback',
            summary=f'{model_name} · {type(exc).__name__} · {int((monotonic()-started)*1000)} ms'))
        return fallback, '模型不可用、超时或引用无效，已降级为规则诊断。'
