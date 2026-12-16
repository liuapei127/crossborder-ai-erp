import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.ai.agents.inventory.stock_health.plans import simulate
from app.ai.graphs import inventory_health_graph as graph
from app.core.database import SessionLocal
from app.domains.procurement.allocation import split
from app.main import app
from app.models.entities import InventoryBalance, InventoryTransaction, FbaShipmentPlan, AIActionDraft

client = TestClient(app)
url = '/api/ai/scenarios/inventory_health'


@pytest.mark.parametrize('days,plan,qty,left,early', [
    (2, 0, 40, 15, 15), (None, 0, 0, 55, 55), (9, 0, 40, 15, 55), (2, 10, 30, 15, 15)])
def test_bounds(days, plan, qty, left, early):
    assert InventoryBalance(on_hand=100, reserved=20, damaged=5, inspection_hold=10).available == 65
    m = simulate(100-plan, 60, 55-plan, days, 5)
    assert (m['qty'], m['residual'], m['before_arrival']) == (qty, left, early)
    assert sum(split(37, {'a': 2, 'b': 3}).values()) == 37


@pytest.mark.parametrize('bad', [{'id':'E9','tool':'需求'}, {'id':'E1','tool':'调拨'},
                                  {'id':'E1','tool':'需求'}, {'id':'E1','focus':'供给'}])
def test_reject_invalid_or_repeated(monkeypatch, bad):
    model = SimpleNamespace(model_name='mock', bind=lambda **_: model,
        invoke=lambda _: SimpleNamespace(content=json.dumps(bad)))
    monkeypatch.setattr(graph, 'get_qwen_chat_model', lambda **_: model)
    row = dict(reason='缺货', priority='P0', issues=[], daily=1, cover=2, gap=3)
    assert graph.investigate([row], [])[0] == 'deterministic-fallback'


def balances():
    with SessionLocal() as db:
        return [sorted(map(str, db.execute(select(t.__table__)).all())) for t in
                (InventoryBalance, InventoryTransaction, FbaShipmentPlan, AIActionDraft)]


def test_snapshot(fresh_demo_db, monkeypatch):
    monkeypatch.setattr(graph, 'get_qwen_chat_model', lambda **_: None)
    before = balances()
    headers = {'X-Demo-User': 'admin'}
    for _ in range(2):
        result = client.post(url, headers=headers, json={'sku_code':'SKU-A100'})
        assert result.status_code == 200, result.text
        rows = result.json()['stock_health']['rows']
        assert rows and all(len(r['options']) == 5 for r in rows)
    assert balances() == before
    assert client.post(url, headers=headers, json={'extra':{'store_id':'x'}}).status_code == 422


def test_snapshot_changed(fresh_demo_db, monkeypatch):
    from app.ai.agents.inventory import stock_health
    original = stock_health.snapshot
    calls = iter([1, 2])

    def changed(*args):
        result = original(*args)
        result['rows'][0]['available'] = next(calls)
        return result

    monkeypatch.setattr(stock_health, 'snapshot', changed)
    monkeypatch.setattr(graph, 'get_qwen_chat_model', lambda **_: None)
    response = client.post(url, headers={'X-Demo-User':'admin'}, json={'sku_code':'SKU-A100'})
    assert response.status_code == 400 and '重新查询' in response.text


def test_sampling_and_permissions(fresh_demo_db, monkeypatch):
    from datetime import date
    from app.domains.procurement import service
    monkeypatch.setattr(graph, 'get_qwen_chat_model', lambda **_: None)
    headers = {'X-Demo-User':'admin'}
    params = {'sku_code':'SKU-A100','extra':{'site':'US'}}
    monkeypatch.setattr(service, 'decision_day', lambda: date(2026,12,16))
    row, = client.post(url, headers=headers, json=params).json()['stock_health']['rows']
    assert row['cover'] == 3.4 and row['sales']['7'] == 37 and row['available'] == 18
    assert row['priced'] + row['unpriced'] == row['on_hand']
    monkeypatch.setattr(service, 'decision_day', lambda: date(2026,12,19))
    stale, = client.post(url, headers=headers, json=params).json()['stock_health']['rows']
    assert stale['cover'] is None and stale['samples'][0]['status'] == 'expired'
    wh = {'X-Demo-User':'wh_wang'}
    assert client.post(url, headers=wh, json={'warehouse_id':'wh-fba-uk'}).status_code == 403
    report = client.post(url, headers=wh, json={}).json()
    assert 'capital' not in str(report) and report['stock_health']['rows']


def test_lot_resale_is_not_loose_or_old(monkeypatch):
    from datetime import date
    from decimal import Decimal
    from app.ai.agents.inventory.stock_health import facts
    user = SimpleNamespace(require_warehouse_access=lambda wid: None, can_view_cost=True,
                           can_view_money=True, can_access_module=lambda module: True)
    batch = SimpleNamespace(qty_remaining=6, qty_received=20, received_date=date(2026, 1, 1),
                            batch_no='LOT', po_id='p', effective_unit_cost=Decimal('1.25'))
    po = SimpleNamespace(currency='GBP', warehouse_id='w', source_draft_id=None, source_recommendation_id=None)
    db = SimpleNamespace(scalars=lambda _: SimpleNamespace(all=lambda:[batch]), get=lambda *_: po)
    monkeypatch.setattr(facts.resale, 'available', lambda *_: ({'sold-out':{'serial':'tx'}}, 1))
    row = dict(sku_id='s', warehouse_id='w', on_hand=13, reserved=1, available=9,
               inspection_hold=2, damaged=1, inbound=0, issues=[])
    facts.lots(db, user, row, date(2026, 12, 16))
    assert (row['aged'], row['resale'], row['loose'], row['unknown']) == (6, 1, 3, 4)
    assert row['capital'] == {'GBP':'7.50'} and row['unpriced'] == 7
    batch.effective_unit_cost = None
    facts.lots(db, user, row, date(2026, 12, 16))
    assert row['capital'] == {} and row['unpriced'] == 13
    batch.qty_remaining = 12
    facts.lots(db, user, row, date(2026, 12, 16))
    assert row['issues'] and row['batches'] == []


def test_uk_us_share_one_source_without_double_spending():
    from datetime import date
    from app.ai.agents.inventory.stock_health.plans import compare
    common = dict(stock_pool='B_FBA', safety=5, gap=None, target=[28,55], daily=1.5, demand_qty=21,
                  window=14, cover=0, available=0, incoming=0, issues=[], events=[],
                  inspection_hold=0, damaged=0, aged=0)
    us = dict(common, warehouse_id='wh-fba-us', moves=[])
    uk = dict(common, warehouse_id='wh-fba-uk', moves=[], incoming=20)
    source = dict(common, stock_pool='A_LOCAL', warehouse_id='wh-sz-cn', warehouse_code='SZ-CN',
                  moves=[], available=100, safety=60, target=None, daily=None, cover=None)
    compare([uk, us, source], date(2026,12,16))
    assert uk['moves'][0]['qty'] == 35 and us['moves'][0]['qty'] == 5
    assert us['moves'][0]['late'] and us['moves'][0]['residual'] == 50
    fast = dict(common, warehouse_id='wh-fba-us', moves=[], available=10, cover=6.7, aged=10)
    idle = dict(common, warehouse_id='wh-fba-uk', moves=[], available=100, cover=None,
                daily=0, demand_qty=0, aged=70, target=[5,5], warehouse_code='UK')
    compare([fast, idle], date(2026,12,16))
    assert not fast['slow'] and idle['slow'] and idle['reason']=='零动销'
