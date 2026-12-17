from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, create_engine
from app.main import app
from app.ai.agents.executive_brief import facts, archive
from app.ai.graphs import morning_brief_graph as graph
from app.core.database import SessionLocal, Base
from app.core.security import get_current_user

client=TestClient(app)
US=dict(store_id='store-amz-us',sku_code='SKU-A100')


@pytest.fixture(autouse=True)
def isolated(monkeypatch,tmp_path,fresh_demo_db):
    engine=create_engine('sqlite:///'+(tmp_path/'reports.db').as_posix())
    archive.ArchiveBase.metadata.create_all(engine)
    monkeypatch.setattr(archive,'storage',lambda:engine)
    monkeypatch.setattr(graph,'get_qwen_chat_model',lambda **kw:None)
    yield
    engine.dispose()


def post(params,user='u-admin'):
    return client.post('/api/ai/scenarios/morning_brief',headers={'X-Demo-User':user},json=params)


def counts():
    with SessionLocal() as db:
        return {t.name:db.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables if any(k in t.name for k in ('draft','order','inventory','coordination','handoff','shipment'))}


def test_scope_and_idempotence():
    before=counts()
    with ThreadPoolExecutor(2) as pool:
        a,b=[r.json()['executive_brief'] for r in pool.map(post,[US,US])]
    assert a['id']==b['id'] and before==counts()
    assert a['issues'][0]['source']=='eta' and 'ETA' in a['issues'][0]['reason']
    assert any('重复' in x['reason'] for x in a['issues'])
    assert all(r['store']==US['store_id'] and r['sku']==US['sku_code'] and r['currency']!='GBP' for r in a['rows'])
    uk=post(dict(store_id='store-amz-uk',sku_code='SKU-A400')).json()['executive_brief']
    assert all(x['currency']!='USD' for x in uk['rows'])
    assert post(dict(US,sales_window_days=2)).status_code==400
    assert post(dict(US,extra={'store_id':'x'})).status_code==422
    hist=post(dict(US,extra={'as_of':'2026-12-08'})).json()['executive_brief']
    assert all(r['date']<='2026-12-08' and r['source'] in ('profit','sales') for r in hist['rows'])
    assert len(client.get('/api/ai/briefs',headers={'X-Demo-User':'u-admin'}).json())==3
    assert client.get('/api/ai/briefs',headers={'X-Demo-User':'u-pm'}).json()==[]
    with SessionLocal() as db:
        u=get_current_user('u-admin',db)
        assert archive.fingerprint(u)!=archive.fingerprint(replace(u,allowed_modules=()))


def test_timeout_and_forgery(monkeypatch):
    class Fake:
        def invoke(self,*args):
            return type('Response',(),{'content':'["ledger:forged"]'})()
    monkeypatch.setattr(graph,'get_qwen_chat_model',lambda **kw:Fake())
    assert post(US).json()['graph_trace'][-1]['status']=='partial'
    def timeout(*a,**k):
        raise TimeoutError()
    monkeypatch.setattr(graph,'plan',timeout)
    assert 'TimeoutError' in post(US).json()['graph_trace'][-1]['summary']
    assert facts.batch({})=='批次待核实'
    assert '有发货' in facts.batch({'batch_evidence':dict(allocation_id='test',verified=True)})
    assert post(US,'u-warehouse').status_code==403


