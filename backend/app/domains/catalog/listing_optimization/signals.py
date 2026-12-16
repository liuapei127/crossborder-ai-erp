from datetime import datetime, timezone, timedelta
import re
from sqlalchemy import select,func
from app.models.entities import (AdCampaign, AdKeywordFact, CompetitorSnapshot, ProductReview,
                                  ReturnOrder,SalesOrder,SalesOrderItem)

MODULES={'feedback':'rma','search':'ads','sales':'sales','peers':'catalog'}


def available(user):
    return [k for k,m in MODULES.items() if user.can_access_module(m) and
            (k!='peers' or (user.can_view_money and user.role!='ads_specialist'))]


def read(db,user,t,sku,key,anchor=None):
    if key not in available(user):
        raise PermissionError('补查权限受限')
    def scope(model):
        return (model.sku_id==t['sku_id'],model.store_id==t['store_id'])

    today=datetime.now(timezone.utc).date()
    start=anchor or today-timedelta(days=7)
    week=timedelta(days=7)
    # Sales have day precision. Drop the whole transition day on both signals.
    after=start+timedelta(days=1) if anchor else start
    windows=[(start-week,start),(after,after+week)]
    if key=='sales':
        q=select(func.sum(SalesOrderItem.ordered_qty),func.count(func.distinct(SalesOrder.order_date))).join(
            SalesOrder,SalesOrderItem.order_id==SalesOrder.id).where(SalesOrder.store_id==t['store_id'],
            SalesOrderItem.sku_id==t['sku_id'],SalesOrder.status.in_(['paid','partially_shipped','shipped','delivered']))
        result=[]
        for a,b in windows:
            units,days=db.execute(q.where(SalesOrder.order_date>=a,SalesOrder.order_date<b,SalesOrder.order_date<today)).one()
            # MySQL SUM(integer) is Decimal. Keep quantities integral and missing windows null.
            result.append(dict(start=str(a),until_exclusive=str(b),
                               units=int(units) if units is not None else None,observed_days=days))
        return result
    if key=='feedback':
        q=select(ReturnOrder.requested_at,ReturnOrder.reason_category,ReturnOrder.customer_comment).where(
            *scope(ReturnOrder),ReturnOrder.status!='rejected')
        if user.role!='admin' and '*' not in user.allowed_warehouse_ids:
            q=q.where(ReturnOrder.warehouse_id.in_(user.allowed_warehouse_ids))
        rows=db.execute(q.where(ReturnOrder.requested_at>=start-week, ReturnOrder.requested_at<min(today+timedelta(days=1),after+week+timedelta(days=1)))).all()
        if anchor:
            return dict(returns=[sum(a<=d.date()<min(today,b) for d,_,_ in rows) or None for a,b in windows])
        reviews=db.execute(select(ProductReview.topic,ProductReview.content).where(*scope(ProductReview),
            ProductReview.rating<=3,ProductReview.created_at>=start-week,ProductReview.created_at<today+timedelta(days=1))).all()
        def mismatch(reason,text):
            return bool(re.search('尺寸|大小|太小|太大|size|fit|too small|too big',f'{reason} {text}',re.I))
        themes={name:sum(bool(re.search(pattern,f'{r} {c}',re.I)) for r,c in reviews)
                for name,pattern in [('材质','材质|material'),('描述不符','not.as.described|描述不符'),('包装','包装|packag')]}
        return dict(themes=themes,size_returns=sum(mismatch(r,c) for _,r,c in rows), size_low_reviews=sum(mismatch(r,c) for r,c in reviews),
                    low_reviews=len(reviews),returns=[sum(a<=d.date()<min(today,b) for d,_,_ in rows) or None for a,b in windows])
    if key=='search':
        q=select(AdKeywordFact.keyword_text, AdKeywordFact.clicks,AdKeywordFact.orders).join(
            AdCampaign,AdKeywordFact.campaign_id==AdCampaign.id).where(*scope(AdKeywordFact),*scope(AdCampaign),
            AdKeywordFact.term_type=='search_term').order_by(AdKeywordFact.clicks.desc(),AdKeywordFact.id).limit(6)
        safe=set('desk organizer organiser shelf metal bathroom kitchen spice rack mat packing bags travel dog leash lead tumbler cover pet steel silicone'.split())
        return [dict(term=term if set(term.lower().split())<=safe else '其他词（隐去）',clicks=clicks,orders=orders) for term,clicks,orders in db.execute(q)]
    rows=db.scalars(select(CompetitorSnapshot).where(*scope(CompetitorSnapshot),CompetitorSnapshot.captured_at<=today,
        CompetitorSnapshot.asin!=t['asin']).order_by(CompetitorSnapshot.captured_at.desc(),CompetitorSnapshot.id).limit(4))
    result=[]
    for row in rows:
        dim=re.search(r'\d+(?:\.\d+)?(?:\s*[x×]\s*\d+(?:\.\d+)?){2}\s*cm',row.specs or '',re.I)
        rating=re.match(r'([0-4](?:\.\d+)?|5(?:\.0+)?)\b',row.rating or '')
        result.append(dict(snapshot=row.id,day=str(row.captured_at),stale=(today-row.captured_at).days>14,
            price=str(row.price),currency=row.currency,peer_minus_catalog=str(row.price-sku.sale_price)
            if row.currency==sku.currency==t['currency'] else None,rating=rating[0] if rating else None,
            claimed_size=dim[0] if dim else None))
    return result
