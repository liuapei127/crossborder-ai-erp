from dataclasses import replace
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.ai.copilot import demo
from app.ai.graphs import copilot_graph as graph
from app.core.security import UserContext

US = 'store-amz-us'
USER = UserContext('u', 'u', 'u', 'admin', ('*',), ('*',),
                   allowed_modules=('inventory', 'catalog', 'ads', 'sales', 'finance', 'procurement'))


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(graph.settings, 'copilot_demo_router', True)
    monkeypatch.setattr(demo, 'invoke_qwen_text', Mock(return_value=('unknown', 'mock')))
    monkeypatch.setattr(graph, 'invoke_qwen_text', lambda *a, **kw: (kw['fallback_text'], 'mock'))
    monkeypatch.setattr(graph.tool_registry, 'invoke', Mock(side_effect=AssertionError))
    monkeypatch.setattr(graph, 'lookup', Mock(side_effect=AssertionError))


def classify(q, last=None, user=USER, **extra):
    node = graph.build_copilot_graph(None, user).nodes['classify_intent']
    return node.invoke(dict(question=q, history=[last] if last else [], **extra))


@pytest.mark.parametrize('enabled', [True, False])
@pytest.mark.parametrize('q,expected', [('你好！', '你好'), ('谢谢', '不客气'), ('你好，你能做什么？', '手册'),
                                        ('你是谁', '只读'), ('再见', '再见')])
def test_social_turn(monkeypatch, enabled, q, expected):
    monkeypatch.setattr(graph.settings, 'copilot_demo_router', enabled)
    monkeypatch.setattr(graph.conversation, 'invoke_qwen_text', graph.invoke_qwen_text)
    monkeypatch.setattr(graph, 'append_session_turn', Mock(side_effect=AssertionError))
    result = graph.run_agent_10(None, USER, dict(question=q, session_id='social'))
    assert result.route == 'conversation' and expected in result.summary
    assert not result.evidence and result.answer_status == 'answered'
    demo.invoke_qwen_text.assert_not_called()


def test_mixed_turn_and_followup(monkeypatch):
    monkeypatch.setattr(graph.conversation, 'invoke_qwen_text', graph.invoke_qwen_text)
    monkeypatch.setattr(graph, 'get_session_history', Mock(return_value=[]))
    save = Mock()
    monkeypatch.setattr(graph, 'append_session_turn', save)
    result = graph.run_agent_10(None, USER, dict(question='你好，帮我看看 A100', session_id='sku'))
    assert result.route == 'clarify' and '库存' in result.summary
    assert save.call_args.kwargs['sku_code'] == 'SKU-A100'
    graph.run_agent_10(None, USER, dict(question='谢谢', session_id='sku'))
    save.assert_called_once()
    assert classify('库存', save.call_args.kwargs)['sku_code'] == 'SKU-A100'
    assert not classify('哪些商品快断货了？', save.call_args.kwargs)['sku_code']
    result = graph.run_agent_10(None, replace(USER, role='ops'), dict(question='你好，A100利润多少'))
    assert result.answer_status == 'denied'


def test_semantic_help(monkeypatch):
    monkeypatch.setattr(graph.conversation, 'invoke_qwen_text', graph.invoke_qwen_text)
    demo.invoke_qwen_text.return_value = 'help', 'mock'
    reply = graph.run_agent_10(None, USER, dict(question='说说你擅长哪些事情'))
    assert reply.route == 'conversation' and '只读' in reply.summary
    assert classify('帮我看看 A100')['intent'] == 'clarify'
    demo.invoke_qwen_text.assert_called_once()


def test_no_invented_data(monkeypatch):
    monkeypatch.setattr(graph.conversation, 'invoke_qwen_text', Mock(return_value=('库存 100 件', 'mock')))
    result = graph.run_agent_10(None, USER, dict(question='你好'))
    assert '100' not in result.summary and '你好' in result.summary
    assert 'SKU' not in classify('随便问问')['summary']


@pytest.mark.parametrize('q', ['投放额度想往下调，谁点头才行？', '客人不退货就要退钱得留啥证据',
                               '供应商催款，手续明天补行吗？', '那我能直接把预算减半吗', '没批能不能先付款'])
def test_policy(q):
    assert classify(q)['intent'] == 'knowledge_rag'
    demo.invoke_qwen_text.assert_not_called()


@pytest.mark.parametrize('q', ['今天最该盯哪三件事', '给我来份今天的经营晨报', 'A123最头疼的问题是什么',
                               '今天生意怎么样？', '今日经营概览', '帮我看看今天的经营情况', '今天美国站生意咋样'])
