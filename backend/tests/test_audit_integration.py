"""Cross-window checks for the integrated governance, facts and planner paths."""
import hashlib
import hmac
import json
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.ai import meter
from app.ai.agents.executive_brief import archive
from app.core.config import settings
from app.core.database import SessionLocal
from app.main import app
from app.models.entities import AIAnalysis


def test_domestic_inventory_has_no_foreign_sales_clock(fresh_demo_db, monkeypatch):
    from datetime import date
    from app.ai.agents.inventory.tools import get_sku_inventory
    from app.core.security import get_current_user
    from app.domains.procurement import service

    monkeypatch.setattr(service, "decision_day", lambda: date(2026, 12, 16))
    with SessionLocal() as db:
        result = get_sku_inventory(db, get_current_user('u-buyer', db), "SKU-A100", "wh-sz-cn")
    row, = result["items"]
    assert result["as_of"] == "2026-12-16"
    assert row["available"] == 7 and row["daily_sales_7d"] is None and row["cover_days"] is None


def test_formal_confirmation_survives_redaction(fresh_demo_db, monkeypatch, tmp_path):
    key = secrets.token_hex(32)
    monkeypatch.setattr(settings, 'usage_path', str(tmp_path/'usage.db'))
    for name, value in dict(app_env='production', demo_mode=False, identity_secret=key,
                            model_channel='off', redis_url='').items():
        monkeypatch.setattr(settings, name, value)
    raw = f'u-admin.admin.{int(time.time())+300}'
    mac = hmac.new(key.encode(), ('erp:production:'+raw).encode(), hashlib.sha256).hexdigest()
    client = TestClient(app, headers={'Authorization': 'Bearer '+raw+'.'+mac})

    def post(path, payload):
        res = client.post('/api/'+path, json=payload)
        assert res.status_code == 200, res.text[:300]
        return res.json()

    target = dict(sku_code='SKU-A100', store_id='store-amz-us')
    product = post('ai/scenarios/product_enrichment', dict(**target, extra=dict(
        sources=[dict(name='private-file', text='Net weight: 350 g; private-note')], rules=True)))
    assert product['product_analysis']['fields']['net_weight_g']['adoptable']
    changes = dict(trace_id=product['trace_id'], fields=['net_weight_g'], confirmed=True)
    post('catalog/skus/sku-a100/product-reviews', changes)
    listing = post('ai/scenarios/listing_optimization', dict(**target, listing_id='lst-100-us'))
    proposal = dict(trace_id=listing['trace_id'], changes={'title':listing['listing_analysis']['changes']['title']})
    draft = post('catalog/listings/lst-100-us/revisions', proposal)
    assert draft['status'] == 'pending_approval'
    with SessionLocal() as db:
        traces = db.scalars(select(AIAnalysis).where(AIAnalysis.trace_id.in_(
            [product['trace_id'], listing['trace_id']]))).all()
        assert len(traces) == 2
        assert all('private-' not in row.response_json + row.input_json and
                   not json.loads(row.response_json)['evidence'] for row in traces)
    monkeypatch.setattr(settings, 'cross_domain', ['buyer:profit_attribution:finance'])
    assert client.post('/api/catalog/listings/lst-100-us/revisions',json=proposal).status_code == 403


def test_concurrent_brief_accounting(fresh_demo_db, monkeypatch, tmp_path):
    """A real loopback HTTP request per graph must stay on that graph's meter."""
    monkeypatch.setattr(archive, 'BASE_DIR', tmp_path)
    archive.storage.cache_clear()
    monkeypatch.setattr(settings, 'usage_path', str(tmp_path/'usage.db'))
    monkeypatch.setattr(settings, 'model_channel','mock')
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            self.send_response(200)
            self.send_header('Content-Type','application/json')
            self.end_headers()
            self.wfile.write(json.dumps(dict(id='local', model='mock', created=1, object='chat.completion',
                choices=[dict(index=0,message=dict(role='assistant',content='[]'),finish_reason='stop')],
                usage=dict(prompt_tokens=300,completion_tokens=20,total_tokens=320))).encode())

    def run(code):
        response = TestClient(app).post('/api/ai/scenarios/morning_brief',json={'sku_code':code},
                                        headers={'X-Demo-User':'u-admin'})
        assert response.status_code == 200, response.text[:250]
        d = response.json()
        assert d['model_used'].startswith('mock:') and d['model_audit']['calls'] == 1
        rows = meter.report(trace=d['trace_id'])
        assert [r['step'] for r in rows] == [0, 1]
        assert rows[1]['agent']=='morning_brief' and (rows[1]['inp'],rows[1]['out']) == (300,20)
        return d['trace_id']

    with ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
        monkeypatch.setattr(settings,'llm_base_url',f'http://127.0.0.1:{server.server_port}/v1')
        Thread(target=server.serve_forever,daemon=True).start()
        try:
            with ThreadPoolExecutor(2) as pool:
                assert len(set(pool.map(run,['SKU-A100','SKU-A400']))) == 2
            assert not meter.report(agent='unattributed')
        finally:
            server.shutdown()
            if archive.storage.cache_info().currsize:
                archive.storage().dispose()
                archive.storage.cache_clear()
