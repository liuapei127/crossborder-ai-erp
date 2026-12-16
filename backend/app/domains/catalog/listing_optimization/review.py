import json
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4
from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.core.audit import write_audit_log
from app.models.entities import AIActionDraft as Draft, AIAnalysis, Listing, utcnow
from .facts import catalog, digest, quality, target, validate
from .signals import available, read

ACTION='listing_revision'


class Proposal(BaseModel, extra='forbid'):
    trace_id: str = Field(pattern=r'^tr-[a-f0-9]{12}$')
    changes: dict[str,str]


def check(scope,t,sku,report,changes):
    if report['target']!=t:
        raise HTTPException(409,'原文或主档已变，请重新分析')
    facts,options,_=catalog(t,sku)
    validate(changes,options)
    data={'L':quality(t,facts),'P':facts}
    for k in report['tools']:
        data[k]=read(scope.db,scope.user,t,sku,k)
    if digest(data)!=report['signals']:
        raise HTTPException(409,'证据已变，请重新调查')
    if any(t['before'][k]==v for k,v in changes.items()):
        raise HTTPException(422,'仅选择发生变化的字段')
    return data


def persist(scope,row,payload):
    write_audit_log(scope.db,user_id=scope.user.user_id,action='listing.'+row.status,resource_type=ACTION,
                    resource_id=row.id,trace_id=payload['trace_id'],detail=','.join(payload['changes']))
    scope.db.commit()
    return dict(demo=True,id=row.id,status=row.status)


def save(scope,lid,body):
    db,user=scope.db,scope.user
    t,sku=target(db,user,{'listing_id':lid},True)
    trace=db.scalar(select(AIAnalysis).where(AIAnalysis.trace_id==body.trace_id,AIAnalysis.user_id==user.user_id,
                                            AIAnalysis.scenario=='listing_optimization'))
    if not trace:
        raise HTTPException(403,'需要本人分析记录')
    from app.ai.chat_history import require_review_scope
    require_review_scope(trace, user)
    report=json.loads(trace.response_json).get('listing_analysis')
    if report and 'target_digest' in report:
        if report['target_digest'] != digest(t):
            raise HTTPException(409,'原文或主档已变，请重新分析')
        report['target'] = t
    if not report or report['target']['listing_id']!=lid:
        raise HTTPException(409,'请选择匹配的分析')
    key='listing:'+digest([lid,user.user_id,body.model_dump()])
    query=select(Draft).where(Draft.request_key==key,Draft.action_type==ACTION,Draft.created_by==user.user_id)
    old=db.scalar(query.with_for_update())
    if old:
        return dict(demo=True,id=old.id,status=old.status)
    snapshot=check(scope,t,sku,report,body.changes)
    if 'field_refs' not in report:
        raise HTTPException(409,'旧分析缺少逐字段依据，请重新诊断')
    refs={k:report['field_refs'][k] for k in body.changes}
    payload={**body.model_dump(),'target':t,'tools':report['tools'],'signals':report['signals'],
             'refs':sorted({x for ids in refs.values() for x in ids}),'field_refs':refs,
             'reasons':report['reasons'],'risks':report['risks'],'original_suggestions':report['changes']}
    row=Draft(id='lr-'+uuid4().hex,action_type=ACTION,title='Listing '+t['sku_code'],graph_thread_id=lid,
              request_key=key,created_by=user.user_id,expires_at=utcnow()+timedelta(days=7),status='pending_approval',
              payload_json=json.dumps(payload,ensure_ascii=False),evidence_json=json.dumps(snapshot,ensure_ascii=False))
    db.add(row)
    try:
        return persist(scope,row,payload)
    except IntegrityError:
        db.rollback()
        old=db.scalar(query)
        if not old:
            raise
        return dict(demo=True,id=old.id,status=old.status)