def test_brief_not_sales(q):
    viewer = replace(USER, allowed_modules=(*USER.allowed_modules, 'ai_workbench'))
    state = classify(q, user=viewer)
    assert state['demo_scope']['domain'] == 'brief'
    assert state['intent'] == 'erp_cross_domain'
    assert classify(q, user=replace(viewer, role='ops'))['intent'] == 'permission_denied'


def test_brief_dispatch(monkeypatch):
    from app.ai.graphs import morning_brief_graph
    viewer = replace(USER, allowed_modules=(*USER.allowed_modules, 'ai_workbench'))
    brief = Mock(return_value=graph.AIScenarioResponse(scenario='morning_brief', agent_id='Agent 11',
        owner='core', summary='晨报验证', model_used='mock', data_as_of='2026-12-10', confidence=.8))
    monkeypatch.setattr(morning_brief_graph, 'run_agent_11', brief)
    response = graph.run_agent_10(None, viewer, dict(question='今天最该盯哪三件事'))
    assert '晨报验证' in response.summary and '2026-12-10' in response.summary
    assert response.data_as_of == '2026-12-10'
    brief.assert_called_once_with(None, viewer, {'sales_window_days': 7})


def test_today_overview_scope_and_dates(monkeypatch):
    from app.ai.graphs import morning_brief_graph
    viewer = replace(USER, allowed_modules=(*USER.allowed_modules, 'ai_workbench'))
    brief = Mock(return_value=graph.AIScenarioResponse(
        scenario='morning_brief', agent_id='Agent 11', owner='core', summary='经营晨报',
        model_used='mock', data_as_of='2026-12-11', confidence=.45,
        executive_brief=dict(
            status='部分完成',
            rows=[dict(source='sales', date='2026-12-10'), dict(source='stock', date='2026-12-11')],
            issues=[dict(store=US, sku='SKU-A100', risk='低库存', action='核实可售数量')])))
    monkeypatch.setattr(morning_brief_graph, 'run_agent_11', brief)
    response = graph.run_agent_10(None, viewer, dict(question='你好，美国站今天生意怎么样？'))
    brief.assert_called_once_with(None, viewer, {'store_id': US, 'sales_window_days': 7})
    assert response.answer_status == 'partial' and response.data_as_of == '2026-12-11'
    assert all(s in response.summary for s in ('近 7 天', '2026-12-10', '2026-12-11', '实时'))
    assert '\n- 美国站 SKU-A100 · 低库存。核实可售数量。' in response.summary
    limited = replace(viewer, role='approver', allowed_store_ids=(US,))
    denied = graph.run_agent_10(None, limited, dict(question='英国站今天生意怎么样'))
    assert denied.answer_status == 'denied'
    brief.assert_called_once()


def test_brief_unknown_dates():
    brief = Mock(data_as_of='未知', executive_brief=dict(status='部分完成', rows=[], issues=[]))
    summary = demo.brief_summary(brief, 14)
    assert '销量截止日未知' in summary and '近 14 天' in summary and '部分完成' in summary
    assert '无法判断经营风险' in summary


@pytest.mark.parametrize('q', ['今天销量多少', '今日广告花费', '昨天生意怎么样', '这周生意比上周好吗',
                               '今天生意怎么样，销量多少', '今天生意怎么样，和昨天比呢'])
def test_specific_dates_do_not_become_overviews(q):
    viewer = replace(USER, allowed_modules=(*USER.allowed_modules, 'ai_workbench'))
    assert classify(q, user=viewer)['intent'] == 'clarify'


def test_topic_before_catalog(monkeypatch):
    monkeypatch.setattr(demo, 'product', Mock(side_effect=AssertionError))
    last = dict(topic='退货质检流程是什么', document_versions=['kb_old'])
    _, _, _, pinned = demo.resolve(object(), USER, dict(question='那破损的呢'), None, last, [])
    assert '破损' in pinned and classify('那破损的呢', last)['intent'] == 'knowledge_rag'


def test_spoken_period_and_ambiguous_shipment():
    assert demo.normalize_period('近十七天') == '近17天'
    assert classify('近十四天销量')['demo_scope']['days'] == 14
    assert classify('近三十一天销量')['intent'] == 'clarify'
    assert classify('那批货到底什么时候到')['intent'] == 'clarify'
    assert classify('哪些词花钱没出单')['demo_scope']['domain'] == 'ads'


