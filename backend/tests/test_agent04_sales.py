from dataclasses import replace
from datetime import date, datetime

import pytest

from app.ai.agents.sales_ads.tools import run_agent_04
from app.ai.agents.sales_ads.sales_diagnosis.metrics import compare
from app.ai.graphs import sales_diagnosis_graph as graph
from app.core.database import SessionLocal
from app.core.security import MODULES, UserContext
from app.models.entities import (AdDailyFact, InventoryBalance, SalesOrder, SalesOrderItem,
                                 ProductReview, StocktakeSnapshot, StocktakeItem)
from app.seed import US, UK

ADMIN = UserContext('a', 'a', 'a', 'admin', (), (), allowed_modules=MODULES)
PARAMS = dict(store_id=US, as_of='2025-05-14', question='销量下降35%吗？')


@pytest.fixture
def sample(fresh_demo_db):
    with SessionLocal() as db:
        for i in range(14):
            day = date(2025, 5, i + 1)
            quantities = (15 if i < 2 else 10, 2 if i == 0 else 3) if i < 7 else (5, 6 if i == 7 else 4)
            key = f's04-{i}'
            db.add(SalesOrder(id=key, order_no=key, platform_order_no=key, store_id=US, order_date=day,
                status='paid', items=[SalesOrderItem(id=f'{key}-{j}', sku_id=sku, ordered_qty=qty, unit_price=10)
                    for j, (sku, qty) in enumerate(zip(('sku-a100', 'sku-a200'), quantities))]))
            db.add(AdDailyFact(id=key, store_id=US, sku_id='sku-a100', campaign_id='cmp-a100',
                               fact_date=day, spend=20 if i >= 7 else 10, attributed_sales=20))
        db.add(ProductReview(id='s04', review_no='s04', store_id=US, sku_id='sku-a100', rating=1,
                             topic='test', content='private-text', created_at=datetime(2025, 5, 10)))
        db.add(SalesOrder(id='other04', order_no='other04', platform_order_no='other04', store_id=UK,
            order_date=date(2025, 5, 9), status='paid', items=[SalesOrderItem(id='other04', sku_id='sku-a100',
                                                                            ordered_qty=1000, unit_price=1)]))
        db.flush()
        yield db


def test_contributions_and_counterevidence(sample, monkeypatch):
    seen = []
    def choose(payload, timeout):
        assert 'private-text' not in str(payload)
        seen.append(payload['latest_id'])
        return graph.Decision(tool=['ads', 'reviews', 'stock'][len(seen)-1], evidence_id=seen[-1])
    monkeypatch.setattr(graph.settings, 'dashscope_api_key', 'mock')
    monkeypatch.setattr(graph, 'decide', choose)
    sample.add(StocktakeSnapshot(id='04', stocktake_no='04', warehouse_id='wh-fba-us', status='posted',
        posted_at=datetime(2025, 5, 7), created_by='admin', items=[StocktakeItem(id='04', sku_id='sku-a100',
            book_on_hand=0, counted_on_hand=0)]))
    sample.flush()
    response = run_agent_04(sample, ADMIN, PARAMS)
    report = response.evidence[0].value
    assert [r['delta'] for r in report['ranking']] == [-45, 10]
    assert report['total']['previous'] == 100 and report['total']['current'] == 65
    assert report['total']['pct'] == -35 and report['total']['onset'] == '2025-05-08'
    assert seen == ['S1', 'E1', 'E2']
    assert '花费未降' in str(response) and '晚于波动' in str(response) and '零库存 2025-05-07' in str(response)
    assert 'private-text' not in str(response) and '转化率' in str(response)
    assert not response.draft_ref and not sample.dirty and not sample.new and not sample.deleted


