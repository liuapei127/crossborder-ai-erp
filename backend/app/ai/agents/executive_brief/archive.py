import asyncio
from contextvars import ContextVar
from datetime import datetime, timedelta
import json
import logging
import time
import zlib

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import Column, String, LargeBinary, Float, select, update
from functools import lru_cache
from pathlib import Path
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase
from app.core.config import BASE_DIR, settings
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import SessionLocal, get_db, engine
from app.core.security import get_current_user
from app.domains.system import coordination
from app.models.entities import CoordinationCase
from .facts import key, ZONE, scopes, read, apply_risk_basis

router=APIRouter(prefix='/api/ai/briefs')
_scheduled_day = ContextVar('brief_scheduled_day', default=None)


class ArchiveBase(DeclarativeBase):
    pass


@lru_cache(maxsize=1)
def storage():
    directory=Path(BASE_DIR)/'data'
    directory.mkdir(exist_ok=True, parents=True)
    suffix=key([settings.app_env,engine.url.drivername,engine.url.host,engine.url.port,engine.url.database])[:14]
    path=directory / f'brief-{suffix}.db'
    local=create_engine('sqlite:///'+path.as_posix(),connect_args={'timeout':15})
    # Two workers can both miss the LRU on first use. Serialize the schema check
    # and creation on SQLite itself, including across processes.
    with local.begin() as conn:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
        ArchiveBase.metadata.create_all(conn)
    return local


class Entry(ArchiveBase):
    __tablename__='executive_briefs'
    id=Column(String(64),primary_key=True)
    account=Column(String(64),nullable=False,index=True)
    series=Column(String(64),nullable=False,index=True)
    stamp=Column(Float(53),nullable=False)
    payload=Column(LargeBinary)

    def data(self):
        return json.loads(zlib.decompress(self.payload))


def fingerprint(user):
    return key([user.user_id,user.role,user.allowed_modules,user.allowed_actions,user.allowed_store_ids,user.allowed_warehouse_ids])


def compare(report,prior):
    current={i['id']:i for i in report['issues']}
    previous={i['id']:i for i in prior.get('issues',[])}
    report['review']=[]
    for ident,item in current.items():
        old=previous.get(ident)
        item['first']=old['first'] if old else report['generated'][:10]
        item['trend']='新增'
        if old:
            if item['unit'] != old['unit']:
                item['trend']='口径变化，待核'
                continue
            delta=item['severity']-old['severity']
            item['trend']='证据不足' if item['stale'] else '恶化' if delta>0 else '改善' if delta<0 else '持续'
    for ident,item in previous.items():
        if ident not in current:
            verified=any(r['id']==ident and not r['risk'] and not r['stale'] and not r.get('missing') and r['date']>item['date'] for r in report['rows'])
            report['review'].append(dict(store=item['store'],sku=item['sku'],risk=item['risk'],result='已恢复' if verified else '证据不足'))


def save(bind,user,scope,report):
    apply_risk_basis(report["issues"])
    account=fingerprint(user)
    series=key([account,scope[0],scope[1],report['filters']])
    ident=key([series,scope[3],report['rows'],report['status'],report['model'],[(t['node'],t['status']) for t in report['log']]])
    # The demo business clock is fixed. Daily editions follow Shanghai calendar
    # dates and compare only with prior daily editions, never ad hoc queries.
    if day := _scheduled_day.get():
        report['scheduled_for'] = day
        series = key(['daily', series])
        ident = daily_id(user, day)
    report['id']=ident
    with Session(storage()) as db:
        # Serialize the short read/compare/insert step across workers sharing this SQLite archive.
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        existing=db.get(Entry,ident)
        if existing:
            return existing.data()
        previous=db.scalar(select(Entry).where(Entry.series==series).order_by(Entry.stamp.desc()).limit(1))
        compare(report,previous.data() if previous else {})
        db.add(Entry(id=ident,account=account,series=series,stamp=time.time(),payload=zlib.compress(json.dumps(report,ensure_ascii=False).encode())))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return db.get(Entry,ident).data()
    return report


def visible(db,user,entry):
    if not entry or not entry.payload or entry.account!=fingerprint(user):
        return None
    data=entry.data()
    try:
        pairs=scopes(db,user,data['filters'])[0]
    except (PermissionError,ValueError):
        return None
    if any((x['store'],x['sku']) not in pairs for x in data['rows']):
        return None
    return data


def require_reader(user):
    if not user.explicit_identity or not user.can_view_cost or not user.can_view_money:
        raise HTTPException(403,'无晨报读取权限')


def daily_id(user, day):
    return key(['daily', fingerprint(user), day])


def recipients():
    return tuple(dict.fromkeys(uid.strip() for uid in settings.brief_user.split(',') if uid.strip()))