def test_materials():
    state = classify('那提交前要准备什么', dict(topic='预算审批', document_versions=['kb_old']))
    assert state['document_versions'] == ('kb_old',)
    assert '预算审批' in state['retrieval_query']


@pytest.mark.parametrize('q', ['为什么', '为何如此？', '什么原因', '那排除广告呢'])
def test_profit(q):
    last = dict(sku_code='SKU-A123', profit_scope=dict(days=14, store_id=US))
    state = classify(q, last)
    assert state['demo_scope'] == dict(domain='profit', store_id=US, days=14)
    assert state['sku_code'] == last['sku_code']
    assert classify(q, last, replace(USER, role='ops'))['intent'] == 'permission_denied'
    assert classify(q)['intent'] == 'clarify'
    assert classify('广告表现呢', last)['demo_scope']['domain'] == 'ads'


def test_switch():
    last = classify('美国站A123库存多少')
    state = classify('那A345呢', last, sku_code='SKU-A123')
    assert (state['store_id'], state['sku_code'], state['demo_scope']['domain']) == (US, 'SKU-A345', 'stock')


@pytest.mark.parametrize('raw', ['{"tool":"draft"}', 'stock US', 'profit\nads', None, 'unknown'])
def test_untrusted(raw):
    demo.invoke_qwen_text.return_value = raw, 'mock'
    assert classify('A123还行不行')['intent'] == 'clarify'
    assert demo.invoke_qwen_text.call_args.kwargs['fast']


def test_semantic():
    demo.invoke_qwen_text.return_value = 'profit', 'mock'
    assert classify('A123还行不行', user=replace(USER, role='ops'))['intent'] == 'permission_denied'
    assert classify('还行不行')['intent'] == 'clarify'
    graph.settings.copilot_demo_router = False
    assert classify('A123还行不行')['intent'] == 'clarify'
    assert demo.invoke_qwen_text.call_count == 2


def test_catalog():
    with Session(create_engine('sqlite://')) as db:
        sql = db.connection().exec_driver_sql
        sql('CREATE TABLE products(id int, name text)')
        sql('CREATE TABLE skus(id int, product_id int, sku_code text, title text)')
        sql('CREATE TABLE listings(sku_id int, store_id text)')
        sql("INSERT INTO products VALUES (1,'桌面收纳架')")
        sql("INSERT INTO skus VALUES (1,1,'X','黑色架'),(2,1,'Y','黑色架'),(3,1,'SECRET','黑色架')")
        sql("INSERT INTO listings VALUES (3,'private')")
        user = replace(USER, role='ops', allowed_store_ids=(US,))

        def match():
            return demo.product(db, user, '黑架子美国仓剩几件', set())

        with pytest.raises(ValueError, match='未匹配'):
            match()
        sql("INSERT INTO listings VALUES (1,'store-amz-us')")
        assert match() == 'X'
        sql("INSERT INTO listings VALUES (2,'store-amz-us')")
        with pytest.raises(ValueError, match='X.*Y') as err:
            match()
        assert 'SECRET' not in str(err.value)


@pytest.mark.parametrize('q,tool,result', [
    ('A123要进多少件才够一个月', 'get_replenishment_calculation',
     dict(recommended_qty=35, demand_scope={'resolved': True}, blocks=[], data_as_of='2026-01-01')),
    ('美国站最近咋样', 'get_sku_sales_metrics', dict(date_range='week', items=[dict(
        store_id=US, sku_code='SKU-X', recent_7d_qty=35, prev_7d_qty=12)]))])
def test_reports(q, tool, result):
    invoke = graph.tool_registry.invoke
    invoke.side_effect = None
    invoke.return_value = result
    response = graph.run_agent_10(None, USER, dict(question=q))
    assert '35' in response.summary and response.evidence[0].source_id == tool
    assert invoke.call_count == 1 and invoke.call_args.args == (tool,)


def test_session_isolation(monkeypatch):
    from app.ai.graphs import profit_attribution_graph
    scope = dict(days=14, store_id=US, sku_code='SKU-A123')
    last = dict(sku_code='SKU-A123', profit_scope=scope, scope=graph.scope_key(USER))
    monkeypatch.setattr(graph, 'get_session_history', lambda uid, role, sid: [last] if sid == 'one' else [])
    monkeypatch.setattr(graph, 'append_session_turn', Mock())
    answer = Mock(profit_analysis={'scope': scope}, graph_trace=[])
    answer.model_dump.return_value = dict(summary='分析结果', profit_analysis=answer.profit_analysis)
    analyze = Mock(return_value=answer)
    monkeypatch.setattr(profit_attribution_graph, 'analyze_profit', analyze)
    params = dict(question='为什么', session_id='one')
    assert graph.run_agent_10(Mock(), USER, params).summary == '分析结果'
    assert analyze.call_args.args[2] == dict(question='为什么', sku_code='SKU-A123', sales_window_days=14, store_id=US)
    assert graph.run_agent_10(Mock(), USER, dict(params, session_id='two')).route == 'clarify'
    assert graph.run_agent_10(Mock(), replace(USER, allowed_store_ids=('other',)), params).route == 'clarify'
    analyze.assert_called_once()