def test_daily_archive_and_status(monkeypatch):
    monkeypatch.setattr(archive.settings, 'brief_user', 'u-admin, u-boss, u-admin')
    monkeypatch.setattr(archive.settings, 'brief_at', '08:30')
    assert archive.recipients() == ('u-admin', 'u-boss')
    path = '/api/ai/briefs/schedule'
    headers = {'X-Demo-User': 'u-admin'}
    assert client.get(path).status_code == 403
    assert client.get(path, headers={'X-Demo-User': 'u-warehouse'}).status_code == 403
    assert client.get(path, headers={'X-Demo-User': 'u-pm'}).json()['state'] == 'disabled'
    now = datetime.now(facts.ZONE).replace(hour=8, minute=30)
    assert not archive.tick(now - timedelta(minutes=1), 'u-admin', '08:30')
    assert archive.tick(now - timedelta(days=1), 'u-admin', '08:30')
    assert archive.tick(now, 'u-admin', '08:30')
    status = client.get(path, headers=headers).json()
    assert status['state'] == 'done' and status['at'] == '08:30'
    assert status['next_at'][:10] == str((now + timedelta(days=1)).date())
    editions = client.get('/api/ai/briefs', headers=headers).json()
    assert len(editions) == 2 and editions[0]['id'] == status['report_id']
    assert editions[0]['scheduled_for'] != editions[1]['scheduled_for']
    assert 'scheduled_for' not in post({}).json()['executive_brief']
    assert not client.get(path, headers={'X-Demo-User': 'u-boss'}).json()['report_id']
    monkeypatch.setattr(archive.settings, 'brief_at', '25:00')
    assert client.get(path, headers=headers).json()['state'] == 'invalid'


def test_timer_and_confirm():
    now=datetime(2026,12,16,9,tzinfo=facts.ZONE)
    assert archive.tick(now,'u-admin','08:30')
    assert not archive.tick(now,'u-admin','08:30')
    a=post(dict(store_id='store-amz-uk',sku_code='SKU-A400'),'u-pm').json()['executive_brief']
    path='/api/ai/briefs/'+a['id']+'/'+a['issues'][0]['id']+'/confirm'
    for u,status in [('u-admin',403),('u-boss',403),('u-pm',200),('u-pm',409)]:
        assert client.post(path,headers={'X-Demo-User':u}).status_code==status


def test_missing_is_not_recovery():
    last=post(US).json()['executive_brief']
    report=dict(rows=[],issues=[])
    archive.compare(report,last)
    assert report['review'] and all(i['result']=='证据不足' for i in report['review'])


@pytest.mark.parametrize('branch', ['sales','ads','stock','eta','profit','quality'])
def test_partial_branch_is_not_normal(monkeypatch,branch):
    original=facts.read
    def unavailable(bind,user,scope,tool,*args):
        if tool==branch:
            raise TimeoutError()
        return original(bind,user,scope,tool,*args)
    monkeypatch.setattr(facts,'read',unavailable)
    report=post(US).json()['executive_brief']
    assert report['status']=='部分完成'
    assert all(r['source']!=branch for r in report['rows'])
    assert any(branch+' TimeoutError' in l['summary'] for l in report['log'])


def test_supply_quality_conflict_and_stale():
    shared=dict(sku='X',store='US',currency='',stale=True)
    risk=dict(**shared,source='quality',risk='破损反馈集中',id='r')
    supply=dict(**shared,source='supply',risk=None,id='p',replenish=True)
    issue,=graph.rank([risk,supply])
    assert '不能推定供应商' in issue['reason'] and '过期' in issue['reason']
    issue,=graph.rank([risk,{**supply,'store':'UK'}])
    assert issue['refs']==['r'] and '采购复核' not in issue['reason']


def test_zero_not_missing():
    from app.ai.agents.sales_ads.sales_diagnosis.metrics import compare
    start=datetime(2026,12,1).date()
    assert compare('X',[5,5,0,0],start).current==0
    assert compare('X',[5,5,None,0],start).current is None


def test_tool_denied_and_data_change(monkeypatch):
    before=counts()
    original=facts.read
    def changed(bind,user,scope,tool,*args):
        if tool=='terms':
            raise PermissionError()
        if tool=='ledger':
            return [dict(id='discarded')]
        return original(bind,user,scope,tool,*args)
    def plan(options,rows,remaining):
        monkeypatch.setattr(facts,'read',lambda b,u,s,t,*a: [] if t in ('ads','profit') else changed(b,u,s,t,*a))
        return [o for o in options if o.startswith(('terms:', 'ledger:'))],'test'
    monkeypatch.setattr(graph,'plan',plan)
    report=post(US).json()['executive_brief']
    assert any('PermissionError' in t['summary'] for t in report['log'])
    assert any('RuntimeError' in t['summary'] for t in report['log'])
    assert all(r['id']!='discarded' for r in report['rows'])
    assert before==counts()