@router.get('/schedule')
def schedule_status(db:Session=Depends(get_db), user=Depends(get_current_user)):
    require_reader(user)
    if user.user_id not in recipients():
        return dict(enabled=False, state='disabled')
    now = datetime.now(ZONE)
    try:
        at = datetime.strptime(settings.brief_at, '%H:%M').time()
    except ValueError:
        return dict(enabled=False, state='invalid')
    target = datetime.combine(now.date(), at, tzinfo=ZONE)
    day = now.date().isoformat()
    with Session(storage()) as local:
        marker = local.get(Entry, key(['timer', user.user_id, day]))
        state = 'waiting' if now < target else 'pending'
        report_id = None
        if marker and marker.series == 'done':
            report = visible(db, user, local.get(Entry, daily_id(user, day)))
            state = 'done' if report else 'unavailable'
            report_id = report['id'] if report else None
        elif marker:
            state = 'retry' if marker.series == 'failed' else 'running'
        if now >= target or state in ('done', 'unavailable'):
            target += timedelta(days=1)
        return dict(enabled=True, state=state, at=at.strftime('%H:%M'), next_at=target.isoformat(),
                    report_id=report_id, zone='Asia/Shanghai')


@router.get('')
def history(db:Session=Depends(get_db), user=Depends(get_current_user)):
    require_reader(user)
    query=select(Entry).where(Entry.account==fingerprint(user),Entry.payload.is_not(None)).order_by(Entry.stamp.desc()).limit(30)
    with Session(storage()) as local:
        return [data for row in local.scalars(query) if (data:=visible(db,user,row))]


@router.post('/{report_id}/{issue_id}/confirm')
def confirm(report_id:str,issue_id:str,db:Session=Depends(get_db),user=Depends(get_current_user)):
    if not user.explicit_identity or not coordination._is_pm_coordinator(user):
        raise HTTPException(403,'仅授权 PM 可确认')
    with Session(storage()) as local:
        report=visible(db,user,local.get(Entry,report_id))
    if not report or report['filters'].get('as_of'):
        raise HTTPException(404,'报告不可用')
    issue=next((x for x in report['issues'] if x['id']==issue_id),None)
    if not issue or issue['stale']:
        raise HTTPException(409,'问题已失效')
    scope=scopes(db,user,report['filters'])
    sid,sku=issue['store'],issue['sku']
    fresh=read(db.get_bind(),user,scope,issue['source'],sid,sku)
    if not any(all(issue.get(k)==v for k,v in r.items()) for r in fresh):
        raise HTTPException(409,'数据已变化，请刷新')
    link='Agent11:'+key(sid)[:10]+':'+issue_id
    db.rollback()
    with Session(storage()) as local:
        local.connection().exec_driver_sql('BEGIN IMMEDIATE')
        if db.scalar(select(CoordinationCase.id).where(CoordinationCase.sku_code==sku,CoordinationCase.status=='open')):
            raise HTTPException(409,'该 SKU 已有未结整改单，请先查看协同中心')
        if db.scalar(select(CoordinationCase.id).where(CoordinationCase.source_agent==link)):
            raise HTTPException(409,'已交办，请查历史')
        body=coordination.CreateCaseBody(sku_code=sku,title=f"{sku} · {issue['risk']}复核",source_agent=link,
            tasks=[coordination.NewTaskInput(title='复核运营表现',target_role='operator'),coordination.NewTaskInput(title='复核供应与质量',target_role='buyer')])
        return coordination.create_coordination_case(body,db,user)


def tick(now,identity,at):
    from app.ai.gateway import ScenarioRunRequest, run_ai_scenario
    if not identity or now.strftime('%H:%M')<datetime.strptime(at,'%H:%M').strftime('%H:%M'):
        return False
    with Session(storage()) as db, SessionLocal() as business:
        ident=key(['timer',identity,str(now.date())])
        if db.scalar(select(Entry.series).where(Entry.id == ident)) == 'done':
            return False
        from app.core.security import scheduled_user
        user=scheduled_user(identity,business)
        business.rollback()
        stamp=time.time()
        db.add(Entry(id=ident,account=fingerprint(user),series='lease',stamp=stamp))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            if not db.execute(update(Entry).where(Entry.id==ident,Entry.series.in_(['lease','failed']),Entry.stamp<stamp-300).values(stamp=stamp,series='lease',account=fingerprint(user))).rowcount:
                return False
            db.commit()
        token = _scheduled_day.set(str(now.date()))
        marker = update(Entry).where(Entry.id==ident,Entry.stamp==stamp)
        try:
            run_ai_scenario('morning_brief',ScenarioRunRequest(),business,user)
        except Exception:
            db.execute(marker.values(series='failed'))
            db.commit()
            raise
        finally:
            _scheduled_day.reset(token)
        db.execute(marker.values(series='done'))
        db.commit()
        return True


async def schedule():
    async def run(identity):
        try:
            await asyncio.to_thread(tick, datetime.now(ZONE), identity, settings.brief_at)
        except Exception as exc:
            logging.warning('晨报调度失败 %s，稍后重试',type(exc).__name__)

    users = recipients()
    while users:
        await asyncio.gather(*(run(uid) for uid in users))
        await asyncio.sleep(60)