def test_ad_window():
    invoke = graph.tool_registry.invoke
    invoke.side_effect = None
    row = dict(store_id=US, sku_code='SKU-A123', campaign_ids=['sp'], currency='USD',
               attribution_window='7d_click', spend='35', attributed_sales='70', acos_pct=50, roas=2)
    invoke.return_value = dict(date_range='fortnight', items=[row, dict(row, store_id='other', spend='999')])
    result = graph.run_agent_10(None, USER, dict(question='美国站A123近14天广告花费多少'))
    assert invoke.call_args.kwargs['metrics_only'] and invoke.call_args.kwargs['days'] == 14
    assert '35' in result.summary and '999' not in result.summary
    assert result.evidence[0].currency == 'USD'


@pytest.mark.parametrize('q', ['昨天销量', '本月销量', '昨日广告花费', '昨天广告花费', '广告CTR', '近7天还是14天销量'])
def test_invalid_report(q):
    result = graph.run_agent_10(None, USER, dict(question='美国站A123' + q))
    assert result.route == result.answer_status == 'clarify'
    assert any(step.node == 'classify_intent' and step.status == 'clarify' for step in result.graph_trace)
    graph.tool_registry.invoke.assert_not_called()


def test_attribution_not_period():
    invoke = graph.tool_registry.invoke
    invoke.side_effect = None
    invoke.return_value = dict(date_range='week', items=[])
    graph.run_agent_10(None, USER, dict(question='美国站A123广告14天点击归因花费多少'))
    assert invoke.call_args.kwargs['days'] == 7
    assert invoke.call_args.kwargs['attribution_window'] == '14d_click'


@pytest.mark.parametrize('scope,sku,store', [('全店', None, US), ('全部商品', None, US),
                                            ('全部店铺', 'SKU-A123', None), ('全部店铺全部商品', None, None)])
def test_reset_sales_scope(monkeypatch, scope, sku, store):
    last = dict(sku_code='SKU-A123', demo_scope=dict(domain='sales', store_id=US), scope=graph.scope_key(USER))
    monkeypatch.setattr(graph, 'get_session_history', lambda *args: [last])
    monkeypatch.setattr(graph, 'append_session_turn', Mock())
    invoke = graph.tool_registry.invoke
    invoke.side_effect = None
    invoke.return_value = dict(date_range='week', items=[])
    result = graph.run_agent_10(None, USER, dict(question=f'那{scope}销量呢', session_id='one'))
    assert result.route == 'erp_cross_domain'
    assert (invoke.call_args.kwargs['sku_code'], invoke.call_args.kwargs['store_id']) == (sku, store)


@pytest.mark.parametrize('scope', ['全部仓', '各仓'])
def test_reset_stock(scope):
    last = dict(sku_code='SKU-A123', demo_scope=dict(domain='stock'), warehouse_id='wh-us', fba_only=True)
    state = classify(f'那{scope}库存呢', last)
    assert state['sku_code'] == 'SKU-A123' and not state['warehouse_id'] and not state['fba_only']


def test_stock_modifier():
    with Session(create_engine('sqlite://')) as db:
        state = graph.build_copilot_graph(db, USER).nodes['classify_intent'].invoke(dict(question='目前库存怎么样'))
        assert state['demo_scope']['domain'] == 'stock' and not state['sku_code']


@pytest.mark.parametrize('q,data', [
    ('A123补货建议', dict(demand_scope=dict(resolved=False), blocks=[])),
    ('A123销量', dict(date_range='week', items=[dict(store_id=US, sku_code='SKU-A123', incomplete=True)]))])
def test_missing_values(q, data):
    graph.tool_registry.invoke.side_effect = None
    graph.tool_registry.invoke.return_value = data
    result = graph.run_agent_10(None, USER, dict(question=q))
    assert result.answer_status == 'partial' and result.confidence == 0 and not result.evidence
