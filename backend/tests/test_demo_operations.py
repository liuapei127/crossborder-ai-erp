from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.config import settings
from app.core.database import SessionLocal
from app.domains.finance_rma.service import refund_details
from app.main import app
from app.models import entities as m
from app.seed_operations import supplement


def test_demo_import_and_reports(fresh_demo_db, monkeypatch):
    monkeypatch.setattr(settings, "copilot_demo_router", True)
    with SessionLocal.begin() as db:
        assert supplement(db)
        assert not supplement(db)
        assert db.scalar(select(func.count()).select_from(m.SalesOrder)) == 84
        assert db.scalar(select(func.count()).select_from(m.PurchaseReceipt)) == 7
        assert refund_details(db.get(m.Refund, "demo-rf-only"), require_evidence=True)[
            "evidence_complete"
        ]
        for row in db.scalars(select(m.InventoryBalance)):
            net = db.scalar(
                select(func.sum(m.InventoryTransaction.qty_delta)).where(
                    m.InventoryTransaction.warehouse_id == row.warehouse_id,
                    m.InventoryTransaction.sku_id == row.sku_id,
                )
            )
            assert net == row.on_hand
    client = TestClient(app)

    def ask(q, identity="admin"):
        r = client.post(
            "/api/ai/chat", json={"question": q}, headers={"X-Demo-User": identity}
        )
        assert r.status_code == 200, r.text[:240]
        d = r.json()
        assert d["answer_status"] == "answered", d["summary"]
        assert not d["draft_ref"]
        return d["summary"]

    pending = ask("今天哪些待办已经逾期？")
    assert "仓库" in pending and "采购" in pending and "已逾期 3 天" in pending
    assert "2026-12-07" in ask("美国站和英国站的销量趋势是否出现分歧？")
    rates = ask("近30天供应商到货准时率最低的是谁？")
    assert "50.00%" in rates and "100.00%" in rates
    assert "2026-12-22" in ask("SKU-A100 的在途什么时候能上架？")
    assert "2026-12-11T08:00" in ask("哪些搜索词有花费没出单，最后更新时间？")
    refunds = ask("哪些订单已经退款，退件还没有入库？")
    assert "RF-DEMO-ONLY" in refunds and "RMA-20261206-001" not in refunds
    hold = ask("哪些退件签收超过3天还没质检？")
    assert "RMA-DEMO-HOLD" in hold and "待检 2 件" in hold
    assert "RMA-DEMO-HOLD" in ask("退件签收超过5天还没质检的有哪些？")
    assert "RMA-DEMO-HOLD" not in ask("退件签收超过6天还没质检的有哪些？")
    payments = ask("哪些请款单在等审批，哪些没有付款？请列出等待天数。")
    assert "REQ-DEMO-REVIEW" in payments and "115.20" in payments


def test_milestones_never_expand_the_scope(fresh_demo_db):
    from app.demo_milestones import milestones

    with SessionLocal() as db:
        supplement(db)
        assert not milestones(db, "due_on", [])
        assert not milestones(db, "keyword_sync", ["unknown"])
        assert set(milestones(db, "keyword_sync", ["kw-1"])) == {"kw-1"}
