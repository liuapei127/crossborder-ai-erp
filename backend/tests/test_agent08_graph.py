from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.ai.agents.finance_rma.profit_contracts import Decision
from app.ai.graphs import profit_attribution_graph as graph
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.security import get_current_user
from app.domains.finance_rma.profit import compute_profit_breakdown
from app.models.entities import FinancialTransaction as Tx


@pytest.fixture
def ctx(fresh_demo_db,monkeypatch):
    monkeypatch.setattr(settings,"agent08_mode","auto")
    monkeypatch.setattr(settings,"dashscope_api_key","offline-test")
    with SessionLocal() as db:
        yield db, get_current_user("admin",db)


def analyze(ctx, **params):
    return graph.analyze_profit(*ctx,{"sku_code":"SKU-A100",**params})


def test_adaptive_calls(ctx,monkeypatch):
    def script(payload,timeout):
        assert 0 < timeout <= 12
        seen=payload["evidence"]
        if not seen:
            return Decision(decision="investigate",checks=[graph.AD])
        if len(seen)==1:
            assert "96" in str(seen["e6"]["gaps"]) and graph.AD not in payload["available"]
            return Decision(decision="investigate",checks=[graph.REFUND])
        return Decision(decision="finish",evidence_ids=["e7"],actions=["verify_listing_dimensions"])
    monkeypatch.setattr(graph,"decide",script)
    out=analyze(ctx)
    assert out.profit_analysis["model_calls"]==3 and out.profit_analysis["rounds"]==2
    assert out.recommendations[0].evidence_ids==["e7"]
    assert [v["tool"] for v in out.profit_analysis["details"]]==[graph.AD,graph.REFUND]


@pytest.mark.parametrize("fault",["repeat","forged","timeout","action","extra","unknown"])
def test_guard(ctx,monkeypatch,fault):
    def script(payload,timeout):
        if fault=="timeout":
            raise TimeoutError
        if fault=="extra":
            return Decision.model_validate({"decision":"finish","summary":"invented"})
        if fault=="unknown":
            return Decision.model_validate({"decision":"investigate","checks":["approve"]})
        if fault=="repeat" or not payload["evidence"]:
            return Decision(decision="investigate",checks=[graph.AD])
        return Decision(decision="finish",evidence_ids=["e6" if fault=="action" else "bogus"],
                        actions=["verify_listing_dimensions"])
    monkeypatch.setattr(graph,"decide",script)
    out=analyze(ctx)
    info=out.profit_analysis
    assert info["stop_reason"] in {"timeout","model_error"} and len(info["details"])<=1
    assert not info["citations"] and "355.37" in out.summary and "尺寸" not in out.summary


def test_incomplete_and_empty(ctx):
    db,user=ctx
    tx=db.scalar(select(Tx).where(Tx.txn_type=="cogs",Tx.sku_id=="sku-a100",Tx.txn_date==date(2026,12,10)))
    tx.ref_id="orphan"
    db.commit()
    for params in ({},{"sales_window_days":30},{"as_of":"2025-01-01"}):
        out=analyze(ctx,**params)
        assert out.confidence==0 and not out.recommendations and not out.profit_analysis["model_calls"]
        assert "持平" not in out.summary


def test_scope(ctx):
    db,user=ctx
    restricted=replace(user,role="finance",allowed_store_ids=("store-amz-uk",))
    with pytest.raises(PermissionError):
        compute_profit_breakdown(db,user=restricted,store_id="store-amz-us")
    with pytest.raises(PermissionError):
        compute_profit_breakdown(db,user=restricted,sku_code="SKU-A100")
    row=compute_profit_breakdown(db,user=user,sku_code="SKU-A100")["items"][0]
    with pytest.raises(PermissionError):
        graph._read(db.get_bind(),replace(user,role="finance",allowed_warehouse_ids=()),graph.REFUND,row)


