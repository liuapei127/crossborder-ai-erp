from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.ai.copilot import business_analysis, case_advice, case_metrics
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.security import UserContext
from app.main import app


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ("ceil(max(125, 151)/12)*12", "156"),
        ("0.1+0.2", "0.3"),
        ("(x1-40)*0.8", "8"),
        ("min(2.3, 1.4)", "1.4"),
    ],
)
def test_case_arithmetic(expr, expected):
    assert case_advice.calculate(expr, {"x1": Decimal(50)}) == Decimal(expected)


@pytest.mark.parametrize(
    "expr", ["999**99", "2/0", "x2", "abs(-1)", "x1.value", "__import__('os')", "3%2"]
)
def test_case_rejects_untrusted_math(expr):
    with pytest.raises((ValueError, ArithmeticError)):
        case_advice.calculate(expr, {})


def test_case_no_live_records():
    question = (
        "某店昨天销售额从200美元涨到300美元，利润从40美元降到30美元，利润率降了多少？"
    )
    assert not business_analysis.select_report(question)
    assert case_advice.requested(question)
    assert not case_advice.requested("按公司制度，如何核对采购单和付款记录？")
    _text, math = case_advice.render(
        '{"steps":[["净额","250-50","美元"],["均价","x1/8","美元"]],"answer":"见测算"}'
    )
    assert "25 美元" in math[-1]


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("某仓实物有105件，其中14件已锁定、6件残次，互不重叠，还能接多少件？", "85 件"),
        (
            "商品预计6天后断货，空运4天可上架，海运22天可上架，日销9件，最少空运多少？",
            "144 件",
        ),
        (
            "海运每件3美元，空运每件7美元，改空运60件能挽回40件，每件扣除原海运费后贡献利润为5美元，划算吗？",
            "-40",
        ),
        ("净需求为112件，最少接130件，按每箱30件整箱下单，买几箱？", "150 件"),
        (
            "广告花费50美元，广告销售额250美元，全店销售额500美元，ACOS、ROAS和TACOS是多少？",
            "20.00%",
        ),
        ("采购总价900美元，已预付10%，确认扣款80美元，应付多少？", "730.00"),
        (
            "每天卖4件，采购到上架需要18天，另留3天安全库存，现有可售27件，确定能上架20件，净补货量？",
            "37 件",
        ),
        ("一笔订单买了4件红色款、3件蓝色款，取消2件红色款，销量多少？", "5 件"),
        ("现货可售60件，每天卖5件，下一批15天后才能上架，会断货几天？", "15 件"),
        ("一批发出70件，签收66件，上架65件，数量差多少？", "差 4 件"),
        (
            "美国站利润300美元，英国站利润400英镑，按1英镑兑1.2美元计算合计多少？",
            "780.00",
        ),
    ],
)
def test_operating_math_uses_supplied_values(case, expected):
    assert expected in case_metrics.solve(case)[1]


def test_allocation_needs_both_numbers_and_decision_criteria():
    case = (
        "采购预算为900美元，各款商品合计需要1200美元，按哪些数据决定先补谁、各补多少？"
    )
    _, conclusion, basis = case_metrics.solve(case)
    assert "300" in conclusion and "75.00%" in conclusion
    assert "库存" in basis and "单价" in basis and "无法给出具体件数" in basis


def test_different_counts_are_not_proof_of_permission_mismatch():
    r = case_advice.answer(None, None, "如何核对不同岗位的权限和库存数量差异？")
    assert "不能判定" in r.summary and "共有" in r.summary
    assert not r.evidence and not r.draft_ref


def test_missing_exchange_rate_cannot_be_assumed():
    assert (
        case_metrics.solve("美国站利润300美元，英国站利润400英镑，合计多少？") is None
    )


def test_scope_and_time(fresh_demo_db, monkeypatch):
    monkeypatch.setattr(settings, "copilot_demo_router", True)
    client = TestClient(app)

    def ask(q):
        result = client.post(
            "/api/ai/chat", json={"question": q}, headers={"X-Demo-User": "admin"}
        )
        assert result.status_code == 200
        assert not result.json()["draft_ref"]
        return result.json()["summary"]

    sales = ask("近 7 天美国站销售额最高的两款商品占比和利润？")
    assert "前 2 款" in sales and "SKU-A100" in sales and "SKU-A400" not in sales
    stocks = ask(
        "SKU-A100 在美西仓和深圳中转仓各有多少可用库存，其中多少能供美国站销售？"
    )
    assert "18 件" in stocks and "7 件" in stocks and "深圳" in stocks
    assert "SKU-A100" not in ask("哪些商品在海外仓的库存撑不到2天？")
    assert "SKU-A400" in ask("哪些商品在海外仓的库存撑不到4天？")
    assert "SKU-A100" in ask("近7天哪些活动花费上涨超过25%，广告销售额却下降？")
    assert "SKU-A100" not in ask("近7天哪些活动花费上涨超过180%，广告销售额却下降？")
    assert "无匹配项" in ask("哪些货件已超过预计到仓日期还没有签收？")
    assert "149.95" in ask("近7天哪些商品退款金额最高，涉及多少张原订单？")
    assert "355.37" in ask("SKU-A100 近7天贡献利润比前7天变了多少，各影响多少？")


def test_receipt_is_not_proof_of_posting(fresh_demo_db, monkeypatch):
    monkeypatch.setattr(settings, "copilot_demo_router", True)
    result = TestClient(app).post(
        "/api/ai/chat",
        headers={"X-Demo-User": "admin"},
        json={"question": "哪些订单已经退款，退件却还没入库？其中哪些无需退货？"},
    )
    assert result.status_code == 200
    data = result.json()
    assert data["answer_status"] == "partial"
    assert "RMA-20261206-001" in data["summary"]
    assert "入库过账 0 件" in data["summary"]


def test_cross_domain_checks_each_grant(fresh_demo_db):
    user = UserContext(
        "limited",
        "limited",
        "受限财务",
        "finance",
        ("store-amz-us",),
        (),
        allowed_modules=("sales",),
    )
    with SessionLocal() as db:
        with pytest.raises(PermissionError):
            business_analysis.read(db, user, "近7天销售额最高的三款商品贡献利润多少？")
        with pytest.raises(PermissionError):
            business_analysis.read(
                db,
                user,
                "近7天销售额最高的三款商品贡献利润多少？",
                store_id="store-amz-uk",
            )
        with pytest.raises(PermissionError):
            business_analysis.read(db, user, "哪些货件已超过预计到仓日期还没有签收？")
