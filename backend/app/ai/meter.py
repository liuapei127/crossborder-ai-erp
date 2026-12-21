"""Append-only metadata, separate from ERP transactions. UTC days, prices per million."""
import sqlite3
import uuid
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from threading import Lock

from app.core.config import BASE_DIR, settings


def today():
    return datetime.now(timezone.utc).date().isoformat()


@contextmanager
def ledger():
    path = Path(settings.usage_path or BASE_DIR / 'data' / f'usage-{settings.app_env}.db')
    path.parent.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('''CREATE TABLE IF NOT EXISTS usage_v1 (
            trace TEXT, step INTEGER, day TEXT, agent TEXT, channel TEXT, model TEXT,
            retry INTEGER, ms INTEGER, state TEXT, inp INTEGER, out INTEGER, cached INTEGER,
            amount TEXT, currency TEXT, tariff TEXT, PRIMARY KEY(trace,step))''')
        yield db


def quote(channel, model, day, inp, out, cached):
    unknown = (None, None, None)
    if inp is None or out is None:
        return unknown
    try:
        matches = [p for p in settings.model_prices if p['service'] == channel and p['region'] == 'beijing'
                   and p['model'] == model and p['start'] <= day < p['end'] and p['min'] <= inp < p['max']]
        if len(matches) != 1:
            return unknown
        p = matches[0]
        a, b, c = (Decimal(str(p[k])) for k in ('input', 'output', 'cached'))
        if not all(x.is_finite() and x >= 0 for x in (a, b, c)) or (cached is None and a != c):
            return unknown
        n = cached or 0
        if not 0 <= n <= inp or out < 0 or not p['currency'] or not p['version']:
            return unknown
        return (format(((inp-n)*a + out*b + n*c)/1000000, 'f'), p['currency'], p['version'])
    except (InvalidOperation, TypeError, KeyError, ValueError):
        return unknown


@dataclass
class Request:
    agent: str
    trace: str = field(default_factory=lambda: 'tr-' + uuid.uuid4().hex[:12])
    day: str = field(default_factory=today)
    lock: Lock = field(default_factory=Lock)
    calls: int = 0
    failures: int = 0
    blocked: bool = False
    steps: list[dict] = field(default_factory=list)

    def reserve(self):
        with self.lock:
            if self.calls >= settings.model_budget_calls:
                self.blocked = True
                raise RuntimeError('模型调用预算耗尽')
            self.calls += 1
            return self.calls

    def record(self, step, model, retry, ms, state, usage=None):
        u = usage or {}
        inp, out = u.get('input_tokens'), u.get('output_tokens')
        cached = (u.get('input_token_details') or {}).get('cache_read')
        channel = settings.model_channel if step else 'request'
        price = quote(channel, model, self.day, inp, out, cached)
        with ledger() as db:
            saved = db.execute('INSERT INTO usage_v1 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(trace,step) DO NOTHING',
                (self.trace, step, self.day, self.agent, channel, model, retry, ms, state, inp, out, cached, *price))
            if saved.rowcount and step:
                with self.lock:
                    self.steps.append(dict(step=step, model=model, ms=ms, state=state,
                                           stage=phase.get(), input_tokens=inp, output_tokens=out))
                    if state != 'ok':
                        self.failures += 1


active: ContextVar[Request | None] = ContextVar('usage_request', default=None)
phase: ContextVar[str] = ContextVar('model_phase', default='业务处理')


def report(day=None, agent=None, model=None, trace=None):
    filters, args = [], []
    for key, val in [('day', day), ('agent', agent), ('model', model), ('trace', trace)]:
        if val:
            filters.append(key+'=?')
            args.append(val)
    where = ' AND '.join(filters) or '1'
    with ledger() as db:
        if trace:
            return [dict(r) for r in db.execute('SELECT * FROM usage_v1 WHERE '+where+' ORDER BY step', args)]
        groups = {}
        for r in db.execute('SELECT * FROM usage_v1 WHERE '+where+' ORDER BY day DESC', args):
            dims = ('day','agent','channel','model','currency','tariff')
            key = tuple(r[d] for d in dims)
            row = groups.setdefault(key, dict(zip(dims, key), requests=set(), calls=0, retries=0,
                errors=0, inp=0, out=0, cached=0, amount=Decimal(0), ms=0))
            row['requests'].add(r['trace'])
            row['ms'] += r['ms']
            row['errors'] += int(r['state'] not in {'ok', 'rules'})
            row['calls'] += int(r['step'] > 0)
            row['retries'] += int(r['retry'] > 0)
            for k in ('inp','out','cached','amount'):
                row[k] = None if row[k] is None or r[k] is None else row[k]+Decimal(r[k])
        return [dict(row, requests=len(row['requests']), amount=None if row['amount'] is None else str(row['amount']))
                for row in groups.values()]