def decide(scope,lid,did,action):
    db,user=scope.db,scope.user
    t,sku=target(db,user,{'listing_id':lid},True)
    row=db.scalar(select(Draft).where(Draft.id==did,Draft.action_type==ACTION,Draft.graph_thread_id==lid).with_for_update())
    if not row:
        raise HTTPException(404,'版本不存在')
    if action=='confirm' and row.created_by==user.user_id:
        raise PermissionError('需另一位具备 Listing 编辑权限的人员复核')
    status='executed' if action=='confirm' else 'rejected'
    if row.status==status:
        return dict(demo=True,id=did,status=status)
    if row.status!='pending_approval':
        raise HTTPException(409,'已处理')
    p=json.loads(row.payload_json)
    if action=='confirm':
        if 'field_refs' not in p:
            raise HTTPException(409,'旧草稿请重新诊断')
        if row.expires_at.replace(tzinfo=timezone.utc)<=utcnow():
            raise HTTPException(409,'已过期，请重新分析')
        check(scope,t,sku,p,p['changes'])
        major,_,minor=(t['version_label'] or 'v1.0').rpartition('.')
        version=f'{major}.{int(minor)+1}' if major and minor.isdigit() else 'v1.1'
        stmt=update(Listing).where(Listing.id==lid,Listing.version_label==t['version_label'],
            Listing.store_id==t['store_id'],Listing.sku_id==t['sku_id'],
            *(getattr(Listing,k)==v for k,v in t['before'].items()))
        now=utcnow()
        if db.execute(stmt.values(**p['changes'],version_label=version,updated_at=now)).rowcount!=1:
            raise HTTPException(409,'并发修改，请刷新')
        p.update(effective=now.isoformat(),version=version)
        if 'search' in available(user):
            p['search_baseline']=read(db,user,t,sku,'search')
        row.payload_json=json.dumps(p,ensure_ascii=False)
        row.executed_ref_id=lid
    # SQLite ignores FOR UPDATE. Cancellation and execution must claim pending atomically.
    if db.execute(update(Draft).where(Draft.id==did,Draft.status=='pending_approval').values(
            status=status,approved_by=user.user_id)).rowcount!=1:
        db.rollback()
        raise HTTPException(409,'该版本已被其他人处理，请刷新')
    return persist(scope,row,p)


def history(scope,lid):
    db,user=scope.db,scope.user
    t,sku=target(db,user,{'listing_id':lid})
    result=[]
    for row in db.scalars(select(Draft).where(Draft.action_type==ACTION,Draft.graph_thread_id==lid).order_by(Draft.created_at.desc())):
        p=json.loads(row.payload_json)
        baseline=p.pop('search_baseline',None)
        if p['target']['store_id']!=t['store_id'] or p['target']['sku_id']!=t['sku_id']:
            continue
        snapshot=json.loads(row.evidence_json)
        allowed=set(available(user))|{'L','P'}
        p['snapshot']={k:v for k,v in snapshot.items() if k in allowed} if isinstance(snapshot,dict) else {}
        if user.role!='admin' and '*' not in user.allowed_warehouse_ids:
            p['snapshot'].pop('feedback',None)
        if 'feedback' not in p['snapshot'] and 'reasons' in p:
            p['reasons']['bullet_points']='按主档核查规格，历史客诉范围受限'
        p['can_review']=set(p['tools'])<=allowed and p['target']==t and 'field_refs' in p
        p['expired']=row.expires_at.replace(tzinfo=timezone.utc)<=utcnow()
        if 'effective' in p:
            anchor=datetime.fromisoformat(p['effective']).date()
            obs={k:read(db,user,t,sku,k,anchor) for k in available(user) if k!='peers'}
            if 'search' in obs:
                obs['search_baseline']=baseline
            enough=all(r['observed_days']==7 for r in obs.get('sales',[])) and 'sales' in obs
            obs['status']='本地观察' if enough and utcnow().date()>=anchor+timedelta(days=8) else '待观察'
            p['observation']=obs
        result.append(dict(**p,id=row.id,status=row.status,author=row.created_by,reviewer=row.approved_by,
                           mine=row.created_by==user.user_id,created=row.created_at))
    return dict(demo=True,items=result)