@pytest.mark.parametrize('mode', ['invalid', 'repeat', 'timeout', 'ref', 'offline'])
def test_guard(sample, monkeypatch, mode):
    def decide(payload, timeout):
        if mode == 'timeout':
            raise TimeoutError
        return graph.Decision(tool='write' if mode == 'invalid' else 'stock',
                              evidence_id='fake' if mode == 'ref' else payload['latest_id'])
    monkeypatch.setattr(graph.settings, 'dashscope_api_key', '' if mode == 'offline' else 'mock')
    monkeypatch.setattr(graph, 'decide', decide)
    sample.get(InventoryBalance, 'inv-a100-fba').on_hand = 0
    sample.flush()
    for _ in range(2):
        result = run_agent_04(sample, ADMIN, {**PARAMS, 'question': '下降30%'})
        assert '不符' in result.summary and '降级' in str(result.limitations)
        assert '当前低库存不能证明' in str(result)
        assert len({e.source_id for e in result.evidence if e.source_id in graph.MODULES}) == 3
        assert not sample.dirty and not sample.new and not result.draft_ref


def test_scope_and_missing(sample, monkeypatch):
    monkeypatch.setattr(graph.settings, 'dashscope_api_key', '')
    user = replace(ADMIN, role='ops', allowed_store_ids=(US,), allowed_modules=('sales',))
    for scope in [dict(store_id=UK), dict(warehouse_id='wh-fba-us')]:
        with pytest.raises(PermissionError):
            run_agent_04(sample, user, scope)
    result = run_agent_04(sample, user, PARAMS)
    assert '权限受限' in str(result) and 'private-text' not in str(result)
    assert not any(e.source_id in ('stock', 'reviews', 'ads') for e in result.evidence)
    result = run_agent_04(sample, user, {**PARAMS, 'as_of': '2025-05-15'})
    assert result.evidence[0].value['total']['current'] is None
    assert '过期' in str(result) and len(result.graph_trace) == 1
    with pytest.raises(ValueError):
        run_agent_04(sample, user, dict(sales_window_days=31))


@pytest.mark.parametrize('daily,signal,pct', [([0, 5], '上期为零', None), ([12, 0], '记录归零', -100),
    ([1, 3], '小基数', 200), ([12, 12], '平稳', 0), ([None, 2], '覆盖不足', None)])
def test_boundaries(daily, signal, pct):
    row = compare('sku', daily, date(2025, 5, 2))
    assert signal in row.signal and row.pct == pct


def test_pending_is_not_a_sku_and_currencies_do_not_mix(sample, monkeypatch):
    monkeypatch.setattr(graph.settings, 'dashscope_api_key', '')
    sample.add(SalesOrder(id='unmatched04', order_no='unmatched04', platform_order_no='unmatched04',
        store_id=US, order_date=date(2025, 1, 1), status='mapping_exception', review_status='frozen',
        msku_raw='UNMAPPED-04'))
    sample.add(AdDailyFact(id='gbp04', store_id=US, sku_id='sku-a100', campaign_id='cmp-a100',
        currency='GBP', fact_date=date(2025, 5, 12), spend=634, attributed_sales=10))
    sample.flush()
    all_rows = run_agent_04(sample, ADMIN, PARAMS)
    assert 'UNMAPPED-04' in str(all_rows)
    assert 'GBP 7d_click 缺日' in str(all_rows) and '634.00' not in str(all_rows)
    assert '70.00→140.00' in str(all_rows)
    single = run_agent_04(sample, ADMIN, dict(**PARAMS, sku_code='SKU-A100'))
    assert 'UNMAPPED-04' not in str(single)
    assert single.evidence[0].value['total']['delta'] == -45
    assert '不符' in single.summary


def test_other_checks_and_warehouse_guard(sample, monkeypatch):
    monkeypatch.setattr(graph.settings, 'dashscope_api_key', '')
    report = graph.Report.model_validate(run_agent_04(sample, ADMIN, PARAMS).evidence[0].value)
    row = report.ranking[0]
    restricted = replace(ADMIN, role='ops', allowed_store_ids=(US,), allowed_warehouse_ids=('wh-sz-cn',))
    with pytest.raises(PermissionError):
        graph.investigate(sample, restricted, report, row, 'stock')
    for tool in ('dispatch', 'returns', 'competitor'):
        assert graph.investigate(sample, restricted, report, row, tool).gap
