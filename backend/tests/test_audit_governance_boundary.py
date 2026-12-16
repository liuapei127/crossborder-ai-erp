import hashlib
import hmac
import json
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from app.ai import llm, meter
from app.core.config import settings
from app.core.security import get_current_user, scheduled_user, UserContext


def test_identity(monkeypatch):
    key = secrets.token_hex(32)
    monkeypatch.setattr(settings, 'identity_secret', key)
    monkeypatch.setattr(settings, 'demo_mode', False)
    user = Mock(status='active', role='buyer', id='employee', allowed_store_ids='us', allowed_warehouse_ids='a')
    db = Mock()
    db.get.return_value = user
    user.allowed_modules = 'procurement'
    user.allowed_actions = ''

    def signed(delta):
        data = f'employee.buyer.{int(time.time())+delta}'
        return 'Bearer '+data+'.'+hmac.new(key.encode(), ('erp:test:'+data).encode(), hashlib.sha256).hexdigest()

    for token in (None, signed(-1), signed(60)+'x'):
        with pytest.raises(HTTPException):
            get_current_user('u-admin', db, token)
    actor = get_current_user('u-admin', db, signed(60))
    assert actor.role == 'buyer' and not actor.can_access_store('uk') and not actor.can_access_warehouse('b')
    with pytest.raises(PermissionError):
        actor.require_scenario('profit_attribution')
    assert scheduled_user('employee', db).role == 'buyer'
    user.role = 'warehouse'
    with pytest.raises(HTTPException):
        get_current_user(None, db, signed(60))
    user.status = 'disabled'
    with pytest.raises(PermissionError):
        scheduled_user('employee', db)
    assert not UserContext('id','name','name','warehouse',(),()).can_view_cost


def test_retry_and_usage(monkeypatch, tmp_path):
    replies = [503, 200, 200]

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            status = replies.pop(0)
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            data = dict(id='local', model='local', created=1, object='chat.completion',
                        choices=[dict(index=0, message=dict(role='assistant', content='ok' if replies else '  '),
                                      finish_reason='stop')], usage=dict(prompt_tokens=11, completion_tokens=3,
                                      total_tokens=14, prompt_tokens_details=dict(cached_tokens=2)))
            self.wfile.write(json.dumps(data if status == 200 else {'error': 'busy'}).encode())

    monkeypatch.setattr(settings, 'usage_path', str(tmp_path/'ledger.db'))
    monkeypatch.setattr(settings, 'model_channel', 'mock')
    monkeypatch.setattr(settings, 'llm_base_url', 'https://coding.dashscope.aliyuncs.com/v1')
    assert not settings.qwen_enabled
    monkeypatch.setattr(settings, 'model_prices', [dict(service='mock', region='beijing', model=settings.llm_model,
        start='2020-01-01', end='2100-01-01', min=0, max=100, input='1.25', output='3', cached='0.5',
        currency='CNY', version='fixture')])
    req = meter.Request('sample')
    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        monkeypatch.setattr(settings, 'llm_base_url', f'http://127.0.0.1:{server.server_port}/v1')
        Thread(target=server.serve_forever, daemon=True).start()
        token = meter.active.set(req)
        try:
            assert llm.invoke_qwen_text('', 'private', fallback_text='local')[0] == 'ok'
            assert llm.invoke_qwen_text('', 'private', fallback_text='local')[1].startswith('deterministic')
        finally:
            meter.active.reset(token)
            server.shutdown()
    rows = meter.report(trace=req.trace)
    assert [r['state'] for r in rows] == ['5xx','ok','empty']
    assert rows[1]['retry'] == 1 and rows[1]['amount'] == '0.00002125'
    assert rows[0]['amount'] is None and 'private' not in str(rows)
    req.record(1, 'repeat', 0, 0, 'ok')
    assert len(meter.report(trace=req.trace)) == 3


def test_formal_http(monkeypatch, fresh_demo_db):
    from fastapi.testclient import TestClient
    from app.main import app
    from tests.test_qwen_12_scenarios import SCENARIOS, _request_for
    client = TestClient(app)
    monkeypatch.setattr(settings, 'demo_mode', False)
    monkeypatch.setattr(settings, 'app_env', 'production')
    monkeypatch.setattr(settings, 'identity_secret', '')
    assert client.get('/api/system/me').status_code == 503
    assert not client.get('/api/health').json()['demo']
    monkeypatch.setattr(settings, 'identity_secret', secrets.token_hex(32))
    for scene in SCENARIOS:
        assert client.post('/api/ai/scenarios/'+scene, json=_request_for(scene)).status_code == 401
    assert client.get('/api/system/me', headers={'X-Demo-User': 'u-admin'}).status_code == 401


def test_parallel(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, 'usage_path', str(tmp_path/'parallel.db'))
    requests = [meter.Request(str(i)) for i in range(2)]

    def call(i):
        req = requests[i%2]
        req.record(req.reserve(), 'local', 0, 1, 'ok')

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(call, range(20)))
    for req in requests:
        rows = meter.report(trace=req.trace)
        assert len(rows) == 10 and all(r['agent'] == req.agent for r in rows)
