from app.ai.graphs import copilot_graph as graph
from app.core.security import MODULES, UserContext


def test_inventory_followup_reads_current_balance(monkeypatch):
    calls = []

    def invoke(name, **kwargs):
        calls.append((name, kwargs['sku_code']))
        row = dict(sku_code='SKU-A100', warehouse_code='FBA-US', stock_pool='B_FBA',
                   available=18, inbound=20, timely_inbound=0, cover_days=3.4,
                   avg_age_days=18, risk_tag='normal')
        return {'items': [row], 'as_of': '2026-12-10'}

    monkeypatch.setattr(graph.tool_registry, 'invoke', invoke)
    monkeypatch.setattr(graph, 'invoke_qwen_text', lambda *a, **kw: ('无在途补货', 'mock'))
    user = UserContext('test', 'admin', '管理员', 'admin', (), (), allowed_modules=MODULES)
    engine = graph.build_copilot_graph(None, user)
    for question in ['那它还能卖几天？', '在途呢？', '够用多久？']:
        state = engine.invoke({'question': question, 'history': [
            {'role': 'assistant', 'sku_code': 'SKU-A100', 'content': '无在途补货'}]})
        assert calls == [('get_sku_inventory', 'SKU-A100')]
        calls.clear()
        assert '无在途' not in state['summary']
        assert '在途 20 件' in state['summary'] and '3.4 天' in state['summary']
        assert any(e['metric'].endswith('在途数量') and e['value'] == 20 for e in state['evidence'])


def test_missing_inbound_is_not_zero():
    assert '在途 未知' in graph._stock_facts({}, 'inbound')
    assert '在途 0 件' in graph._stock_facts({'inbound': 0}, 'inbound')
    assert '无法确认' in graph._stock_summary({'items': []}, 'available')
