from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json

import httpx
from sqlalchemy import func, select

from app.core.database import SessionLocal
from app.core.security import employee_context
from app.models.entities import AuditLog, PurchaseOrder, SKU, Store, User
from app.domains.procurement import amazon, service
from tests.test_agent12_connections import FEED, BODY, HEADER, LINE, PO
from tests.test_agent12_scope import US, client, diagnose, post, setup, submit


def test_known_zero_unknown_day_and_duplicate():
    post(FEED, BODY, user="u-admin")
    decision = diagnose()
    assert "2026-12-12" in decision["freshness"]["gaps"][US]
    submit(decision, status=409)
    report = dict(BODY, tsv=HEADER, coverage_start="2026-12-11", coverage_end="2026-12-14")
    post(FEED, dict(report,confirm=False), user="u-admin")
    assert diagnose()["freshness"]["gaps"]
    post(FEED, report, user="u-admin")
    post(FEED, report, user="u-admin")
    with SessionLocal() as db:
        plan = service.compute_replenishment_plan(db, "SKU-A100", store_id=US)
        assert len(plan["freshness"]["confirmed_zero_days"][US]) == 4
        assert plan["actual_sample_days"] == 7 and not plan["freshness"]["gaps"]
        assert db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action=="procurement.sales_import")) == 2
    post(FEED, dict(BODY, tsv=HEADER+LINE.replace("10.00","10.99")), 409, user="u-admin")
    post(FEED, dict(report, coverage_end="2026-12-17"), 400, user="u-admin")


def test_retry_handles_transient_then_zero_report(monkeypatch):
    now = datetime(2026,12,16,2,tzinfo=timezone.utc)
    since="2026-12-01"
    for name,value in {"store":US,"user":"u-admin","client_id":"test","client_secret":"test","refresh_token":"test"}.items():
        monkeypatch.setattr(amazon.settings,"agent12_amazon_"+name,value)
    replies=[httpx.ReadTimeout("timeout"),({"state":"pending","report":"id","coverage_start":since,"coverage_end":"2026-12-15"},None),
             ({"state":"done"},HEADER)]
    def fetch(*args):
        answer=replies.pop(0)
        if isinstance(answer,Exception): raise answer
        return answer
    monkeypatch.setattr(amazon,"request",fetch)
    with SessionLocal() as db:
        store=db.get(Store,US)
        user=employee_context(db.get(User,"u-admin"),None)
        assert amazon.run_sync(db,user,store,now)["state"]=="retry"
        assert amazon.run_sync(db,user,store,now)["attempts"]==1
        assert amazon.run_sync(db,user,store,now+timedelta(minutes=1),manual=True)["state"]=="pending"
        assert amazon.run_sync(db,user,store,now+timedelta(minutes=6))["state"]=="done"
        db.commit()
    assert diagnose()["freshness"]["through"]=="2026-12-15"


def test_order_change_rules_and_stale_review():
    po_id="po-2026-001"
    url=f"{PO}/{po_id}/changes"
    terms=dict(po_item_id="poi-001",reason="供应商调整包装",new_ordered_qty=120)
    with SessionLocal() as db:
        sku=db.get(SKU,"sku-a100")
        attrs=json.loads(sku.attributes_json or "{}")
        attrs["purchase_packs"]={"sup-sz-home":{"multiple":20,"capacity":140}}
        sku.attributes_json=json.dumps(attrs)
        db.commit()
    for qty in (40,110,160):
        post(url,dict(terms,new_ordered_qty=qty),400)
    result=post(url,terms,user="u-admin")
    assert post(url,terms,user="u-admin")["request_id"]==result["request_id"]
    review="/api/procurement/order-change-requests/"+result["request_id"]
    post(review,dict(approved=True,note="本人"),403,user="u-admin")
    post(PO+"/"+po_id+"/receive",dict(po_item_id="poi-001",passed_qty=1,request_key="change-review-arrival"))
    post(review,dict(approved=True,note="已收货"),409,user="boss")
    post(review,dict(approved=False,note="回到最新订单重新核算"),user="boss")
    next_request=post(url,dict(terms,new_unit_cost="9.61"))
    post("/api/procurement/order-change-requests/"+next_request["request_id"],dict(approved=True,note="复核通过"),user="u-admin")
    with SessionLocal() as db:
        item=db.get(PurchaseOrder,po_id).items[0]
        assert (item.ordered_qty,item.unit_cost,item.received_qty)==(120,Decimal("9.61"),1)