def test_static_and_price(ctx,monkeypatch):
    assert "298.85" in analyze(ctx,question="排除广告影响").summary
    monkeypatch.setattr(settings,"dashscope_api_key","")
    data=analyze(ctx,question="核对单位成本").profit_analysis
    detail=data["details"][0]
    assert detail["tool"]==graph.ORDER
    for key,values in detail["splits"].items():
        assert sum(map(Decimal,values.values()))==Decimal(data["groups"][0]["effects"][key])


def test_concurrent_change(ctx,monkeypatch):
    db,user=ctx
    def script(payload,timeout):
        tx=db.scalar(select(Tx).where(Tx.txn_type=="platform_fee",Tx.sku_id=="sku-a100",Tx.txn_date==date(2026,12,10)))
        tx.amount+=1
        db.commit()
        raise TimeoutError()
    monkeypatch.setattr(graph,"decide",script)
    out=analyze(ctx)
    assert out.profit_analysis["stop_reason"]=="changed" and "356.37" in out.summary and not out.recommendations


def test_ranked_groups_do_not_share_evidence(ctx):
    out = graph.analyze_profit(*ctx, {"currency":"USD","store_id":"store-amz-us"})
    info = out.profit_analysis
    assert info["model_calls"]==0 and len(info["details"])==2
    by_id = {g["target_id"]:g for g in info["groups"]}
    assert [(by_id[d["target_id"]]["sku_code"],d["tool"]) for d in info["details"]] == [
        ("SKU-A100",graph.AD),("SKU-A200",graph.REFUND)]
    assert len({e.evidence_id for e in out.evidence})==len(out.evidence)
    mixed=graph.analyze_profit(*ctx,{})
    assert not mixed.profit_analysis["details"] and {g["currency"] for g in mixed.profit_analysis["groups"]}=={"GBP","USD"}


def test_one_execution_and_repair(ctx,monkeypatch):
    calls=[]
    original=graph._read
    def counted(*args):
        calls.append(args[2])
        return original(*args)
    def script(payload,timeout):
        if not payload["evidence"]:
            return Decision(decision="investigate",checks=[graph.AD])
        if payload["available"]:
            return Decision.model_validate([])
        return Decision(decision="finish",evidence_ids=["e6"],actions=["reconcile_ad_spend"])
    monkeypatch.setattr(graph,"decide",script)
    monkeypatch.setattr(graph,"_read",counted)
    out=analyze(ctx)
    assert calls==[graph.AD] and out.profit_analysis["model_calls"]==3 and out.profit_analysis["run_mode"]=="model"


def test_copilot_inherits_profit_period(ctx,monkeypatch):
    from app.ai.graphs.copilot_graph import run_agent_10
    from app.ai import memory
    monkeypatch.setattr(settings,"redis_url","")
    monkeypatch.setattr(settings,"agent08_mode","rules")
    memory.reset_memory_cache()
    for q in ("SKU-A100 最近3天利润怎么样","那排除广告呢"):
        answer=run_agent_10(*ctx,{"question":q,"session_id":"agent08-3d"})
        assert answer.profit_analysis["scope"]["days"]==3 and "32.69" in answer.summary
    assert "静态试算" in answer.summary
    memory.reset_memory_cache()


def test_ad_source_conflict_and_zero_denominator(ctx,monkeypatch):
    from app.models.entities import AdDailyFact
    db,user=ctx
    monkeypatch.setattr(settings,"agent08_mode","rules")
    for f in db.scalars(select(AdDailyFact).where(AdDailyFact.sku_id=="sku-a100",AdDailyFact.fact_date>=date(2026,12,4))):
        f.attributed_sales=0
    db.commit()
    result=analyze(ctx)
    assert result.profit_analysis["details"][0]["groups"][0]["acos_pct"] is None
    assert "review_campaign_conversion" not in result.profit_analysis["actions"]
    db.scalar(select(Tx).where(Tx.txn_type=="ad_spend",Tx.sku_id=="sku-a100",Tx.txn_date==date(2026,12,10))).ref_id="unknown"
    db.commit()
    result=analyze(ctx)
    assert "未匹配" in result.summary and "355.37" in result.summary
